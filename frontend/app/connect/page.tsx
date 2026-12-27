"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import type { FormEvent } from "react";

import {
  IconAlert,
  IconCheck,
  IconCopy,
  IconKey,
  IconLock,
  IconPlug,
  IconRefresh,
  IconTerminal,
  IconTrash,
} from "@/components/Icons";
import { RequireAuth } from "@/components/RequireAuth";
import { useApp } from "@/components/Providers";
import { ApiError, api, errorMessage } from "@/lib/api";
import { dateTime } from "@/lib/format";
import type { ApiTokenRecord, CreatedToken, ToolInfo } from "@/lib/types";

const FALLBACK_TOOLS: ToolInfo[] = [
  { name: "search_restaurants", summary: "Search real restaurants and dishes in the catalog." },
  { name: "get_menu", summary: "Fetch a restaurant's menu with safety flags." },
  { name: "add_to_cart", summary: "Add a catalog dish to the cart." },
  { name: "view_cart", summary: "Inspect the current cart, totals and warnings." },
  { name: "preview_order", summary: "Validate the cart and issue a single-use confirmation." },
  { name: "place_order", summary: "Place an order using a valid confirmation." },
  { name: "track_order", summary: "Track an order's simulated lifecycle." },
  { name: "cancel_order", summary: "Cancel an order while it is still eligible." },
];

const TOOL_EXAMPLES: Record<string, Record<string, unknown>> = {
  search_restaurants: { city: "Bengaluru", dish_query: "biryani", diet: "veg", max_price: 300 },
  get_menu: { restaurant_id: "R001" },
  add_to_cart: { dish_id: "D0001", quantity: 1 },
  view_cart: {},
  preview_order: {},
  place_order: { confirmation_id: "<from preview_order>" },
  track_order: {},
  cancel_order: { order_id: "<order_id from place_order>" },
};

interface ToolCallRecord {
  id: string;
  tool_name: string;
  ok: boolean;
  channel: string;
  error_code?: string | null;
  duration_ms?: number | null;
  result_summary?: string | null;
  created_at?: string;
}

export default function ConnectPage() {
  return (
    <RequireAuth>
      <ConnectView />
    </RequireAuth>
  );
}

function ConnectView() {
  const { meta, toast, signOut } = useApp();
  const tools = meta?.tools?.length ? meta.tools : FALLBACK_TOOLS;

  const [tokens, setTokens] = useState<ApiTokenRecord[]>([]);
  const [calls, setCalls] = useState<ToolCallRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [tokenName, setTokenName] = useState("");
  const [creating, setCreating] = useState(false);
  const [created, setCreated] = useState<CreatedToken | null>(null);
  const [revokingId, setRevokingId] = useState<string | null>(null);
  const [activeTool, setActiveTool] = useState(tools[0]?.name || "search_restaurants");
  const [origin, setOrigin] = useState("http://localhost:8000");
  const [copied, setCopied] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (typeof window !== "undefined") setOrigin(window.location.origin);
  }, []);

  const loadAll = useCallback(async () => {
    try {
      const [tokenRes, callRes] = await Promise.all([
        api.listTokens(),
        fetchCalls(),
      ]);
      setTokens(tokenRes.tokens || []);
      setCalls(callRes);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        void signOut();
        return;
      }
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }, [signOut]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const mcpUrl = `${origin}/mcp`;
  const apiBase = `${origin}`;

  async function copy(text: string, key: string) {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(key);
      window.setTimeout(() => setCopied((cur) => (cur === key ? null : cur)), 1800);
    } catch {
      toast("Could not access the clipboard — select and copy manually.", "error");
    }
  }

  async function createToken(e: FormEvent) {
    e.preventDefault();
    if (creating) return;
    setCreating(true);
    setError(null);
    try {
      const res = await api.createToken(tokenName.trim() || "MCP client");
      setCreated(res);
      setTokenName("");
      toast("API token created. Copy it now — it won't be shown again.", "success");
      await loadAll();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        void signOut();
        return;
      }
      setError(errorMessage(err));
    } finally {
      setCreating(false);
    }
  }

  async function revokeToken(id: string) {
    setRevokingId(id);
    try {
      await api.revokeToken(id);
      setTokens((prev) =>
        prev.map((t) => (t.id === id ? { ...t, revoked: true, revoked_at: new Date().toISOString() } : t)),
      );
      if (created?.token_id === id) setCreated(null);
      toast("Token revoked.", "success");
    } catch (err) {
      toast(errorMessage(err), "error");
    } finally {
      setRevokingId(null);
    }
  }

  const activeToken = created?.token || "<your-api-token>";

  const snippets = useMemo(() => {
    const claude = JSON.stringify(
      {
        mcpServers: {
          "twiggy-genie": {
            type: "http",
            url: mcpUrl,
            headers: { Authorization: `Bearer ${activeToken}` },
          },
        },
      },
      null,
      2,
    );

    const curlList = [
      `curl -sS -X POST ${apiBase}/mcp \\`,
      `  -H "Authorization: Bearer ${activeToken}" \\`,
      `  -H "Content-Type: application/json" \\`,
      `  -H "Accept: application/json, text/event-stream" \\`,
      `  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'`,
    ].join("\n");

    const restExample = [
      `curl -sS -X POST ${apiBase}/api/${activeTool} \\`,
      `  -H "Authorization: Bearer ${activeToken}" \\`,
      `  -H "Content-Type: application/json" \\`,
      `  -d '${JSON.stringify(TOOL_EXAMPLES[activeTool] || {})}'`,
    ].join("\n");

    const callExample = [
      `curl -sS -X POST ${apiBase}/mcp \\`,
      `  -H "Authorization: Bearer ${activeToken}" \\`,
      `  -H "Content-Type: application/json" \\`,
      `  -H "Accept: application/json, text/event-stream" \\`,
      `  -d '${JSON.stringify({
        jsonrpc: "2.0",
        id: 2,
        method: "tools/call",
        params: { name: activeTool, arguments: TOOL_EXAMPLES[activeTool] || {} },
      })}'`,
    ].join("\n");

    return { claude, curlList, restExample, callExample };
  }, [activeTool, activeToken, apiBase, mcpUrl]);

  const activeTokenCount = tokens.filter((t) => !t.revoked).length;

  return (
    <div className="page connect-page">
      <header className="page-head">
        <div>
          <span className="eyebrow">For agents &amp; developers</span>
          <h1>Connect over MCP</h1>
          <p>
            Twiggy Genie exposes the same eight commerce tools over Streamable HTTP at <code>/mcp</code> and as REST
            endpoints at <code>/api/&lt;tool_name&gt;</code>. Both share your profile and the same backend guardrails.
          </p>
        </div>
        <button type="button" className="btn btn-secondary" onClick={() => void loadAll()}>
          <IconRefresh size={16} /> Refresh
        </button>
      </header>

      {error ? (
        <div className="notice notice-error" role="alert">
          <IconAlert size={16} /> {error}
        </div>
      ) : null}

      <div className="connect-hero-grid">
        <section className="detail-card endpoint-card">
          <span className="eyebrow">Streamable HTTP endpoint</span>
          <div className="endpoint-row">
            <code className="endpoint-url">{mcpUrl}</code>
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => void copy(mcpUrl, "mcp-url")}>
              {copied === "mcp-url" ? <IconCheck size={14} /> : <IconCopy size={14} />} {copied === "mcp-url" ? "Copied" : "Copy"}
            </button>
          </div>
          <dl className="endpoint-facts">
            <div>
              <dt>Transport</dt>
              <dd>{meta?.mcp?.transport || "streamable-http"}</dd>
            </div>
            <div>
              <dt>Auth</dt>
              <dd>
                <IconLock size={13} /> {meta?.mcp?.auth || "Authorization: Bearer <token>"}
              </dd>
            </div>
            <div>
              <dt>State</dt>
              <dd>{meta?.mcp?.stateless ? "Stateless (FastMCP)" : "Stateful"}</dd>
            </div>
            <div>
              <dt>REST mirror</dt>
              <dd>
                <code>/api/&lt;tool_name&gt;</code>
              </dd>
            </div>
          </dl>
        </section>

        <section className="detail-card token-create-card">
          <span className="eyebrow">API tokens</span>
          <h3>Create a bearer token</h3>
          <p className="muted small">
            Tokens identify you to the MCP server and the REST API. They are stored hashed — the full value is shown only
            once. You have {activeTokenCount} active token{activeTokenCount === 1 ? "" : "s"}.
          </p>
          <form className="inline-add" onSubmit={createToken}>
            <input
              type="text"
              className="input input-sm"
              value={tokenName}
              onChange={(e) => setTokenName(e.target.value)}
              placeholder="e.g. Claude Desktop"
              aria-label="Token name"
              maxLength={120}
            />
            <button type="submit" className="btn btn-primary btn-sm" disabled={creating}>
              <IconKey size={14} /> {creating ? "Creating…" : "Create token"}
            </button>
          </form>

          {created ? (
            <div className="token-reveal" role="status">
              <div className="token-reveal-head">
                <strong>
                  <IconCheck size={14} /> New token: {created.name}
                </strong>
                <button type="button" className="btn btn-secondary btn-xs" onClick={() => void copy(created.token, "new-token")}>
                  {copied === "new-token" ? <IconCheck size={13} /> : <IconCopy size={13} />} {copied === "new-token" ? "Copied" : "Copy"}
                </button>
              </div>
              <code className="token-value">{created.token}</code>
              <span className="muted tiny">
                Copy it now. Expires {created.expires_at ? dateTime(created.expires_at) : "never"}.
              </span>
            </div>
          ) : null}
        </section>
      </div>

      <section className="detail-card connect-section">
        <div className="detail-card-head">
          <div>
            <span className="eyebrow">Client setup</span>
            <h3>Point your MCP client at Twiggy Genie</h3>
          </div>
          <span className="pill pill-muted">
            <IconPlug size={12} /> 8 tools · shared profile
          </span>
        </div>
        <div className="snippet-grid">
          <SnippetBlock
            title="MCP client config"
            subtitle="Claude Desktop / Cursor / Windsurf style"
            code={snippets.claude}
            copied={copied === "claude"}
            onCopy={() => void copy(snippets.claude, "claude")}
          />
          <SnippetBlock
            title="List MCP tools (curl)"
            subtitle="JSON-RPC tools/list over Streamable HTTP"
            code={snippets.curlList}
            copied={copied === "curl-list"}
            onCopy={() => void copy(snippets.curlList, "curl-list")}
          />
        </div>
      </section>

      <section className="detail-card connect-section">
        <div className="detail-card-head">
          <div>
            <span className="eyebrow">The eight tools</span>
            <h3>Same names on MCP and REST</h3>
          </div>
          <span className="muted tiny">Select a tool to see its request payload</span>
        </div>
        <div className="tool-tabs" role="tablist" aria-label="Commerce tools">
          {tools.map((t) => (
            <button
              key={t.name}
              type="button"
              role="tab"
              aria-selected={activeTool === t.name}
              className={`tool-tab${activeTool === t.name ? " active" : ""}`}
              onClick={() => setActiveTool(t.name)}
            >
              <code>{t.name}</code>
            </button>
          ))}
        </div>
        <p className="tool-summary">
          {tools.find((t) => t.name === activeTool)?.summary || ""}
        </p>
        <div className="snippet-grid">
          <SnippetBlock
            title={`REST · POST /api/${activeTool}`}
            subtitle="Same JSON arguments, same response, same errors"
            code={snippets.restExample}
            copied={copied === "rest"}
            onCopy={() => void copy(snippets.restExample, "rest")}
          />
          <SnippetBlock
            title={`MCP · tools/call → ${activeTool}`}
            subtitle="JSON-RPC over the /mcp Streamable HTTP endpoint"
            code={snippets.callExample}
            copied={copied === "mcp-call"}
            onCopy={() => void copy(snippets.callExample, "mcp-call")}
          />
        </div>
        <div className="notice notice-info">
          <IconTerminal size={16} />
          <span>
            Tool failures return a structured error envelope{" "}
            <code>{`{ "error": { "code": "...", "message": "...", "details": {...} } }`}</code> — over REST as JSON with an
            HTTP 4xx/5xx status, and over MCP as an <code>isError: true</code> tool result containing the same JSON. Over
            MCP the text is prefixed with <code>Error executing tool &lt;name&gt;: </code> before the JSON.
          </span>
        </div>
      </section>

      <div className="connect-two-col">
        <section className="detail-card connect-section">
          <div className="detail-card-head">
            <div>
              <span className="eyebrow">Credentials</span>
              <h3>Your tokens</h3>
            </div>
            <span className="muted tiny">{tokens.length} total</span>
          </div>
          {loading ? (
            <div className="page-loader page-loader-inline">
              <span className="spinner" aria-hidden="true" /> <span>Loading tokens…</span>
            </div>
          ) : tokens.length === 0 ? (
            <p className="muted small">No tokens yet. Your web session token is separate from the API tokens created here.</p>
          ) : (
            <ul className="token-list">
              {tokens.map((t) => (
                <li key={t.id} className={`token-row${t.revoked ? " token-revoked" : ""}`}>
                  <div className="token-row-main">
                    <strong>{t.name || "Unnamed token"}</strong>
                    <span className="muted tiny">
                      {t.kind === "session" ? "Web session" : "API token"} · created {dateTime(t.created_at)}
                      {t.expires_at ? ` · expires ${dateTime(t.expires_at)}` : ""}
                      {t.revoked ? ` · revoked ${dateTime(t.revoked_at)}` : ""}
                    </span>
                  </div>
                  {t.revoked ? (
                    <span className="pill pill-muted">Revoked</span>
                  ) : (
                    <button
                      type="button"
                      className="btn btn-danger-ghost btn-xs"
                      onClick={() => void revokeToken(t.id)}
                      disabled={revokingId === t.id}
                    >
                      <IconTrash size={13} /> {revokingId === t.id ? "Revoking…" : "Revoke"}
                    </button>
                  )}
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="detail-card connect-section">
          <div className="detail-card-head">
            <div>
              <span className="eyebrow">Audit trail</span>
              <h3>Recent tool calls</h3>
            </div>
            <span className="muted tiny">REST · chat · MCP</span>
          </div>
          {loading ? (
            <div className="page-loader page-loader-inline">
              <span className="spinner" aria-hidden="true" /> <span>Loading tool calls…</span>
            </div>
          ) : calls.length === 0 ? (
            <p className="muted small">No tool calls yet. Ask Genie for something in chat or call a tool to see it logged here.</p>
          ) : (
            <ul className="call-list">
              {calls.map((c) => (
                <li key={c.id} className="call-row">
                  <span className={`pill ${c.ok ? "pill-good" : "pill-bad"}`}>{c.ok ? "OK" : c.error_code || "ERROR"}</span>
                  <div className="call-row-main">
                    <strong className="mono">{c.tool_name}</strong>
                    <span className="muted tiny">
                      {c.channel}
                      {typeof c.duration_ms === "number" ? ` · ${c.duration_ms} ms` : ""} · {dateTime(c.created_at)}
                    </span>
                    {c.result_summary ? <span className="call-summary">{c.result_summary}</span> : null}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>
    </div>
  );
}

async function fetchCalls(): Promise<ToolCallRecord[]> {
  const token = typeof window !== "undefined" ? window.localStorage.getItem("twiggy_genie_token") : null;
  const base = (process.env.NEXT_PUBLIC_API_BASE || "").replace(/\/+$/, "");
  const res = await fetch(`${base}/api/tool_calls?limit=15`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
    cache: "no-store",
  });
  if (!res.ok) throw new ApiError(res.status, "HTTP_ERROR", "Could not load tool calls.");
  const data = (await res.json()) as { tool_calls?: ToolCallRecord[] };
  return data.tool_calls || [];
}

function SnippetBlock({
  title,
  subtitle,
  code,
  copied,
  onCopy,
}: {
  title: string;
  subtitle: string;
  code: string;
  copied: boolean;
  onCopy: () => void;
}) {
  return (
    <div className="snippet-block">
      <div className="snippet-head">
        <div>
          <strong>{title}</strong>
          <span className="muted tiny">{subtitle}</span>
        </div>
        <button type="button" className="btn btn-secondary btn-xs" onClick={onCopy}>
          {copied ? <IconCheck size={13} /> : <IconCopy size={13} />} {copied ? "Copied" : "Copy"}
        </button>
      </div>
      <pre className="snippet-code">
        <code>{code}</code>
      </pre>
    </div>
  );
}
