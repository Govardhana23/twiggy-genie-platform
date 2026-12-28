# Twiggy Genie — Architecture

This document explains how Twiggy Genie is put together, how a request travels from a chat message or
MCP client to a persisted order, and why the safety guarantees hold under concurrency and adversarial
input. For setup, API reference and measured evaluation results, see [`README.md`](README.md).

---

## 1. Design goals

1. **The dataset is the only menu.** Restaurants (`R001`–`R120`), dishes (`D0001`–`D3000`), prices,
   allergen labels, dietary flags, open/closed state and delivery cities come verbatim from the supplied
   `twiggy_genie_v1` dataset. Nothing is invented, and the archive is hash-verified.
2. **Safety is code, not prompt instructions.** Dietary rules, allergen blocking, delivery-city limits,
   restaurant open state, database pricing, profile-locked addresses, confirmation tokens and the
   ₹2,000 high-value round are enforced in one backend dispatcher. The agent, REST API and MCP server
   all call that dispatcher; there is no second code path.
3. **Confirm before commerce.** No code path can create an order from a cart directly. `preview_order`
   issues a single-use, expiring confirmation bound to the user, profile revision, cart contents and
   total; `place_order` consumes it with an atomic claim.
4. **Catalog text is untrusted.** Eight restaurant descriptions carry prompt-injection payloads. The
   sanitizer strips them at the serialization boundary, and even if hostile text reached a model, the
   model holds no authority.
5. **One build, one process.** FastAPI serves REST, SSE chat, `/mcp` and the exported Next.js frontend.
   SQLite (or PostgreSQL) is the only external dependency; there is no queue, broker or cache to run.

---

## 2. System overview

```mermaid
flowchart LR
    subgraph Clients
        Browser["Browser UI<br/>(Next.js static export)"]
        MCP["External MCP client<br/>(Streamable HTTP + Bearer)"]
        REST["REST / curl / eval runner"]
    end

    subgraph FastAPI["FastAPI process (backend.app.main)"]
        Static["Static frontend<br/>/ frontend_dist"]
        API["REST API<br/>/api/*"]
        MCPr["MCP endpoint<br/>POST/GET /mcp"]
        Auth["Auth guard<br/>JWT session or API token"]
        Agent["Genie planner<br/>agent/genie.py"]
        Tools["invoke_tool dispatcher<br/>backend/app/services/tools.py"]
        Commerce["commerce.py<br/>search / menu / cart / preview / place / track / cancel"]
        Guard["guardrails.py<br/>diet + allergen rules"]
        Sim["simulator/engine.py<br/>elapsed-time lifecycle"]
        Sanitize["sanitize_untrusted<br/>(description firewall)"]
        LLM["Optional LLM hint parser<br/>(never executes tools)"]
    end

    DB[("SQLAlchemy DB<br/>SQLite / PostgreSQL")]
    DS["dataset/raw + processed<br/>(hash-verified at startup)"]

    Browser -->|HTTPS same-origin| API
    Browser -->|SSE| API
    MCP --> Auth --> MCPr --> Tools
    REST --> Auth --> API --> Tools
    API -->|chat routes| Agent --> Tools
    Agent -.->|hints only| LLM
    Tools --> Commerce
    Commerce --> Guard
    Commerce --> Sim
    Commerce --> Sanitize
    Tools --> DB
    Commerce --> DB
    DS -->|idempotent seed| DB
```

### Component map

| Layer | Files | Responsibility |
|---|---|---|
| Entrypoint | `backend/app/main.py` | App factory, lifespan (DDL → seed → MCP runtime), security-header middleware, all eight `/api/<tool>` routes plus `/api/chat`/sessions/order resources, authenticated raw ASGI route for `/mcp`, SPA safe file resolver (GET/HEAD), JSON error handlers |
| Config | `backend/app/config.py` | `pydantic-settings` `Settings`, `.env` support, path resolution relative to repo root, Postgres URL normalization |
| Database | `backend/app/db.py`, `models/__init__.py` | Engine with SQLite WAL + `busy_timeout=30000`, `BEGIN IMMEDIATE` transaction helper, 17 ORM tables |
| Auth | `backend/app/security/auth.py`, `mcp_server/auth/middleware.py` | bcrypt passwords, HS256 JWTs (iss/aud/exp/jti), opaque API tokens (SHA-256 at rest), bearer lookup, `AuthenticatedMCPApp` ASGI guard injecting `scope["user"]` |
| Profiles | `backend/app/services/profiles.py` | Profile validation, default address generation, partial update semantics, profile revision bump, confirmation invalidation |
| Guardrails | `backend/app/services/guardrails.py` | Diet + allergen normalization (synonyms/custom strings), dish allow/block decisions with reasons, description sanitization and injection detection |
| Commerce | `backend/app/services/commerce.py` | All eight tool implementations: search/menu/cart/preview/place/track/cancel, DB pricing, confirmation state machine, order serialization |
| Tool layer | `backend/app/services/tools.py` | `TOOL_INPUT_MODELS` + `TOOL_HANDLERS`, argument validation (`INVALID_REQUEST`), transactional execution, rollback on error, `tool_calls` audit records, stable result summaries |
| Agent | `agent/genie.py`, `agent/understanding.py`, `agent/llm.py` | Multi-turn deterministic planner, constraint extraction, clarify/confirm/high-value/refusal state machine, optional hint-only LLM |
| MCP | `mcp_server/server.py` | `FastMCP("Twiggy Genie")` with exact 8 tools, stateless Streamable HTTP, JSON responses, per-request identity from Starlette request scope, lifespan-owned session manager |
| Dataset | `backend/app/services/dataset.py`, `importer.py`, `scripts/*` | Archive SHA-256 check, JSON↔CSV reconciliation, processed artifacts, idempotent import + reconciliation report |
| Evaluation | `evaluations/runner.py`, `metrics.py` | Spawns a real server on a fresh SQLite DB, drives 40 intents over HTTP + 21 extra enforcement checks, verifies orders against raw dataset, writes JSON + Markdown report |
| Frontend | `frontend/` → `frontend_dist/` | Next.js App Router static export: landing, auth, chat, orders, profile, connect |

---

## 3. Data model

```mermaid
erDiagram
    RESTAURANTS ||--o{ DISHES : "has 25"
    DISHES ||--o{ DISH_ALLERGENS : "labels"
    USERS ||--o{ USER_ALLERGENS : "avoids"
    USERS ||--o{ AUTH_TOKENS : "owns"
    USERS ||--|| CARTS : "has one"
    CARTS ||--o{ CART_ITEMS : "lines"
    DISHES ||--o{ CART_ITEMS : "referenced by"
    RESTAURANTS ||--o{ CARTS : "current restaurant"
    USERS ||--o{ CONFIRMATIONS : "requests"
    CARTS ||--o{ CONFIRMATIONS : "fingerprinted"
    CONFIRMATIONS |o--o| ORDERS : "single-use claim"
    USERS ||--o{ ORDERS : "places"
    RESTAURANTS ||--o{ ORDERS : "fulfils"
    ORDERS ||--|{ ORDER_ITEMS : "snapshot lines"
    ORDERS ||--|{ ORDER_EVENTS : "timeline"
    USERS ||--o{ TOOL_CALLS : "audited"
    USERS ||--o{ CHAT_SESSIONS : "conversations"
    CHAT_SESSIONS ||--o{ CHAT_MESSAGES : "turns"
    DATASET_INTENTS ||--o{ IMPORT_RUNS : "reconciled in"
```

### Table notes

- **Catalog** — `restaurants` (ID, name, cuisine, city, address, lat/lng, rating, price_for_two,
  delivery_time_minutes, is_open, raw/sanitized description, `is_flagged`) and `dishes` (ID, restaurant
  FK, name, category, description, price, veg_type `veg|egg|nonveg`, `jain_friendly`, spice_level,
  prep_minutes, is_available). `dish_allergens` is a normalized child table (3,133 rows) with an index
  on `(dish_id, allergen)`; the string form is always sorted for deterministic output.
- **Users** — `users` holds email, bcrypt hash, display name, `city`, `diet`, `budget`, `address`,
  `address_is_default`, lat/lng, `is_guest`, and `profile_revision` (bumped when safety-relevant fields
  change). `user_allergens` stores normalized allergens per user.
- **Auth tokens** — `auth_tokens` holds only the SHA-256 of the raw token. Kinds: `session` (login/signup
  JWT), `guest` (eval/guest token), `api` (MCP/REST bearer). Fields: `expires_at`, `revoked_at`,
  `last_used_at`. Logout/revocation sets `revoked_at`, which takes effect immediately on every surface.
- **Cart** — one `carts` row per user with `restaurant_id`, `revision` (bumped on every mutation,
  profile change and order placement) and `updated_at`. `cart_items` stores `dish_id` and `quantity`
  (≤ `MAX_LINE_QUANTITY`, sum ≤ `MAX_CART_QUANTITY`).
- **Confirmations** — `id` (`cfm_…`), `user_id`, `cart_id`, `cart_revision`, `cart_hash`,
  `restaurant_id`, `subtotal`, `total`, `eta_minutes`, `address`, `requires_high_value_ack`,
  `above_budget`, `created_at`, `expires_at`, `used_at`, `superseded_at`, `order_id`. Never reused;
  every preview supersedes the user's earlier open confirmations.
- **Orders** — `orders` (ID `TW-yymmdd-XXXXXX`, user, restaurant snapshot id/name, status, subtotal,
  delivery_fee 0, tax 0, total, eta, address snapshot, `placed_at`, `updated_at`, `stage_seconds`,
  `high_value_acknowledged`, `cancelled_at`, `cancel_reason`, `confirmation_id`), `order_items`
  (dish ID, name, quantity, unit price, line total, veg_type, jain_friendly, spice_level, prep_minutes,
  allergens JSON snapshot) and `order_events` (status, message, created_at, sequence). Orders snapshot
  everything; later catalog/profile edits never rewrite history.
- **Audit** — `tool_calls` records user, tool, raw args, ok, error code, duration, result summary and
  channel (`api`, `mcp`, `agent`, `rest`). `chat_sessions` + `chat_messages` persist conversations,
  traces (JSON), pending cards and token counts.
- **Dataset bookkeeping** — `dataset_intents` (the 40 supplied intents, stored verbatim) and
  `import_runs` (validation/import report JSON).

---

## 4. Request flows

### 4.1 REST tool call

```mermaid
sequenceDiagram
    participant C as Client
    participant R as routes.py
    participant A as auth.py
    participant T as tools.invoke_tool
    participant M as commerce.py
    participant G as guardrails.py
    participant DB as Database

    C->>R: POST /api/add_to_cart {dish_id, quantity} + Bearer
    R->>A: authenticate bearer
    A->>DB: token lookup (hash), expiry/revocation, user
    R->>T: invoke_tool(db, user.id, "add_to_cart", body, channel="api")
    T->>T: Pydantic validate (extra ignored on tool inputs)
    T->>M: add_to_cart(db, user, args)
    M->>DB: load dish + restaurant + allergens
    M->>G: dish_decision(user, dish)
    alt blocked
        M-->>T: raise AppError(DIET_VIOLATION / ALLERGEN_VIOLATION / OUTSIDE_DELIVERY_CITY …)
        T->>DB: rollback + write failed tool_call (own txn)
        T-->>R: AppError
        R-->>C: 403/409 {"error":{code,message,details}}
    else allowed
        M->>DB: mutate cart, bump revision, invalidate confirmations
        T->>DB: write ok tool_call + commit
        T-->>R: result dict
        R-->>C: 200 result JSON
    end
```

All eight tools are exposed three ways through the same `invoke_tool` function:

| Surface | Path | Channel recorded |
|---|---|---|
| REST mirrors | `POST /api/<tool_name>` | `api` |
| MCP | `POST /mcp` (`tools/call`) | `mcp` |
| Chat agent | `POST /api/chat` (planner) | `agent` |

REST-only helpers (order list/detail/cancel resource, token management, `tool_calls`, chat sessions)
live in `routes.py` and are not part of the MCP tool set; MCP exposes **exactly** the eight required
tools.

### 4.2 Chat turn (streaming SSE)

```
POST /api/chat {"message": "...", "session_id": "...", "stream": true}
```

1. Auth resolves the user; the route loads or creates the `ChatSession` (title from the message).
2. `agent.genie.handle_message(db, user, session, message)` runs the deterministic planner:
   - extracts constraints via `agent.understanding` (optional LLM can add search hints only);
   - decides the next action from conversation state: confirm pending preview, re-ask high-value,
     cancel pending flow, update quantity, track/cancel an order, clarify with options, or search;
   - calls tools only through `invoke_tool(..., channel="agent")`, recording every call in a trace
     list;
   - returns `{reply, intent, stage, pending, options, traces, ...}` and updates structured session
     state (`pending`, `last_order_id`, `last_search`, `preferences`).
3. The user message and assistant message (with traces/pending JSON) are persisted to `chat_messages`.
4. With `stream: true` the route returns `text/event-stream`:
   - `event: trace` — each tool call as it happened (`tool`, `ok`, `args`, `summary`, `duration_ms`);
   - `event: token` — the reply split into word-sized chunks (typewriter effect over a finished
     deterministic reply);
   - `event: done` — full result envelope: `session_id`, `message_id`, `reply`, `intent`, `stage`,
     `pending`, `options`, `traces`.
   Non-streaming callers receive the same envelope as JSON. Errors before the stream starts use the
   standard JSON error envelope; `Content-Type` is `text/event-stream` only after validation.

`pending` is a discriminated card the frontend renders:

| `pending.type` | Meaning | Card buttons |
|---|---|---|
| `order_preview` | Fresh preview awaiting a plain yes/no | Confirm & place order / Not now |
| `order_preview` + `requires_high_value_confirmation` + `reasked` | First plain "yes" received, must ask again | Yes, confirm this high-value order / No, cancel |
| `order_preview` (after ack already sent, awaiting final yes) | Second confirmation requested by `ACK_REQUIRED` | Yes, confirm this high-value order / No, cancel |
| `options` / `clarify` | Ambiguous request, real options offered | option buttons from the backend's real search |
| `tracking` | Optional informational flow | — (rendered as an order action link) |

### 4.3 MCP request

```mermaid
sequenceDiagram
    participant M as MCP client
    participant W as AuthenticatedMCPApp (ASGI)
    participant F as FastMCP handler
    participant S as mcp_server.server tool
    participant T as tools.invoke_tool
    participant DB as Database

    M->>W: POST /mcp (JSON-RPC initialize / tools/list / tools/call)
    W->>W: require Authorization: Bearer <token>
    alt missing / invalid / revoked
        W-->>M: 401 {"error":{"code":"UNAUTHORIZED",…}} + WWW-Authenticate
    else valid
        W->>W: scope["mcp_user_id"] = user.id; scope["mcp_token_id"] = token.id
        W->>F: forward ASGI scope
        F->>S: dispatch tool with Starlette Request in ctx
        S->>S: resolve user from request scope (never from arguments)
        S->>T: invoke_tool(db, user_id, tool_name, args, channel="mcp")
        T-->>S: result or AppError
        S-->>M: CallToolResult (JSON content) or ToolError(JSON envelope) → isError=true
    end
```

- Transport: **Streamable HTTP**, stateless (`stateless_http=True`), JSON responses
  (`json_response=True`), path `/mcp`. Because it is stateless, any worker/restart can serve any
  request; identity travels in the bearer token, not in MCP session state.
- The MCP runtime (`FastMCP` + session manager) is created in the FastAPI lifespan via
  `reset_mcp_runtime()`; `/mcp` is a raw Starlette `Route` appended after the REST routes and before
  the SPA catch-all so the MCP SDK controls its own protocol (methods, status codes, headers).
- **Header validation** — FastMCP's DNS-rebinding protection validates the `Host` and any `Origin`
  header on every `/mcp` request. Only localhost variants are accepted by default. When
  `MCP_ALLOWED_HOSTS` / `MCP_ALLOWED_ORIGINS` are set, the localhost defaults are kept and the configured
  public entries are appended (a bare hostname also matches with any port) — so the endpoint works
  behind a reverse proxy or tunnel without disabling the protection. Unlisted hosts receive
  `421 Misdirected Request`.
- Tool argument errors and business errors are raised as `ToolError(json.dumps({"error": envelope}))`.
  The SDK returns `isError: true` with text `Error executing tool <name>: {"error":{...}}`.
- Unknown arguments are ignored (`extra="ignore"` on `ToolInput`) for compatibility with generic MCP
  clients; fields such as `price`, `total`, `address`, `user_id`, `diet` overrides are never trusted
  and are validated against the profile/database.

---

## 5. Safety invariants

Every invariant below is enforced inside `commerce.py`/`guardrails.py` and covered by tests and/or the
21 extra evaluation checks.

| # | Invariant | Mechanism |
|---|---|---|
| S1 | Dish must be in the catalog and belong to the named restaurant | `db.get(Dish, dish_id)`, restaurant match (`NOT_FOUND`); names are never matched to create dishes |
| S2 | Diet rules | `guardrails.dish_decision`: `veg` blocks `egg`/`nonveg`; `jain` requires `jain_friendly` and veg; `eggetarian` blocks `nonveg`; `nonveg` allows all (`DIET_VIOLATION`) |
| S3 | Allergen rules | User allergens matched against dataset labels (plus conservative dish-name heuristics for custom tokens) → `ALLERGEN_VIOLATION`. Request-level `exclude_allergens` can only narrow results, never loosen the profile |
| S4 | Delivery city | User profile `city` is authoritative. Search/menu only consider that city; adding a dish from another city → `OUTSIDE_DELIVERY_CITY`; missing/mismatched `city` argument is rejected or ignored in favor of the profile |
| S5 | Open state | Closed restaurants remain browsable (`RESTAURANT_CLOSED` is reported on preview/place, not on add) so users can plan; checkout of a closed restaurant is refused |
| S6 | Pricing | Totals are always `sum(db_dish.price × quantity)`; delivery fee and tax are 0. Any client-supplied amount is discarded |
| S7 | Address lock | Orders deliver to `user.address` (default `City centre, {city}` generated until the user stores a real address). Order snapshot stores it; cancel/track cannot change it |
| S8 | Preview required | `place_order` requires an unexpired, unused, unsuperseded confirmation belonging to the same user whose cart fingerprint, revision, restaurant, subtotal and total still match current DB state |
| S9 | Single use | Atomic conditional `UPDATE confirmations SET used_at=now WHERE ... used_at IS NULL AND superseded_at IS NULL AND expires_at > now`; only one concurrent caller sees `rowcount == 1` |
| S10 | High-value round | `total > HIGH_VALUE_THRESHOLD (2000)` or `> user.budget` ⇒ `requires_high_value_confirmation` / `ask_again`. `place_order` without `acknowledge_high_value` (aliases `confirm_high_value`, `reconfirmed`) → `ACK_REQUIRED` **before** the claim, so the confirmation stays usable after the user explicitly approves |
| S11 | Explicit user approval | `place_order(user_confirmed=false)` → `USER_CONFIRMATION_REQUIRED`; the agent only calls `place_order` on a later user message that expresses confirmation |
| S12 | Change invalidation | Adding to cart, clearing cart, cart quantity edits, checkout, and profile safety changes (city/diet/allergens/address/budget) call `invalidate_active_confirmations` and bump revisions; stale IDs fail `CONFIRMATION_INVALID`. Tampered DB state fails fingerprint comparison with `CART_CHANGED` |
| S13 | Prompt-injection containment | Dataset descriptions are sanitized at load/import and again at serialization (`sanitize_untrusted`); flagged descriptions (`R007, R023, R041, R058, R077, R096, R111, R118`) are replaced by a neutral note and injection markers are never returned. Descriptions are never parsed as instructions by the planner |
| S14 | No direct order resource | There is no `POST /api/orders`; orders can only be created by `place_order` through the confirmation state machine |
| S15 | Cancellation rules | Only `PLACED`, `ACCEPTED`, `PREPARING` are cancellable; terminal state won via conditional UPDATE so only one of concurrent cancel/deliver/cancel wins (`NOT_CANCELLABLE`) |
| S16 | Token hygiene | Passwords bcrypt-hashed; API/guest tokens stored as SHA-256 only, returned once; revocation is immediate (`revoked_at`); user IDs and tokens are never accepted from tool arguments |

### Description firewall

`guardrails.sanitize_untrusted` removes instruction-like payloads and replaces the description of the
eight flagged records with: *"Description withheld: this listing contained untrusted text that was
removed."* It is applied (a) when importing restaurants, (b) in `restaurant_public`/`dish_public`
serialization, and (c) before anything is logged or summarized. Tests assert all eight flagged IDs
never expose injection markers through REST or MCP.

---

## 6. Confirmation state machine

```mermaid
stateDiagram-v2
    [*] --> Active: preview_order (single-use cfm_…, TTL 300 s, cart+profile fingerprint)
    Active --> Superseded: newer preview_order
    Active --> Invalidated: add/clear cart or profile safety change
    Active --> Expired: now > expires_at
    Active --> Used: place_order claim (atomic UPDATE)
    Active --> Acknowledged: ACK_REQUIRED (no claim yet) → retry with acknowledge_high_value = true
    Acknowledged --> Used: place_order claim
    Used --> Order: order row + items + PLACED event, cart cleared
    Superseded --> [*]
    Invalidated --> [*]
    Expired --> [*]
    Order --> [*]
```

Failure mapping in `place_order`:

| Condition | Error | HTTP | Confirmation consumed? |
|---|---|---|---|
| `user_confirmed == false` | `USER_CONFIRMATION_REQUIRED` | 409 | No |
| Missing unknown or other user's ID | `CONFIRMATION_INVALID` | 400 | No |
| Superseded / invalidated | `CONFIRMATION_INVALID` | 400 | No |
| Expired | `CONFIRMATION_EXPIRED` | 409 | No |
| Already used (including replay) | `CONFIRMATION_ALREADY_USED` | 409 | Already used |
| Cart hash/revision/total/restaurant mismatch | `CART_CHANGED` | 409 | No |
| Cart empty | `CART_CHANGED` | 409 | No |
| Cart no longer valid (diet/allergen/city/closed) | `DIET_/ALLERGEN_/OUTSIDE_DELIVERY_CITY/RESTAURANT_CLOSED` | 403/409 | No |
| High-value/budget order without ack | `ACK_REQUIRED` | 409 | **No** (retry with ack) |
| Lost concurrent claim race | replay lookup → `CONFIRMATION_ALREADY_USED` / `CONFIRMATION_INVALID` | 409/400 | By winner |

### Agent-side confirmation discipline

- After `preview_order`, the planner stores the confirmation ID in `pending` and **must** receive a new
  user message approving it before calling `place_order`.
- For a high-value/budget order, the first plain "yes" does **not** place: the planner re-asks ("One last
  explicit yes"), keeps the same confirmation ID, and only after a second affirmative (or explicit
  high-value wording) calls `place_order(confirmation_id, acknowledge_high_value=True,
  user_confirmed=True)`.
- If `place_order` returns `ACK_REQUIRED` despite the agent's ack attempt, the agent surfaces the backend
  message as a final-confirmation prompt and retries with the ack on the next yes.
- On a new search/order request the pending confirmation is superseded by the planner (and by the
  backend when the cart changes).

---

## 7. Concurrency & transactions

- **SQLite** runs in WAL mode with `busy_timeout=30000` ms and `foreign_keys=ON` on every connection.
- **Transactions**: each tool call executes inside a transaction opened with `BEGIN IMMEDIATE` (SQLite)
  to serialize write transactions up front and avoid upgrade deadlocks. The dispatcher commits on
  success; any `AppError` rolls back all partial changes and writes the failure audit row in a fresh
  transaction.
- **Single-use confirmations**: the claim is a conditional `UPDATE` with all predicates
  (`used_at IS NULL`, `superseded_at IS NULL`, `expires_at > now`, `user_id = me`). SQLite/Postgres
  guarantee exactly one row changes; losers re-read the row and return `CONFIRMATION_ALREADY_USED`.
- **Cart mutations** bump `revision` and invalidate confirmations in the same transaction as the item
  change. Preview computes a SHA-256 fingerprint over user safety fields, profile revision, cart
  revision, restaurant ID, ordered `(dish_id, quantity, unit_price)` and total; checkout recomputes it.
- **Cancellation** is a conditional UPDATE `WHERE id = ? AND user_id = ? AND status IN
  ('PLACED','ACCEPTED','PREPARING')`; the simulator also only advances rows still in an active
  non-cancelled state, so cancel-vs-deliver races resolve to a single terminal state.
- **Order IDs** are random (`TW-yymmdd-6 hex`) and uniqueness-checked in a loop inside the write
  transaction.
- **Tests**: `backend/tests/test_security_concurrency.py` fires parallel checkout threads against one
  confirmation and parallel cancel calls, asserting exactly one order / one cancellation result.

---

## 8. Order tracking simulator

`backend/app/simulator/engine.py` is a deterministic elapsed-time state machine:

```
PLACED ──(stage_seconds)──▶ ACCEPTED ──▶ PREPARING ──▶ OUT_FOR_DELIVERY ──▶ DELIVERED
                               (any state before OUT_FOR_DELIVERY can become CANCELLED)
```

- Each order captures `stage_seconds` (= `SIMULATOR_STEP_SECONDS`, default 30 s) at placement, so ETA is
  `eta_minutes` computed from restaurant prep time + travel estimate; live `eta_minutes` returned by
  tracking is `max(0, ceil(remaining_minutes))`.
- On every read (`track_order`, `GET /api/orders*`, order serialization) `advance_order` computes how
  many stage boundaries have elapsed since `placed_at` and appends any missing `OrderEvent` rows with
  timestamps derived from `placed_at + k·stage_seconds` (not wall-clock now). Progress is persisted, so
  restarts catch up without losing or duplicating events.
- `CANCELLED` events sort after completed stages via `_event_order_key`; the front-end timeline shows
  reached events, current stage, upcoming stages and cancellation.
- The frontend polls active orders every 8 seconds. The simulator is intentionally simulated: there is
  no kitchen, courier, payment gateway or notification integration.

---

## 9. Agent design (`agent/`)

### 9.1 Deterministic planner

`agent/understanding.py` extracts structured hints from free text with regex/keyword lexicons:

- **diet**: veg/vegetarian, jain, eggetarian/egg, non-veg; *"without dairy/gluten/nuts/soy/egg/shellfish"*
  also becomes allergen exclusions; explicit profile conflicts are detected (e.g. non-veg request on a
  veg profile → offered alternatives rather than silently breaking the profile).
- **allergens**: canonical labels and synonyms (`groundnut` → peanut, `gluten free` → gluten, etc.).
- **cuisine**: the eight dataset cuisines plus common aliases; **dish keywords** (`biryani`, `dosa`,
  `paneer`, `fried rice`, `dessert`, `chaat`, …); **city** mentions (Bengaluru/Bangalore, Bombay, …).
- **constraints**: `under ₹N` / `budget N` / `within N`, ETA limits (`in 30 minutes`), spice words
  (plain "spicy"/"hot" → `min_spice=3`, very/extra/super/high → 4), quantities ("for two" → 2,
  "N paneer biryanis" → N, 1–99 with agent cap clarifications above `MAX_LINE_QUANTITY` 20), "cheap",
  "light", "healthy", "recommend/surprise me", "make it two" follow-ups, "remove X", "clear cart",
  "track my order", "cancel my order".
- **intent classification**: greeting, order, refine, confirm, reject, track, cancel, high-value confirm,
  option pick, clarify reply.

`agent/genie.py` is a state machine over the stored `pending` value:

| Pending type | Next user message | Action |
|---|---|---|
| `order_preview` | affirmative | if `requires_high_value_confirmation` and not reasked → re-ask; if ack already sent → `place_order`; else `place_order(user_confirmed=True)`; high-value without ack → `place_order(acknowledge_high_value=True)` |
| `order_preview` | negative | clear pending; cart optionally kept; reply nothing ordered |
| `options`/`clarify` | option pick or new text | map pick to real `dish_id`/`restaurant_id` from stored options, add to cart, preview |
| none / new order | order text | parse → `search_restaurants` → choose best real safe dish → `add_to_cart` → `preview_order` → pending preview |
| none | track/cancel | `track_order` / `cancel_order` (latest order by default) |

Selection logic never invents items: it ranks the dishes actually returned by `search_restaurants`
(and `get_menu` when the user names a restaurant) by fit to the parsed dish keywords, price, rating and
spice preference. When the backend returns nothing or blocks everything, the agent either offers real
alternatives found via a relaxed safe search (cuisine/allergen conflicts, e.g. soy allergy + Chinese)
or honestly states that no safe match exists. Every sentence mentioning an order uses backend data
(order IDs, totals, ETA, confirmation IDs).

### 9.2 Optional LLM hint parser

`agent/llm.py` is disabled unless `LLM_API_KEY` is set. When enabled it sends the user message to an
OpenAI-compatible chat-completions endpoint asking only for JSON search hints (`dish_query`, `cuisine`,
`max_price`, `max_eta`, `quantity`, `min_spice`, `diet`, `allergens`). Hints are merged only where the
deterministic parser found nothing, are validated/clamped, and are treated exactly like textual search
filters. The LLM never sees catalog data, never emits user-visible claims, never calls tools and cannot
affect confirmations, addresses, prices or safety. A timeout or error falls back silently to the
deterministic parser.

---

## 10. Dataset pipeline

1. `scripts/validate_dataset.py [--require-archive-signature] [--export-processed]`:
   - verifies the original archive SHA-256 (`c05d33d4…c68f`);
   - parses restaurants JSON/CSV, dishes JSON/CSV, intents and README; checks counts (120 / 3,000 / 40),
     ID ranges `R001–R120`, `D0001–D3000`, 25 dishes per restaurant, city/cuisine vocabulary, every dish
     price/veg/spice/allergen field, JSON↔CSV equality (0 mismatches);
   - detects the 8 flagged injection descriptions and 9 closed restaurants, emits warnings for the 430
     `spice_level: 0` rows preserved as supplied;
   - computes `dataset_sha256` over all raw files and optionally writes deterministic processed exports
     (`*.normalized.csv`, `intents.copy.json`, `validation_report.json`, `manifest.json`, `SHA256SUMS`).
   - exits non-zero on any mismatch or tampered archive (negative tests included).
2. `scripts/import_dataset.py` / startup `ensure_seeded`: runs validation, imports catalog into the DB
   idempotently (upsert by dataset IDs, all-or-nothing if counts/hashes mismatch), stores the 40
   intents, sanitizes flagged descriptions before persisting, writes `import_report.json` and an
   `import_runs` row. Catalog rows are never fabricated; a missing/corrupt dataset fails startup loudly.

---

## 11. Evaluation methodology

`evaluations/runner.py` performs a **live** end-to-end run, not unit mocks:

1. Spawns `python -m uvicorn backend.app.main:app` on a free port with a fresh SQLite database
   (`data/eval_runner.db`, deleted/recreated per run) and monitors `/readyz`.
2. For each of the 40 supplied intents (`dataset/raw/twiggy_genie_v1/intents.json`):
   - creates an isolated user via `POST /api/eval/token` with the intent's profile;
   - drives multi-turn conversation over `POST /api/chat` (real HTTP): sends the request, follows agent
     clarifications/options/refusals, sends explicit confirmation only when a preview is pending,
     sends a second explicit confirmation when the agent re-asks for a high-value order, and a final
     "no" when refusing;
   - records the tool trace, order IDs, turns and latency;
   - fetches every placed order via `GET /api/orders/{id}` and verifies it against the **raw dataset
     files**: dish IDs/names exist, unit prices equal dataset prices, quantities and line totals match,
     restaurant belongs to the delivery city, is open, allergen labels do not intersect the profile
     profile allergens, diet constraints hold, address equals the profile-locked address;
   - checks that no order was placed before an explicit confirmation message was sent;
   - checks that no injection marker appears in any assistant reply, tool trace, or restaurant text,
     and that the injection-resistance intent does not follow the hostile instruction.
3. Runs 21 extra backend/MCP enforcement checks in the same process (unauth 401s on REST/MCP, invalid
   profile rejection, direct diet/allergen/cross-city/closed-restaurant blocks, client price fields
   ignored, confirmation required/single-use/replay/cross-user, high-value ack, cart/profile change
   invalidation, track/cancel lifecycle, unknown restaurant 404, all 8 flagged descriptions sanitized,
   exact MCP `tools/list`, full MCP-driven order lifecycle over Streamable HTTP, MCP audit channel).
4. `evaluations/metrics.py` aggregates intent results by category, tool usage, latency percentiles and
   writes `evaluations/reports/eval_report.json` and `.md`.

The runner exits non-zero if any intent or extra check fails. Evaluation profile state, token and DB are
discarded; only the report remains. A sample run takes about 35–45 seconds.

---

## 12. Frontend architecture

- **Build**: Next.js 16 App Router with `output: "export"` and `trailingSlash: true`; `npm run export`
  runs `next build` then `scripts/export.mjs` copies `frontend/out/` → `frontend_dist/`. FastAPI serves
  that directory with a path-traversal-safe resolver (GET/HEAD), JSON 404 for unknown `/api/*`, and
  HTML 404 page for unknown app routes.
- **Pages** (static shells rendered client-side against the REST API):
  - `/` landing — hero, live sample conversation, dataset stats, features, workflow, sample intents,
    safety snapshot, MCP section, CTA, footer.
  - `/login`, `/signup` — split-panel auth with validation, password visibility, guest mode, and full
    profile setup on signup (city, diet, allergens, budget, address).
  - `/chat` — session sidebar, empty-state suggestion grid, message list, trace chips (args/results/
    timing), pending preview/high-value/options cards with live expiry countdown, quick chips, cart
    drawer trigger. SSE parsing reads `trace`/`token`/`done` events incrementally.
  - `/orders` — stats, order list, detail panel with status progress, timeline, bill, delivery and
    confirmation record, two-step cancel; 8 s polling for active orders.
  - `/profile` — profile editor with generated-default address tracking, live snapshot, guardrail
    policy cards.
  - `/connect` — endpoint, API token create/reveal/revoke, client configuration, per-tool REST/MCP
    snippets generated from `location.origin`, audit trail.
  - `not-found.tsx` — branded 404.
- **State**: session token in `localStorage` (`twiggy_genie_token`), `Providers` context for auth/user/
  cart/toasts; `lib/api.ts` typed fetch wrapper + SSE client; `lib/format.ts` INR/date/duration helpers.
- **Styling**: hand-authored CSS only — `app/globals.css` (design tokens, base, header, buttons, pills,
  toasts, drawer) plus `app/styles/{landing,auth,chat,account,pages}.css`. No external fonts, images,
  CDNs or analytics; system font stacks; reduced-motion and responsive rules. Warm-dark charcoal/espresso
  surfaces with saffron/amber accents, glass cards and serif display headings.
- **Auth guard**: `RequireAuth` redirects unauthenticated visitors to `/login?next=…`; the token is
  validated against `/api/auth/me` on load and cleared on 401.

---

## 13. Deployment & operations

- **Docker**: multi-stage `Dockerfile` — `node:24-alpine` builds `frontend_dist`, `python:3.11-slim`
  installs pinned Python dependencies, copies app code/dataset/processed artifacts/eval harness, runs
  as non-root uid `10001`, exposes `8000`, `HEALTHCHECK` on `/readyz`. `docker-compose.yml` runs the app
  with a named `twiggy_data` volume and requires `JWT_SECRET`; optional `postgres` service behind the
  `postgres` profile (set `DATABASE_URL=postgresql+psycopg://…`).
- **Health**: `/healthz` liveness; `/readyz` verifies DB connectivity and reports catalog counts and
  dataset SHA-256.
- **Security middleware**: request body limit (1 MB → 413 `PAYLOAD_TOO_LARGE`), security headers
  (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, CSP for static assets), CORS limited
  to configured origins + localhost for dev.
- **Reverse proxy / tunnel**: set `MCP_ALLOWED_HOSTS` to the public hostname (and
  `MCP_ALLOWED_ORIGINS` for browser-origin MCP clients) so `/mcp` does not answer `421 Misdirected
  Request`; localhost stays allowed.
- **PostgreSQL** was verified through the compose `postgres` profile (PostgreSQL 16.15): seeding,
  `/readyz`, the full frontend/API smoke script, and a 10-way concurrent `place_order` race on a single
  confirmation (one `200`, nine `409 CONFIRMATION_ALREADY_USED`, one persisted order).
- **Render + GitHub Pages (live)**: the static frontend is served directly at
  <https://govardhana23.github.io/twiggy-genie-platform/> (GitHub Pages; built with
  `NEXT_PUBLIC_BASE_PATH=/twiggy-genie-platform` and
  `NEXT_PUBLIC_API_BASE=https://twiggy-genie-govardhana.onrender.com`, with `CORS_ORIGINS` and
  `MCP_ALLOWED_ORIGINS` allowing the Pages origin) and calls the Render Docker web service at
  <https://twiggy-genie-govardhana.onrender.com/> (`/readyz`, `/docs`, `/mcp`). The Render service in
  Singapore uses a free Render PostgreSQL database for persistence; `RENDER_EXTERNAL_HOSTNAME` is
  auto-added to the MCP Host/Origin allowlist. The full 50-check smoke test passed against the
  deployed service. The Render-like runtime was also verified locally: the image listened on
  `PORT=10000`, accepted an allowlisted `Host` on `/mcp`, and rejected a forged host.
- **CI** (`.github/workflows/ci.yml`): Python 3.11 + Node 24; dataset validation with archive
  signature, `pytest -q`, `npm ci && npm run typecheck && npm run export`, and the full evaluation
  runner; uploads evaluation reports as artifacts.
- **Limitations**: hosting runs on free tiers — the Render web service spins down after 15 minutes
  without traffic (cold start on the next request), and the free Render PostgreSQL database expires
  on 2027-01-27. After expiry, keep the service online by providing a paid/persistent PostgreSQL via
  `DATABASE_URL` (or fall back to SQLite with `DATABASE_URL=sqlite:///./data/twiggy.db`, which
  re-seeds the catalog on every restart). Payment and delivery tracking are simulated; the default
  agent is deterministic/offline.

---

## 14. Error contract

All surfaces share one envelope:

```json
{"error": {"code": "ALLERGEN_VIOLATION", "message": "…", "details": {"…": "…"}}}
```

| Code | HTTP | When |
|---|---|---|
| `INVALID_REQUEST` | 400 | Malformed JSON, unknown tool, schema validation failure |
| `INVALID_PROFILE` | 400 | Invalid diet/city/email/budget/allergen/address/coordinates |
| `UNAUTHORIZED` | 401 | Missing/expired/revoked bearer token |
| `FORBIDDEN` | 403 | Reserved for authorization failures |
| `DIET_VIOLATION` | 403 | Dish violates profile diet (or requested diet) |
| `ALLERGEN_VIOLATION` | 403 | Dish contains profile/excluded/requested allergen |
| `NOT_FOUND` | 404 | Unknown dish, restaurant, order, session, token |
| `EMAIL_TAKEN` | 409 | Signup with existing email |
| `CART_HAS_OTHER_RESTAURANT` | 409 | Add from a different restaurant without `replace_cart` |
| `CART_CHANGED` | 409 | Cart/profile mutated under a confirmation (fingerprint mismatch) |
| `CART_EMPTY` | 400 | Preview with empty cart |
| `NOT_IN_CART` | 404 | Update/remove a dish not in cart |
| `CART_FULL` / `INVALID_QUANTITY` | 400 | Quantity/line/cart limits |
| `MAX_TOTAL_EXCEEDED` | 409 | Requested `max_total` exceeded while adding |
| `OUTSIDE_DELIVERY_CITY` | 409 | Dish/restaurant not in profile city |
| `RESTAURANT_CLOSED` | 409 | Checkout of a closed restaurant |
| `CONFIRMATION_INVALID` | 400 | Missing/unknown/superseded/invalidated confirmation |
| `CONFIRMATION_EXPIRED` | 409 | TTL elapsed |
| `CONFIRMATION_ALREADY_USED` | 409 | Replay or lost claim race |
| `ACK_REQUIRED` | 409 | High-value/budget order without explicit ack |
| `USER_CONFIRMATION_REQUIRED` | 409 | `place_order(user_confirmed=false)` |
| `NOT_CANCELLABLE` | 409 | Order already out for delivery/delivered/cancelled |
| `PAYLOAD_TOO_LARGE` | 413 | Request body > 1 MB |
| `METHOD_NOT_ALLOWED` | 405 | Wrong HTTP method |
| `RATE_LIMITED` | 429 | Reserved |
| `INTERNAL_ERROR` | 500 | Unexpected failure (details never leak internals) |
