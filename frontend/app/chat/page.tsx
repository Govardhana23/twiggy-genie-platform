"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent, KeyboardEvent } from "react";

import {
  IconAlert,
  IconArrowRight,
  IconCart,
  IconCheck,
  IconClock,
  IconFlame,
  IconFood,
  IconLeaf,
  IconLock,
  IconMapPin,
  IconMenu,
  IconPlus,
  IconReceipt,
  IconRefresh,
  IconSend,
  IconShield,
  IconSparkle,
  IconTrash,
  IconX,
} from "@/components/Icons";
import { LogoMark } from "@/components/Logo";
import { RequireAuth } from "@/components/RequireAuth";
import { TraceChain } from "@/components/TraceChain";
import { useApp } from "@/components/Providers";
import { ApiError, api, errorMessage, streamChat } from "@/lib/api";
import {
  allergenLabel,
  clockTime,
  countdown,
  dietLabel,
  relativeTime,
  rupees,
  secondsUntil,
  vegLabel,
} from "@/lib/format";
import type {
  ChatResponse,
  ChatSessionSummary,
  MessageMeta,
  OptionItem,
  Pending,
  SafetyInfo,
  Trace,
} from "@/lib/types";

interface UiMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  traces: Trace[];
  meta: MessageMeta;
  created_at?: string;
}

interface StreamingState {
  traces: Trace[];
  text: string;
}

const SUGGESTIONS = [
  {
    icon: IconFlame,
    title: "Something spicy",
    sub: "Under ₹300 · no peanuts · veg",
    prompt: "order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian",
  },
  {
    icon: IconLeaf,
    title: "A light Jain lunch",
    sub: "Gentle, Jain-friendly dishes",
    prompt: "get me a light jain lunch",
  },
  {
    icon: IconFood,
    title: "Chicken biryani for two",
    sub: "Two portions from the real catalog",
    prompt: "chicken biryani for two",
  },
  {
    icon: IconSparkle,
    title: "Surprise me",
    sub: "Genie asks what you fancy first",
    prompt: "something nice",
  },
  {
    icon: IconCart,
    title: "Office order for ten",
    sub: "See the extra high-value confirmation",
    prompt: "order 10 paneer biryanis for the office",
  },
  {
    icon: IconReceipt,
    title: "Track my order",
    sub: "Simulated kitchen-to-door timeline",
    prompt: "track my order",
  },
];

function metaFromResponse(r: ChatResponse): MessageMeta {
  return {
    intent: r.intent,
    stage: r.stage,
    pending: r.pending,
    options: r.options || [],
    requires_confirmation: r.requires_confirmation,
    requires_high_value_confirmation: r.requires_high_value_confirmation,
    confirmation: r.confirmation,
    order: r.order
      ? { order_id: r.order.order_id, status: r.order.status, total: r.order.total }
      : null,
    safety: r.safety,
  };
}

function isConfirmationPending(pending: Pending | null | undefined): boolean {
  return !!pending && (pending.type === "confirmation" || pending.type === "high_value_confirmation");
}

export default function ChatPage() {
  return (
    <RequireAuth>
      <ChatWorkspace />
    </RequireAuth>
  );
}

function ChatWorkspace() {
  const {
    user,
    cart,
    refreshCart,
    openCart,
    toast,
    signOut,
  } = useApp();

  const [messages, setMessages] = useState<UiMessage[]>([]);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const sessionIdRef = useRef<string | null>(null);
  const [sessions, setSessions] = useState<ChatSessionSummary[]>([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const sendingRef = useRef(false);
  const [streaming, setStreaming] = useState<StreamingState | null>(null);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [loadingSession, setLoadingSession] = useState(false);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [pendingAutoPrompt, setPendingAutoPrompt] = useState<string | null>(null);
  const bootstrappedRef = useRef(false);
  const abortRef = useRef<AbortController | null>(null);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);

  const refreshSessions = useCallback(async () => {
    try {
      const res = await api.listSessions();
      setSessions(res.sessions || []);
    } catch {
      /* non-critical */
    }
  }, []);

  const scrollToBottom = useCallback((smooth: boolean) => {
    const el = scrollRef.current;
    if (!el) return;
    el.scrollTo({ top: el.scrollHeight, behavior: smooth ? "smooth" : "auto" });
  }, []);

  const startNewChat = useCallback(() => {
    if (sendingRef.current) return;
    setMessages([]);
    setSessionId(null);
    sessionIdRef.current = null;
    setStreaming(null);
    setErrorBanner(null);
    setInput("");
    setSidebarOpen(false);
    setConfirmDeleteId(null);
    if (typeof window !== "undefined") window.history.replaceState(null, "", "/chat");
    window.setTimeout(() => textareaRef.current?.focus(), 40);
  }, []);

  const loadSession = useCallback(
    async (id: string, updateUrl = true, quiet = false) => {
      if (sendingRef.current) return;
      setLoadingSession(true);
      setErrorBanner(null);
      try {
        const res = await api.getSession(id);
        const msgs: UiMessage[] = (res.session.messages || []).map((m) => ({
          id: m.id,
          role: m.role === "user" ? "user" : "assistant",
          content: m.content,
          traces: m.traces || [],
          meta: m.meta || {},
          created_at: m.created_at,
        }));
        setMessages(msgs);
        setSessionId(id);
        sessionIdRef.current = id;
        setStreaming(null);
        setSidebarOpen(false);
        setConfirmDeleteId(null);
        if (updateUrl && typeof window !== "undefined") {
          window.history.replaceState(null, "", `/chat?session=${encodeURIComponent(id)}`);
        }
      } catch (err) {
        if (!quiet) toast(errorMessage(err), "error");
        if (err instanceof ApiError && err.status === 404) startNewChat();
      } finally {
        setLoadingSession(false);
      }
    },
    [startNewChat, toast],
  );

  const deleteSession = useCallback(
    async (id: string) => {
      try {
        await api.deleteSession(id);
        setConfirmDeleteId(null);
        setSessions((prev) => prev.filter((s) => s.id !== id));
        if (sessionIdRef.current === id) startNewChat();
        toast("Chat deleted.", "success");
      } catch (err) {
        toast(errorMessage(err), "error");
      }
    },
    [startNewChat, toast],
  );

  // First authenticated mount: load session list and honour ?session / ?prompt.
  useEffect(() => {
    if (!user || bootstrappedRef.current) return;
    bootstrappedRef.current = true;
    void refreshSessions();
    const params = new URLSearchParams(window.location.search);
    const sid = params.get("session");
    const prompt = params.get("prompt");
    if (sid) {
      void loadSession(sid, false, true);
    } else if (prompt && prompt.trim()) {
      window.history.replaceState(null, "", "/chat");
      setPendingAutoPrompt(prompt.trim());
    }
  }, [user, refreshSessions, loadSession]);

  // Abort an in-flight stream if the page unmounts.
  useEffect(() => {
    return () => abortRef.current?.abort();
  }, []);

  // Trigger a prompt handed over through the URL (e.g. from the cart drawer).
  useEffect(() => {
    if (!pendingAutoPrompt || sendingRef.current) return;
    const prompt = pendingAutoPrompt;
    setPendingAutoPrompt(null);
    void handleSend(prompt);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pendingAutoPrompt]);

  // Keep the transcript pinned to the newest content.
  useEffect(() => {
    scrollToBottom(!streaming);
  }, [messages, streaming?.text, streaming?.traces.length, streaming, scrollToBottom]);

  // Auto-grow the composer.
  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 150)}px`;
  }, [input]);

  async function handleSend(raw: string) {
    const message = raw.trim();
    if (!message || sendingRef.current) return;
    sendingRef.current = true;
    setSending(true);
    setErrorBanner(null);
    setInput("");
    setStreaming({ traces: [], text: "" });
    setConfirmDeleteId(null);

    const optimisticUser: UiMessage = {
      id: `local-user-${Date.now()}`,
      role: "user",
      content: message,
      traces: [],
      meta: {},
      created_at: new Date().toISOString(),
    };
    setMessages((prev) => [...prev, optimisticUser]);

    const controller = new AbortController();
    abortRef.current = controller;
    try {
      const response = await streamChat(
        { message, session_id: sessionIdRef.current },
        {
          onTrace: (trace) =>
            setStreaming((prev) =>
              prev ? { ...prev, traces: [...prev.traces, trace] } : { traces: [trace], text: "" },
            ),
          onToken: (delta) =>
            setStreaming((prev) =>
              prev ? { ...prev, text: prev.text + delta } : { traces: [], text: delta },
            ),
        },
        controller.signal,
      );
      const assistant: UiMessage = {
        id: response.message_id || `local-a-${Date.now()}`,
        role: "assistant",
        content: response.reply || "",
        traces: response.traces || [],
        meta: metaFromResponse(response),
        created_at: new Date().toISOString(),
      };
      setMessages((prev) => [...prev, assistant]);
      setStreaming(null);
      if (response.session_id) {
        sessionIdRef.current = response.session_id;
        setSessionId(response.session_id);
        if (typeof window !== "undefined") {
          window.history.replaceState(null, "", `/chat?session=${encodeURIComponent(response.session_id)}`);
        }
      }
      void refreshSessions();
      void refreshCart();
    } catch (err) {
      setStreaming(null);
      if ((err as Error)?.name === "AbortError") {
        return;
      }
      // Roll back the optimistic user message and put the text back so it can be retried.
      setMessages((prev) => prev.filter((m) => m.id !== optimisticUser.id));
      setInput(message);
      if (err instanceof ApiError && err.status === 401) {
        toast("Your session expired. Please sign in again.", "error");
        void signOut();
        return;
      }
      const text = errorMessage(err);
      setErrorBanner(text);
      toast(text, "error");
    } finally {
      sendingRef.current = false;
      setSending(false);
      abortRef.current = null;
    }
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    void handleSend(input);
  }

  function onKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      void handleSend(input);
    }
  }

  const lastMessage = messages.length ? messages[messages.length - 1] : null;
  const interactive = !!lastMessage && lastMessage.role === "assistant" && !sending && !streaming;
  const lastPending: Pending | null =
    interactive && lastMessage?.meta?.pending && typeof lastMessage.meta.pending === "object"
      ? lastMessage.meta.pending
      : null;
  const lastOptions: OptionItem[] =
    interactive && lastMessage?.meta?.options?.length
      ? lastMessage.meta.options
      : lastMessage?.meta?.pending?.options || [];

  const awaitingApproval = sending
    ? "thinking"
    : lastPending && isConfirmationPending(lastPending)
      ? "approval"
      : lastMessage?.meta?.order?.order_id && lastMessage?.meta?.stage === "placed"
        ? "placed"
        : "idle";

  const cartCount = cart?.item_count || 0;
  const firstName = (user?.name || "").trim().split(/\s+/)[0] || "friend";
  const activeSession = sessions.find((s) => s.id === sessionId);

  return (
    <div className="chat-page">
      <div className="chat-shell">
        {/* ------------------------------ Sidebar ------------------------------ */}
        <aside className={`chat-sidebar${sidebarOpen ? " open" : ""}`} aria-label="Chats and profile">
          <div className="sidebar-head">
            <button type="button" className="btn btn-primary btn-block" onClick={startNewChat} disabled={sending}>
              <IconPlus size={16} /> New chat
            </button>
            <button type="button" className="icon-button sidebar-close" onClick={() => setSidebarOpen(false)} aria-label="Close chats">
              <IconX size={18} />
            </button>
          </div>

          <div className="sidebar-scroll">
            <div className="sidebar-section">
              <span className="eyebrow">Recent chats</span>
              {sessions.length === 0 ? (
                <p className="sidebar-empty">No conversations yet. Your chats will be saved here.</p>
              ) : (
                <ul className="session-list">
                  {sessions.map((s) => {
                    const active = s.id === sessionId;
                    const deleting = confirmDeleteId === s.id;
                    return (
                      <li key={s.id} className={`session-item${active ? " active" : ""}`}>
                        {deleting ? (
                          <div className="session-confirm">
                            <span>Delete this chat?</span>
                            <div className="session-confirm-actions">
                              <button type="button" className="btn btn-danger-ghost btn-xs" onClick={() => void deleteSession(s.id)}>
                                Delete
                              </button>
                              <button type="button" className="btn btn-ghost btn-xs" onClick={() => setConfirmDeleteId(null)}>
                                Keep
                              </button>
                            </div>
                          </div>
                        ) : (
                          <>
                            <button
                              type="button"
                              className="session-main"
                              onClick={() => void loadSession(s.id)}
                              disabled={sending || loadingSession}
                              aria-current={active ? "true" : undefined}
                            >
                              <span className="session-title">{s.title || "Untitled chat"}</span>
                              <span className="session-meta">
                                {s.message_count} messages · {relativeTime(s.updated_at)}
                              </span>
                            </button>
                            <button
                              type="button"
                              className="session-delete"
                              aria-label={`Delete chat: ${s.title}`}
                              title="Delete chat"
                              onClick={() => setConfirmDeleteId(s.id)}
                              disabled={sending}
                            >
                              <IconTrash size={14} />
                            </button>
                          </>
                        )}
                      </li>
                    );
                  })}
                </ul>
              )}
            </div>
          </div>

          <div className="sidebar-profile">
            <span className="eyebrow">Ordering as</span>
            <div className="profile-mini-name">{user?.name || (user?.is_eval ? "Guest profile" : "Genie member")}</div>
            <div className="profile-mini-tags">
              <span className="pill pill-saffron">{dietLabel(user?.diet)}</span>
              <span className="pill pill-muted">
                <IconMapPin size={12} /> {user?.city}
              </span>
              {user?.budget ? <span className="pill pill-muted">Budget {rupees(user.budget)}</span> : null}
            </div>
            {(user?.allergens || []).length > 0 ? (
              <div className="profile-mini-allergens">
                <span className="muted tiny">Avoids</span>
                {(user?.allergens || []).map((a) => (
                  <span key={a} className="tag tag-allergen">
                    {allergenLabel(a)}
                  </span>
                ))}
              </div>
            ) : (
              <p className="muted tiny">No allergens listed on your profile.</p>
            )}
            <p className="profile-mini-address muted tiny">
              <IconMapPin size={12} /> {user?.address}
            </p>
            <Link href="/profile" className="btn btn-secondary btn-sm btn-block">
              Edit safety profile
            </Link>
          </div>
        </aside>
        {sidebarOpen ? <button type="button" className="sidebar-overlay" aria-label="Close chats" onClick={() => setSidebarOpen(false)} /> : null}

        {/* ------------------------------ Main chat ------------------------------ */}
        <section className="chat-main" aria-label="Conversation with Genie">
          <header className="chat-topbar">
            <div className="chat-topbar-left">
              <button type="button" className="icon-button sidebar-toggle" onClick={() => setSidebarOpen(true)} aria-label="Open chats">
                <IconMenu size={19} />
              </button>
              <div className="chat-title-wrap">
                <span className="eyebrow">
                  {activeSession ? "Conversation" : "New conversation"}
                </span>
                <h1>{activeSession?.title || "Chat with Genie"}</h1>
              </div>
            </div>
            <div className="chat-topbar-right">
              {awaitingApproval === "thinking" ? (
                <span className="stage-pill tone-info"><span className="stage-dot pulse" /> Genie is checking…</span>
              ) : awaitingApproval === "approval" ? (
                <span className="stage-pill tone-warn"><IconLock size={13} /> Awaiting your approval</span>
              ) : awaitingApproval === "placed" ? (
                <span className="stage-pill tone-good"><IconCheck size={13} /> Order placed</span>
              ) : (
                <span className="stage-pill tone-muted">Safe by design</span>
              )}
              <button type="button" className="btn btn-secondary btn-sm cart-top-button" onClick={openCart}>
                <IconCart size={15} /> Cart{cartCount > 0 ? ` · ${cartCount}` : ""}
              </button>
            </div>
          </header>

          <div className="chat-scroll" ref={scrollRef}>
            <div className="chat-thread">
              {loadingSession ? (
                <div className="page-loader page-loader-inline">
                  <span className="spinner" aria-hidden="true" />
                  <span>Opening conversation…</span>
                </div>
              ) : messages.length === 0 && !streaming ? (
                <div className="chat-empty">
                  <div className="chat-empty-mark">
                    <span className="empty-halo" aria-hidden="true" />
                    <LogoMark size={74} />
                  </div>
                  <span className="eyebrow">Twiggy Genie</span>
                  <h2>
                    What are you craving, <em>{firstName}</em>?
                  </h2>
                  <p className="chat-empty-lede">
                    I search real restaurants in <strong>{user?.city}</strong> and only suggest dishes that fit your{" "}
                    <strong>{dietLabel(user?.diet).toLowerCase()}</strong> profile
                    {(user?.allergens || []).length > 0
                      ? `, free of ${(user?.allergens || []).map(allergenLabel).join(", ").toLowerCase()}`
                      : ""}
                    . Nothing is ordered until you confirm a preview.
                  </p>
                  <div className="suggestion-grid">
                    {SUGGESTIONS.map((s) => {
                      const Icon = s.icon;
                      return (
                        <button
                          key={s.title}
                          type="button"
                          className="suggestion-card"
                          onClick={() => void handleSend(s.prompt)}
                          disabled={sending}
                        >
                          <span className="suggestion-icon">
                            <Icon size={18} />
                          </span>
                          <span className="suggestion-text">
                            <strong>{s.title}</strong>
                            <span>{s.sub}</span>
                          </span>
                          <IconArrowRight size={15} className="suggestion-arrow" />
                        </button>
                      );
                    })}
                  </div>
                  <div className="chat-empty-guards">
                    <span><IconShield size={14} /> Diet &amp; allergens enforced</span>
                    <span><IconLock size={14} /> Explicit confirmation</span>
                    <span><IconCheck size={14} /> Real catalog prices</span>
                  </div>
                </div>
              ) : (
                <>
                  {messages.map((m, idx) => {
                    const isLast = idx === messages.length - 1;
                    if (m.role === "user") {
                      return (
                        <div key={m.id} className="msg-row msg-user">
                          <div className="msg-user-bubble">
                            <p className="reply-text">{m.content}</p>
                            {m.created_at ? <span className="msg-time">{clockTime(m.created_at)}</span> : null}
                          </div>
                        </div>
                      );
                    }
                    return (
                      <div key={m.id} className="msg-row msg-assistant">
                        <div className="msg-avatar" aria-hidden="true">
                          <LogoMark size={30} />
                        </div>
                        <div className="msg-assistant-body">
                          <div className="msg-card">
                            <div className="reply-text">{m.content}</div>
                            {m.meta?.safety ? <SafetyNote safety={m.meta.safety} /> : null}
                            {m.meta?.order?.order_id ? (
                              <div className="msg-order-actions">
                                <Link href={`/orders?focus=${encodeURIComponent(m.meta.order.order_id)}`} className="btn btn-secondary btn-sm">
                                  <IconReceipt size={14} /> Track order {m.meta.order.order_id}
                                </Link>
                              </div>
                            ) : null}
                            <TraceChain traces={m.traces || []} />
                          </div>

                          {isLast && interactive && lastPending && isConfirmationPending(lastPending) ? (
                            <ConfirmationCard pending={lastPending} onSend={(t) => void handleSend(t)} disabled={sending} />
                          ) : null}

                          {isLast && interactive && lastPending?.type === "replace_cart_confirmation" ? (
                            <div className="pending-card">
                              <div className="pending-head">
                                <div>
                                  <span className="eyebrow">Cart change</span>
                                  <h3>Replace your current cart?</h3>
                                </div>
                              </div>
                              <p className="pending-sub">
                                Your cart already has dishes from another restaurant. Genie can start a fresh cart with this dish
                                if you confirm.
                              </p>
                              <div className="pending-actions">
                                <button type="button" className="btn btn-primary" onClick={() => void handleSend("yes")}>
                                  Yes, replace cart
                                </button>
                                <button type="button" className="btn btn-secondary" onClick={() => void handleSend("no")}>
                                  Keep current cart
                                </button>
                              </div>
                            </div>
                          ) : null}

                          {isLast &&
                          interactive &&
                          lastPending &&
                          (lastPending.type === "options" || lastPending.type === "clarify") &&
                          lastOptions.length > 0 ? (
                            <OptionButtons
                              options={lastOptions}
                              onPick={(text) => void handleSend(text)}
                              disabled={sending}
                              clarify={lastPending.type === "clarify"}
                            />
                          ) : null}

                          {m.created_at ? <span className="msg-time msg-time-left">{clockTime(m.created_at)}</span> : null}
                        </div>
                      </div>
                    );
                  })}

                  {streaming ? (
                    <div className="msg-row msg-assistant">
                      <div className="msg-avatar" aria-hidden="true">
                        <LogoMark size={30} />
                      </div>
                      <div className="msg-assistant-body">
                        <div className="msg-card msg-card-live">
                          {streaming.text ? (
                            <div className="reply-text">
                              {streaming.text}
                              <span className="stream-caret" aria-hidden="true" />
                            </div>
                          ) : (
                            <div className="typing-indicator" role="status" aria-label="Genie is thinking">
                              <span />
                              <span />
                              <span />
                              <em>
                                {streaming.traces.length
                                  ? `Running ${streaming.traces[streaming.traces.length - 1]?.tool}…`
                                  : "Genie is reading your request…"}
                              </em>
                            </div>
                          )}
                          <TraceChain traces={streaming.traces} live />
                        </div>
                      </div>
                    </div>
                  ) : null}
                </>
              )}
            </div>
          </div>

          {errorBanner ? (
            <div className="chat-error" role="alert">
              <IconAlert size={16} />
              <span>{errorBanner}</span>
              <button type="button" className="icon-button icon-button-sm" onClick={() => setErrorBanner(null)} aria-label="Dismiss error">
                <IconX size={15} />
              </button>
            </div>
          ) : null}

          <div className="chat-composer-wrap">
            {messages.length > 0 && !sending ? (
              <div className="quick-chips" aria-label="Quick prompts">
                <button type="button" className="quick-chip" onClick={() => void handleSend("Track my order")}>
                  <IconReceipt size={13} /> Track my order
                </button>
                <button type="button" className="quick-chip" onClick={() => void handleSend("What's in my cart?")}>
                  <IconCart size={13} /> What&apos;s in my cart?
                </button>
                <button type="button" className="quick-chip" onClick={() => void handleSend("preview my order")}>
                  <IconLock size={13} /> Preview my order
                </button>
                <button type="button" className="quick-chip" onClick={startNewChat}>
                  <IconPlus size={13} /> New chat
                </button>
              </div>
            ) : null}
            <form className="composer" onSubmit={onSubmit}>
              <textarea
                ref={textareaRef}
                className="composer-input"
                value={input}
                onChange={(e) => setInput(e.target.value)}
                onKeyDown={onKeyDown}
                placeholder={sending ? "Genie is working on your request…" : "Tell Genie what you'd like to eat…"}
                rows={1}
                maxLength={4000}
                disabled={sending}
                aria-label="Message Genie"
              />
              <button
                type="submit"
                className="composer-send"
                disabled={sending || !input.trim()}
                aria-label="Send message"
              >
                {sending ? <span className="spinner spinner-sm" aria-hidden="true" /> : <IconSend size={18} />}
              </button>
            </form>
            <p className="composer-hint">
              <IconShield size={13} /> Genie never places an order without your explicit confirmation. Enter to send · Shift + Enter for a new line.
            </p>
          </div>
        </section>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Assistant sub-components
// ---------------------------------------------------------------------------
function SafetyNote({ safety }: { safety: SafetyInfo }) {
  const allergens = safety.conflict_allergens || [];
  const diets = safety.conflict_diets || [];
  if (!safety.blocked && allergens.length === 0 && diets.length === 0) return null;
  return (
    <div className="safety-note">
      <IconShield size={15} />
      <span>
        <strong>Safety guardrail triggered.</strong>{" "}
        {allergens.length > 0 ? `Conflict with ${allergens.map(allergenLabel).join(", ")}. ` : ""}
        {diets.length > 0 ? `Diet conflict (${diets.join(", ")}). ` : ""}
        No unsafe dish was added.
      </span>
    </div>
  );
}

function OptionButtons({
  options,
  onPick,
  disabled,
  clarify,
}: {
  options: OptionItem[];
  onPick: (text: string) => void;
  disabled: boolean;
  clarify: boolean;
}) {
  return (
    <div className={`option-list${clarify ? " option-list-clarify" : ""}`}>
      {options.map((opt, idx) => {
        const index = opt.index ?? idx + 1;
        const label = opt.label || opt.name || opt.text || `Option ${index}`;
        const sendText = opt.text || (opt.dish_id ? `option ${index}` : opt.name ? `option ${index}` : String(label));
        return (
          <button
            key={`${index}-${label}`}
            type="button"
            className={`option-button${clarify ? " option-button-clarify" : ""}`}
            onClick={() => onPick(sendText)}
            disabled={disabled}
          >
            <span className="option-index">{index}</span>
            <span className="option-body">
              <span className="option-title">
                {opt.dish_id ? <span className={`veg-dot veg-${opt.veg_type || "veg"}`} title={vegLabel(opt.veg_type)} /> : null}
                <strong>{label}</strong>
              </span>
              {opt.dish_id ? (
                <span className="option-meta">
                  {typeof opt.price === "number" ? `${rupees(opt.price)}` : ""}
                  {opt.restaurant_name ? ` · ${opt.restaurant_name}` : ""}
                  {opt.restaurant_id ? ` (${opt.restaurant_id})` : ""}
                  {typeof opt.eta_minutes === "number" ? ` · ~${opt.eta_minutes} min` : ""}
                  {opt.rating ? ` · ★ ${opt.rating}` : ""}
                  {opt.jain_friendly ? " · Jain-friendly" : ""}
                  {typeof opt.quantity === "number" && opt.quantity > 1 ? ` · qty ${opt.quantity}` : ""}
                </span>
              ) : null}
            </span>
            <IconArrowRight size={15} className="option-arrow" />
          </button>
        );
      })}
    </div>
  );
}

function ConfirmationCard({
  pending,
  onSend,
  disabled,
}: {
  pending: Pending;
  onSend: (text: string) => void;
  disabled: boolean;
}) {
  const highValue = pending.type === "high_value_confirmation" || !!pending.requires_high_value_confirmation;
  const reasked = !!pending.reasked;
  const [remaining, setRemaining] = useState<number | null>(() => secondsUntil(pending.expires_at));

  useEffect(() => {
    setRemaining(secondsUntil(pending.expires_at));
    if (!pending.expires_at) return;
    const timer = window.setInterval(() => {
      setRemaining(secondsUntil(pending.expires_at));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [pending.expires_at, pending.confirmation_id]);

  const expired = remaining !== null && remaining <= 0;
  const threshold = pending.high_value_threshold ?? 2000;
  const items = pending.items || [];

  let primaryLabel = "Confirm & place order";
  let primarySend = "yes";
  if (expired) {
    primaryLabel = "Preview again";
    primarySend = "preview my order";
  } else if (highValue && reasked) {
    primaryLabel = "Yes, confirm this high-value order";
    primarySend = "yes, confirm this high-value order";
  } else if (highValue) {
    primaryLabel = "Yes, continue";
    primarySend = "yes";
  }

  return (
    <div className={`pending-card${highValue ? " pending-card-high" : ""}${expired ? " pending-card-expired" : ""}`}>
      <div className="pending-head">
        <div>
          <span className="eyebrow">{highValue ? "High-value order" : "Order preview"}</span>
          <h3>{highValue ? (reasked ? "One last explicit yes" : "This needs an extra confirmation step") : "Shall I place this order?"}</h3>
        </div>
        {remaining !== null && !expired ? (
          <span className="pending-timer" title="Confirmation expires soon">
            <IconClock size={14} /> {countdown(remaining)}
          </span>
        ) : null}
      </div>

      {pending.restaurant_name ? (
        <div className="pending-restaurant">
          <strong>{pending.restaurant_name}</strong>
          {pending.restaurant_id ? <span className="muted"> · {pending.restaurant_id}</span> : null}
          {pending.delivery_city ? <span className="muted"> · {pending.delivery_city}</span> : null}
        </div>
      ) : null}

      {items.length > 0 ? (
        <ul className="pending-items">
          {items.map((item) => (
            <li key={item.dish_id}>
              <span className="pending-qty">{item.quantity}×</span>
              <span className="pending-item-name">{item.name}</span>
              <span className="pending-item-total">{rupees(item.line_total)}</span>
            </li>
          ))}
        </ul>
      ) : null}

      <div className="pending-totals">
        {typeof pending.subtotal === "number" ? (
          <div className="summary-row muted">
            <span>Subtotal</span>
            <span>{rupees(pending.subtotal)}</span>
          </div>
        ) : null}
        <div className="summary-row total">
          <span>Total</span>
          <span>{rupees(pending.total)}</span>
        </div>
        <div className="summary-row muted tiny">
          <span>Delivery fee ₹0 · Tax ₹0</span>
          {typeof pending.eta_minutes === "number" ? <span>ETA ~{pending.eta_minutes} min</span> : null}
        </div>
      </div>

      {pending.delivery_address ? (
        <p className="pending-address muted small">
          <IconMapPin size={14} /> Deliver to {pending.delivery_address}
        </p>
      ) : null}

      {highValue ? (
        <div className="pending-high-note" role="note">
          <IconShield size={15} />
          <div>
            {pending.above_high_value_threshold ? <p>Total is above {rupees(threshold)}.</p> : null}
            {pending.above_budget && pending.budget ? <p>Total is above your profile budget of {rupees(pending.budget)}.</p> : null}
            {!reasked ? (
              <p>High-value orders always take one extra confirmation step. Genie will ask again before placing anything.</p>
            ) : (
              <p>
                <strong>Final confirmation:</strong> confirming now places the order immediately and uses the single-use
                confirmation.
              </p>
            )}
          </div>
        </div>
      ) : null}

      {expired ? (
        <div className="notice notice-warn">
          This preview has expired and can no longer be used. Ask Genie to preview your order again.
        </div>
      ) : null}

      <div className="pending-actions">
        <button
          type="button"
          className={`btn ${highValue && reasked ? "btn-gold" : "btn-primary"}`}
          onClick={() => onSend(primarySend)}
          disabled={disabled}
        >
          {expired ? <IconRefresh size={15} /> : highValue && reasked ? <IconLock size={15} /> : <IconCheck size={15} />}
          {primaryLabel}
        </button>
        {!expired ? (
          <button type="button" className="btn btn-secondary" onClick={() => onSend("no")} disabled={disabled}>
            {highValue ? "No, cancel" : "Not now"}
          </button>
        ) : null}
      </div>

      {pending.confirmation_id ? (
        <p className="pending-id muted tiny">
          <IconLock size={12} /> Single-use confirmation <code>{pending.confirmation_id}</code>
        </p>
      ) : null}
    </div>
  );
}
