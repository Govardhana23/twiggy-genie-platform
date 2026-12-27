"use client";

import { useEffect } from "react";
import type { ReactNode } from "react";
import { useRouter } from "next/navigation";

import { useApp } from "./Providers";

/** Gate for authenticated pages: waits for session restore, then redirects guests to /login. */
export function RequireAuth({ children }: { children: ReactNode }) {
  const { user, authReady } = useApp();
  const router = useRouter();

  useEffect(() => {
    if (authReady && !user) {
      router.replace("/login");
    }
  }, [authReady, user, router]);

  if (!authReady || !user) {
    return (
      <div className="page-loader" role="status" aria-live="polite">
        <span className="spinner" aria-hidden="true" />
        <span>{authReady ? "Taking you to sign in…" : "Warming up the lamp…"}</span>
      </div>
    );
  }
  return <>{children}</>;
}
