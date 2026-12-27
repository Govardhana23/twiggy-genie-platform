"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import type { FormEvent } from "react";

import { AuthAside } from "@/components/AuthAside";
import { IconArrowRight, IconSparkle } from "@/components/Icons";
import { useApp } from "@/components/Providers";
import { api, errorMessage } from "@/lib/api";

export default function LoginPage() {
  const router = useRouter();
  const { user, authReady, setSession, toast } = useApp();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [guestBusy, setGuestBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (authReady && user) router.replace("/chat");
  }, [authReady, user, router]);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    setError(null);
    setBusy(true);
    try {
      const res = await api.login(email.trim(), password);
      await setSession(res.token, res.user);
      toast("Welcome back!", "success");
      router.push("/chat");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function guest() {
    if (guestBusy) return;
    setGuestBusy(true);
    setError(null);
    try {
      const res = await api.evalToken({ city: "Bengaluru", diet: "nonveg", allergens: [] });
      await setSession(res.token, res.user);
      toast("Guest profile ready.", "success");
      router.push("/chat");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setGuestBusy(false);
    }
  }

  return (
    <div className="auth-page">
      <div className="auth-shell">
        <AuthAside
          title="Your cravings, remembered. Your guardrails, enforced."
          lede="Sign in to see your chats, carts, orders and MCP tokens. Every action is scoped to your profile."
        />
        <section className="auth-card">
          <div className="auth-card-head">
            <span className="eyebrow">Welcome back</span>
            <h1>Sign in to Genie</h1>
            <p>Pick up where you left off — your cart and order history are waiting.</p>
          </div>
          <form onSubmit={onSubmit} className="form" noValidate>
            <label className="field">
              <span className="field-label">Email</span>
              <input
                type="email"
                name="email"
                autoComplete="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="you@example.com"
                className="input"
              />
            </label>
            <label className="field">
              <span className="field-label">Password</span>
              <input
                type="password"
                name="password"
                autoComplete="current-password"
                required
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="Your password"
                className="input"
              />
            </label>
            {error ? <div className="notice notice-error" role="alert">{error}</div> : null}
            <button type="submit" className="btn btn-primary btn-block btn-lg" disabled={busy || !email || !password}>
              {busy ? "Signing in…" : "Sign in"} {!busy && <IconArrowRight size={17} />}
            </button>
          </form>
          <div className="auth-divider"><span>or</span></div>
          <button type="button" className="btn btn-secondary btn-block" onClick={() => void guest()} disabled={guestBusy}>
            <IconSparkle size={16} /> {guestBusy ? "Creating guest profile…" : "Continue with a guest profile"}
          </button>
          <p className="auth-hint">Guest mode creates an isolated throwaway account — no email or password needed.</p>
          <p className="auth-switch">
            New to Twiggy Genie? <Link href="/signup">Create your profile</Link>
          </p>
        </section>
      </div>
    </div>
  );
}
