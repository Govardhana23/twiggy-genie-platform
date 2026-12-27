"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";
import { useRouter } from "next/navigation";

import { ApiError, api, getStoredToken, storeToken } from "@/lib/api";
import type { CartSnapshot, Meta, User } from "@/lib/types";

type ToastTone = "info" | "success" | "error";

interface ToastItem {
  id: number;
  message: string;
  tone: ToastTone;
}

interface AppContextValue {
  token: string | null;
  user: User | null;
  meta: Meta | null;
  authReady: boolean;
  cart: CartSnapshot | null;
  cartLoading: boolean;
  cartOpen: boolean;
  setSession: (token: string, user?: User | null) => Promise<void>;
  signOut: () => Promise<void>;
  refreshUser: () => Promise<User | null>;
  refreshMeta: () => Promise<Meta | null>;
  refreshCart: () => Promise<CartSnapshot | null>;
  updateUserLocal: (user: User) => void;
  openCart: () => void;
  closeCart: () => void;
  toast: (message: string, tone?: ToastTone) => void;
}

const AppContext = createContext<AppContextValue | null>(null);

export function useApp(): AppContextValue {
  const ctx = useContext(AppContext);
  if (!ctx) throw new Error("useApp must be used inside <Providers>");
  return ctx;
}

export function Providers({ children }: { children: ReactNode }) {
  const router = useRouter();
  const [token, setToken] = useState<string | null>(null);
  const [user, setUser] = useState<User | null>(null);
  const [meta, setMeta] = useState<Meta | null>(null);
  const [authReady, setAuthReady] = useState(false);
  const [cart, setCart] = useState<CartSnapshot | null>(null);
  const [cartLoading, setCartLoading] = useState(false);
  const [cartOpen, setCartOpen] = useState(false);
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const toastId = useRef(0);

  const toast = useCallback((message: string, tone: ToastTone = "info") => {
    toastId.current += 1;
    const id = toastId.current;
    setToasts((prev) => [...prev.slice(-3), { id, message, tone }]);
    window.setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, 3600);
  }, []);

  const refreshMeta = useCallback(async (): Promise<Meta | null> => {
    try {
      const data = await api.meta();
      setMeta(data);
      return data;
    } catch {
      return null;
    }
  }, []);

  const refreshCart = useCallback(async (): Promise<CartSnapshot | null> => {
    if (!getStoredToken()) {
      setCart(null);
      return null;
    }
    setCartLoading(true);
    try {
      const result = await api.viewCart();
      const snapshot = (result.cart || result) as CartSnapshot;
      setCart(snapshot);
      return snapshot;
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        // Session expired: leave clearing to signOut/me handling.
      }
      return null;
    } finally {
      setCartLoading(false);
    }
  }, []);

  const refreshUser = useCallback(async (): Promise<User | null> => {
    try {
      const me = await api.me();
      const nextUser = me.user || me;
      setUser(nextUser);
      return nextUser;
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        storeToken(null);
        setToken(null);
        setUser(null);
        setCart(null);
      }
      return null;
    }
  }, []);

  // Initial restore: public metadata, then the stored session if present.
  useEffect(() => {
    let cancelled = false;
    (async () => {
      const stored = getStoredToken();
      const [metaResult] = await Promise.all([
        refreshMeta(),
        (async () => {
          if (!stored) return;
          try {
            const me = await api.me(stored);
            if (cancelled) return;
            setToken(stored);
            setUser(me.user || me);
          } catch {
            storeToken(null);
            if (!cancelled) {
              setToken(null);
              setUser(null);
            }
          }
        })(),
      ]);
      if (cancelled) return;
      void metaResult;
      if (getStoredToken()) {
        await refreshCart();
      }
      if (!cancelled) setAuthReady(true);
    })();
    return () => {
      cancelled = true;
    };
  }, [refreshCart, refreshMeta]);

  const setSession = useCallback(
    async (newToken: string, nextUser?: User | null) => {
      storeToken(newToken);
      setToken(newToken);
      if (nextUser) setUser(nextUser);
      if (!nextUser) {
        try {
          const me = await api.me(newToken);
          setUser(me.user || me);
        } catch {
          /* cart/me will retry */
        }
      }
      if (!meta) void refreshMeta();
      await refreshCart();
      setAuthReady(true);
    },
    [meta, refreshCart, refreshMeta],
  );

  const signOut = useCallback(async () => {
    try {
      await api.logout();
    } catch {
      /* token may already be expired */
    }
    storeToken(null);
    setToken(null);
    setUser(null);
    setCart(null);
    setCartOpen(false);
    router.replace("/login");
  }, [router]);

  const updateUserLocal = useCallback((nextUser: User) => {
    setUser(nextUser);
  }, []);

  const openCart = useCallback(() => setCartOpen(true), []);
  const closeCart = useCallback(() => setCartOpen(false), []);

  const value = useMemo<AppContextValue>(
    () => ({
      token,
      user,
      meta,
      authReady,
      cart,
      cartLoading,
      cartOpen,
      setSession,
      signOut,
      refreshUser,
      refreshMeta,
      refreshCart,
      updateUserLocal,
      openCart,
      closeCart,
      toast,
    }),
    [
      token,
      user,
      meta,
      authReady,
      cart,
      cartLoading,
      cartOpen,
      setSession,
      signOut,
      refreshUser,
      refreshMeta,
      refreshCart,
      updateUserLocal,
      openCart,
      closeCart,
      toast,
    ],
  );

  return (
    <AppContext.Provider value={value}>
      {children}
      <div className="toast-viewport" role="status" aria-live="polite">
        {toasts.map((t) => (
          <div key={t.id} className={`toast toast-${t.tone}`}>
            {t.message}
          </div>
        ))}
      </div>
    </AppContext.Provider>
  );
}
