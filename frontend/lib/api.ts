// Fetch wrapper for the Twiggy Genie REST API.
// In production the frontend is served by FastAPI on the same origin, so the
// base URL is empty. In `next dev` set NEXT_PUBLIC_API_BASE to the backend URL.

import type {
  ApiTokenRecord,
  AuthResponse,
  CartSnapshot,
  ChatResponse,
  ChatSessionDetail,
  ChatSessionSummary,
  CreatedToken,
  EvalTokenResponse,
  Meta,
  MeResponse,
  OrdersResponse,
  Order,
  Trace,
  User,
} from "./types";

export const API_BASE = (process.env.NEXT_PUBLIC_API_BASE || "").replace(/\/+$/, "");
export const TOKEN_KEY = "twiggy_genie_token";

export class ApiError extends Error {
  status: number;
  code: string;
  details?: Record<string, unknown> | unknown;

  constructor(status: number, code: string, message: string, details?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

export function getStoredToken(): string | null {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function storeToken(token: string | null): void {
  if (typeof window === "undefined") return;
  try {
    if (token) window.localStorage.setItem(TOKEN_KEY, token);
    else window.localStorage.removeItem(TOKEN_KEY);
  } catch {
    /* storage unavailable (private mode) — session still works in memory */
  }
}

interface RequestOptions {
  method?: string;
  body?: unknown;
  token?: string | null;
  signal?: AbortSignal;
}

async function parseError(response: Response): Promise<ApiError> {
  try {
    const data = await response.json();
    const err = data?.error;
    if (err && typeof err === "object") {
      return new ApiError(
        response.status,
        String(err.code || "ERROR"),
        String(err.message || "Request failed"),
        err.details,
      );
    }
  } catch {
    /* not JSON */
  }
  return new ApiError(response.status, "HTTP_ERROR", `Request failed (${response.status})`);
}

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method = "GET", body, token, signal } = options;
  const headers: Record<string, string> = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const authToken = token === undefined ? getStoredToken() : token;
  if (authToken) headers.Authorization = `Bearer ${authToken}`;

  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal,
      cache: "no-store",
    });
  } catch (err) {
    if ((err as Error)?.name === "AbortError") throw err;
    throw new ApiError(0, "NETWORK_ERROR", "Could not reach the Twiggy Genie server. Is it running?");
  }
  if (!response.ok) throw await parseError(response);
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export const api = {
  meta: () => request<Meta>("/api/meta", { token: null }),

  signup: (payload: Record<string, unknown>) =>
    request<AuthResponse>("/api/auth/signup", { method: "POST", body: payload, token: null }),

  login: (email: string, password: string) =>
    request<AuthResponse>("/api/auth/login", { method: "POST", body: { email, password }, token: null }),

  logout: () => request<{ status: string }>("/api/auth/logout", { method: "POST", body: {} }),

  me: (token?: string | null) => request<MeResponse>("/api/auth/me", { token }),

  updateProfile: (fields: Record<string, unknown>) =>
    request<MeResponse>("/api/profile", { method: "PATCH", body: fields }),

  evalToken: (profile: Record<string, unknown>) =>
    request<EvalTokenResponse>("/api/eval/token", { method: "POST", body: profile, token: null }),

  viewCart: () => request<CartSnapshot>("/api/view_cart", { method: "POST", body: {} }),

  addToCart: (payload: Record<string, unknown>) =>
    request<CartSnapshot>("/api/add_to_cart", { method: "POST", body: payload }),

  listOrders: () => request<OrdersResponse>("/api/orders"),

  trackOrder: (orderId: string) =>
    request<Order>("/api/track_order", { method: "POST", body: { order_id: orderId } }),

  cancelOrder: (orderId: string, reason?: string) =>
    request<Order>("/api/cancel_order", { method: "POST", body: { order_id: orderId, reason: reason || undefined } }),

  listSessions: () => request<{ sessions: ChatSessionSummary[]; count: number }>("/api/chat/sessions"),

  getSession: (sessionId: string) =>
    request<{ session: ChatSessionDetail }>(`/api/chat/sessions/${encodeURIComponent(sessionId)}`),

  deleteSession: (sessionId: string) =>
    request<{ deleted: boolean; id: string }>(`/api/chat/sessions/${encodeURIComponent(sessionId)}`, {
      method: "DELETE",
    }),

  listTokens: () => request<{ tokens: ApiTokenRecord[]; count: number }>("/api/tokens"),

  createToken: (name: string) =>
    request<CreatedToken>("/api/tokens", { method: "POST", body: { name } }),

  revokeToken: (tokenId: string) =>
    request<{ revoked: boolean; id: string }>(`/api/tokens/${encodeURIComponent(tokenId)}`, { method: "DELETE" }),
};

// ---------------------------------------------------------------------------
// Chat (supports non-streaming JSON and SSE streaming via POST)
// ---------------------------------------------------------------------------
export interface ChatStreamHandlers {
  onTrace?: (trace: Trace) => void;
  onToken?: (delta: string) => void;
  onDone?: (response: ChatResponse) => void;
}

export async function streamChat(
  payload: { message: string; session_id?: string | null; stream?: boolean },
  handlers: ChatStreamHandlers = {},
  signal?: AbortSignal,
): Promise<ChatResponse> {
  const token = getStoredToken();
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    Accept: "text/event-stream, application/json",
  };
  if (token) headers.Authorization = `Bearer ${token}`;

  let response: Response;
  try {
    response = await fetch(`${API_BASE}/api/chat`, {
      method: "POST",
      headers,
      body: JSON.stringify({ message: payload.message, session_id: payload.session_id || undefined, stream: true }),
      signal,
      cache: "no-store",
    });
  } catch (err) {
    if ((err as Error)?.name === "AbortError") throw err;
    throw new ApiError(0, "NETWORK_ERROR", "Could not reach the Twiggy Genie server. Is it running?");
  }
  if (!response.ok) throw await parseError(response);
  if (!response.body) {
    const data = (await response.json()) as ChatResponse;
    for (const trace of data.traces || []) handlers.onTrace?.(trace);
    handlers.onToken?.(data.reply || "");
    handlers.onDone?.(data);
    return data;
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let finalResponse: ChatResponse | null = null;

  const handleFrame = (frame: string) => {
    let event = "message";
    const dataLines: string[] = [];
    for (const rawLine of frame.split(/\r?\n/)) {
      if (!rawLine || rawLine.startsWith(":")) continue;
      if (rawLine.startsWith("event:")) event = rawLine.slice(6).trim();
      else if (rawLine.startsWith("data:")) dataLines.push(rawLine.slice(5).trimStart());
    }
    if (!dataLines.length) return;
    let data: unknown;
    try {
      data = JSON.parse(dataLines.join("\n"));
    } catch {
      return;
    }
    if (event === "trace") handlers.onTrace?.(data as Trace);
    else if (event === "token") {
      const delta = (data as { delta?: string })?.delta ?? "";
      handlers.onToken?.(delta);
    } else if (event === "done") {
      finalResponse = data as ChatResponse;
      handlers.onDone?.(finalResponse);
    }
  };

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let sepIndex = buffer.indexOf("\n\n");
    while (sepIndex !== -1) {
      const frame = buffer.slice(0, sepIndex);
      buffer = buffer.slice(sepIndex + 2);
      handleFrame(frame);
      sepIndex = buffer.indexOf("\n\n");
    }
  }
  if (buffer.trim()) handleFrame(buffer);
  if (!finalResponse) {
    throw new ApiError(0, "STREAM_INCOMPLETE", "The response stream ended unexpectedly. Please try again.");
  }
  return finalResponse;
}

export function errorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.code === "NETWORK_ERROR") return err.message;
    return err.message || err.code;
  }
  if (err instanceof Error) return err.message;
  return "Something went wrong.";
}

export function errorCode(err: unknown): string | null {
  return err instanceof ApiError ? err.code : null;
}

// Re-exported for convenience.
export type { User };
