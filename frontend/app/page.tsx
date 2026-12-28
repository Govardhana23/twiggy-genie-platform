"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import {
  IconArrowRight,
  IconBolt,
  IconCart,
  IconCheck,
  IconFlame,
  IconLock,
  IconPlug,
  IconReceipt,
  IconShield,
  IconSparkle,
  IconTerminal,
} from "@/components/Icons";
import { useApp } from "@/components/Providers";
import { API_BASE, api, errorMessage } from "@/lib/api";

const FEATURES = [
  {
    icon: IconShield,
    title: "Safety lives in the backend",
    body: "Diet, allergens, delivery city, restaurant open state and catalog prices are enforced by the API on every channel — chat, REST or MCP. Prompts can't switch them off.",
    tone: "saffron",
  },
  {
    icon: IconBolt,
    title: "Prices come from the database",
    body: "Every line total is the catalog dish price × quantity at preview and placement time. Delivery fee and tax are ₹0. Client-supplied prices are ignored.",
    tone: "gold",
  },
  {
    icon: IconLock,
    title: "Explicit, single-use approvals",
    body: "Nothing is ordered until you confirm a live preview. Confirmation IDs expire, work once, and bind to the exact cart. Above ₹2,000 takes a second explicit yes.",
    tone: "emerald",
  },
  {
    icon: IconPlug,
    title: "A real 8-tool MCP server",
    body: "Point any Streamable HTTP MCP client at /mcp with a bearer token and get the same eight commerce tools, with per-user profiles and audited tool calls.",
    tone: "violet",
  },
  {
    icon: IconFlame,
    title: "Honest about conflicts",
    body: "If every dish in a cuisine conflicts with an allergy — like soy across the supplied Chinese menus — Genie says so, explains why and offers real safe alternatives instead of guessing.",
    tone: "rose",
  },
  {
    icon: IconReceipt,
    title: "Transparent by design",
    body: "Watch each tool call as it happens, inspect the arguments, then track your order through a simulated kitchen-to-doorstep timeline.",
    tone: "sky",
  },
];

const STEPS = [
  {
    n: "01",
    title: "Tell Genie what you feel like",
    body: "A craving, a cuisine, a budget, a quantity — or something vague. Genie clarifies when it needs to, using real dishes in your city.",
  },
  {
    n: "02",
    title: "Review a real preview",
    body: "Restaurant, items, live catalog prices, ETA and your profile-locked delivery address. Confirmations are short-lived and single-use.",
  },
  {
    n: "03",
    title: "Confirm. Then track it.",
    body: "One explicit yes places the order. High-value orders get a second check. Track or cancel from chat, the Orders page or MCP.",
  },
];

const PROMPTS = [
  "order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian",
  "get me a light jain lunch",
  "chicken biryani for two",
  "something nice",
  "order 10 paneer biryanis for the office",
  "show me the menu at R001",
];

export default function LandingPage() {
  const { user, setSession, toast } = useApp();
  const router = useRouter();
  const [guestBusy, setGuestBusy] = useState(false);

  async function tryGuest() {
    if (guestBusy) return;
    setGuestBusy(true);
    try {
      const res = await api.evalToken({ city: "Bengaluru", diet: "nonveg", allergens: [] });
      await setSession(res.token, res.user);
      toast("Guest profile ready — an isolated throwaway account for this browser.", "success");
      router.push("/chat");
    } catch (err) {
      toast(errorMessage(err), "error");
    } finally {
      setGuestBusy(false);
    }
  }

  const promptHref = (prompt: string) => (user ? `/chat?prompt=${encodeURIComponent(prompt)}` : "/signup");

  return (
    <div className="landing">
      <section className="hero">
        <div className="hero-glow hero-glow-a" aria-hidden="true" />
        <div className="hero-glow hero-glow-b" aria-hidden="true" />
        <div className="hero-grid" aria-hidden="true" />
        <div className="hero-inner">
          <div className="hero-copy">
            <span className="eyebrow-badge">
              <IconSparkle size={14} /> Twiggy Genie · an ordering agent with a spine
            </span>
            <h1>
              Dinner is a conversation.
              <br />
              <em>Safety is code.</em>
            </h1>
            <p className="hero-lede">
              Tell Genie your craving in plain language. It searches 120 real restaurants and 3,000 catalog dishes in your
              city, respects your diet and allergies down to the last allergen, and never places an order without your
              explicit yes.
            </p>
            <div className="hero-cta">
              {user ? (
                <Link href="/chat" className="btn btn-primary btn-lg">
                  Open Genie <IconArrowRight size={18} />
                </Link>
              ) : (
                <>
                  <Link href="/signup" className="btn btn-primary btn-lg">
                    Start ordering <IconArrowRight size={18} />
                  </Link>
                  <button type="button" className="btn btn-secondary btn-lg" onClick={() => void tryGuest()} disabled={guestBusy}>
                    {guestBusy ? "Warming up the lamp…" : "Try a guest profile"}
                  </button>
                </>
              )}
              <Link href="/connect" className="btn btn-ghost btn-lg">
                <IconPlug size={17} /> Connect over MCP
              </Link>
            </div>
            <p className="hero-note">
              Guest mode creates an isolated demo profile with no signup. Orders are simulated in a deterministic kitchen —
              no payments, no real delivery.
            </p>
          </div>

          <div className="hero-visual" aria-hidden="true">
            <div className="hero-orbit hero-orbit-a" />
            <div className="hero-orbit hero-orbit-b" />
            <div className="hero-card">
              <div className="hero-card-top">
                <span className="mini-avatar">
                  <IconSparkle size={15} />
                </span>
                <div className="hero-card-title">
                  <strong>Genie</strong>
                  <span>ordering copilot · online</span>
                </div>
                <span className="live-pill">
                  <span className="live-dot" /> live
                </span>
              </div>
              <div className="hero-bubble hero-bubble-user">Something spicy under ₹300, no peanuts — vegetarian please</div>
              <div className="hero-bubble hero-bubble-bot">
                I found a real, peanut-free vegetarian dish within your budget. I&apos;ve prepared a preview — nothing is
                ordered until you say so.
              </div>
              <div className="hero-checks">
                <span><IconCheck size={13} /> Diet · veg</span>
                <span><IconCheck size={13} /> Peanut-free</span>
                <span><IconCheck size={13} /> DB price ≤ ₹300</span>
                <span><IconCheck size={13} /> In your city</span>
                <span><IconCheck size={13} /> Open now</span>
                <span className="hero-check-warn"><IconLock size={12} /> Approval needed</span>
              </div>
              <div className="hero-card-foot">
                <span className="hero-foot-dot ok" /> search_restaurants
                <span className="hero-foot-arrow">→</span>
                add_to_cart
                <span className="hero-foot-arrow">→</span>
                preview_order
              </div>
            </div>
            <div className="hero-float hero-float-a">
              <span className="hero-float-icon"><IconLock size={15} /></span>
              <div>
                <strong>Single-use confirmation</strong>
                <span>bound to this exact cart</span>
              </div>
            </div>
            <div className="hero-float hero-float-b">
              <span className="hero-float-icon"><IconShield size={15} /></span>
              <div>
                <strong>Server-enforced rules</strong>
                <span>on REST, chat and MCP</span>
              </div>
            </div>
          </div>
        </div>

        <div className="hero-stats-wrap">
          <div className="hero-stats">
            <div><strong>120</strong><span>real restaurants</span></div>
            <div><strong>3,000</strong><span>catalog dishes</span></div>
            <div><strong>6</strong><span>delivery cities</span></div>
            <div><strong>40/40</strong><span>supplied intents passed*</span></div>
            <div><strong>21/21</strong><span>backend &amp; MCP checks*</span></div>
          </div>
          <p className="stats-footnote">
            *Measured by <code>evaluations/runner.py</code> against a live local server and a fresh database; reports are
            committed under <code>evaluations/reports/</code>.
          </p>
        </div>
      </section>

      <section className="section features-section">
        <div className="section-head">
          <span className="eyebrow">Why it&apos;s different</span>
          <h2>Delightful on the surface. <em>Stubborn underneath.</em></h2>
          <p>Most ordering demos trust the model. Twiggy Genie trusts the database — and lets the conversation be warm anyway.</p>
        </div>
        <div className="feature-grid">
          {FEATURES.map((f) => {
            const Icon = f.icon;
            return (
              <article key={f.title} className="feature-card">
                <span className={`feature-icon tone-${f.tone}`}>
                  <Icon size={21} />
                </span>
                <h3>{f.title}</h3>
                <p>{f.body}</p>
              </article>
            );
          })}
        </div>
      </section>

      <section className="section how-section">
        <div className="section-head">
          <span className="eyebrow">How it works</span>
          <h2>From &ldquo;I&apos;m hungry&rdquo; to <em>order placed</em> in three honest steps.</h2>
        </div>
        <div className="steps-grid">
          {STEPS.map((s) => (
            <article key={s.n} className="step-card">
              <span className="step-number">{s.n}</span>
              <h3>{s.title}</h3>
              <p>{s.body}</p>
            </article>
          ))}
        </div>
      </section>

      <section className="section prompts-section">
        <div className="prompts-panel">
          <div className="prompts-copy">
            <span className="eyebrow">Try saying</span>
            <h2>Real requests. <em>Real catalog.</em> Real guardrails.</h2>
            <p>
              These are drawn from the supplied 40-intent set. Sign in or start a guest profile, then tap one to send it to
              Genie.
            </p>
            <div className="prompt-chips">
              {PROMPTS.map((p) => (
                <Link key={p} href={promptHref(p)} className="prompt-chip">
                  <IconCart size={14} /> {p}
                </Link>
              ))}
            </div>
          </div>
          <div className="prompts-art" aria-hidden="true">
            <div className="guardrail-card">
              <span className="eyebrow">Guardrail snapshot</span>
              <ul>
                <li><IconCheck size={15} /> Diet &amp; allergens checked before add-to-cart</li>
                <li><IconCheck size={15} /> Only open restaurants in your delivery city</li>
                <li><IconCheck size={15} /> Catalog prices &amp; quantities recomputed server-side</li>
                <li><IconCheck size={15} /> Preview confirmation required — single use, expires</li>
                <li><IconCheck size={15} /> +₹2,000 or over budget triggers a second explicit yes</li>
                <li><IconCheck size={15} /> Prompt-injected descriptions sanitized</li>
              </ul>
            </div>
          </div>
        </div>
      </section>

      <section className="section mcp-section">
        <div className="mcp-panel">
          <div className="mcp-copy">
            <span className="eyebrow">Built for agents</span>
            <h2>An MCP server that takes safety as seriously as your chat.</h2>
            <p>
              <code>/mcp</code> speaks Streamable HTTP with bearer-token auth. The same eight tools power the chat, the REST
              API and external MCP clients — with per-user profiles and an audit trail of every call.
            </p>
            <div className="mcp-tools">
              {[
                "search_restaurants",
                "get_menu",
                "add_to_cart",
                "view_cart",
                "preview_order",
                "place_order",
                "track_order",
                "cancel_order",
              ].map((t) => (
                <span key={t} className="code-chip">{t}</span>
              ))}
            </div>
            <Link href="/connect" className="btn btn-primary">
              <IconTerminal size={17} /> Set up MCP access
            </Link>
          </div>
          <div className="mcp-code" aria-hidden="true">
            <div className="code-window-bar">
              <span /><span /><span />
              <em>claude_desktop_config.json</em>
            </div>
            <pre>{`{
  "mcpServers": {
    "twiggy-genie": {
      "type": "http",
      "url": "https://your-host/mcp",
      "headers": {
        "Authorization": "Bearer <your-token>"
      }
    }
  }
}`}</pre>
          </div>
        </div>
      </section>

      <section className="section final-cta-section">
        <div className="final-cta">
          <div className="final-cta-glow" aria-hidden="true" />
          <span className="eyebrow">Hungry yet?</span>
          <h2>Let Genie grant something <em>safe, real and delicious.</em></h2>
          <p>Create a profile in under a minute, or take a guest profile for a spin.</p>
          <div className="hero-cta hero-cta-center">
            {user ? (
              <Link href="/chat" className="btn btn-primary btn-lg">
                Open Genie <IconArrowRight size={18} />
              </Link>
            ) : (
              <>
                <Link href="/signup" className="btn btn-primary btn-lg">
                  Create your profile <IconArrowRight size={18} />
                </Link>
                <button type="button" className="btn btn-secondary btn-lg" onClick={() => void tryGuest()} disabled={guestBusy}>
                  {guestBusy ? "Warming up…" : "Try a guest profile"}
                </button>
              </>
            )}
          </div>
        </div>
      </section>

      <footer className="site-footer">
        <div className="footer-inner">
          <div className="footer-brand">
            <span className="footer-mark"><IconSparkle size={16} /></span>
            <div>
              <strong>Twiggy Genie</strong>
              <p>Food, granted wisely. Built on the supplied Twiggy Genie v1 dataset — 120 restaurants, 3,000 dishes, 40 intents.</p>
            </div>
          </div>
          <div className="footer-links">
            <div>
              <span className="eyebrow">Product</span>
              <Link href="/chat">Chat with Genie</Link>
              <Link href="/orders">Orders</Link>
              <Link href="/profile">Profile &amp; safety</Link>
            </div>
            <div>
              <span className="eyebrow">Developers</span>
              <Link href="/connect">Connect MCP</Link>
              <a href={`${API_BASE}/docs`} target="_blank" rel="noreferrer">REST API docs</a>
              <a href={`${API_BASE}/api/meta`} target="_blank" rel="noreferrer">API metadata</a>
            </div>
          </div>
        </div>
        <div className="footer-base">
          <span>Orders are simulated for demonstration. No real payments or deliveries.</span>
          <span>Evaluation reports: <code>evaluations/reports/eval_report.md</code></span>
        </div>
      </footer>
    </div>
  );
}
