// Small formatting helpers shared across the UI.

import type { Trace } from "./types";

export function rupees(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
  return `₹${Math.round(Number(value)).toLocaleString("en-IN")}`;
}

export function dietLabel(diet: string | null | undefined): string {
  switch ((diet || "").toLowerCase()) {
    case "veg":
      return "Vegetarian";
    case "nonveg":
      return "Non-vegetarian";
    case "jain":
      return "Jain";
    case "eggetarian":
      return "Eggetarian";
    default:
      return diet || "—";
  }
}

export function allergenLabel(token: string): string {
  return token
    .replace(/_/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

export function vegLabel(vegType: string | null | undefined): string {
  if (vegType === "veg") return "Veg";
  if (vegType === "egg") return "Egg";
  if (vegType === "nonveg") return "Non-veg";
  return "";
}

export function relativeTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return "—";
  const diffSec = Math.round((Date.now() - then) / 1000);
  if (diffSec < 45) return "just now";
  if (diffSec < 3600) return `${Math.round(diffSec / 60)}m ago`;
  if (diffSec < 86400) return `${Math.round(diffSec / 3600)}h ago`;
  if (diffSec < 86400 * 7) return `${Math.round(diffSec / 86400)}d ago`;
  return new Date(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
}

export function clockTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "—";
  return d.toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit" });
}

export function dateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "—";
  return d.toLocaleString("en-IN", { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
}

export function titleCaseStatus(status: string | null | undefined): string {
  if (!status) return "—";
  return status
    .toLowerCase()
    .split("_")
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ");
}

export function secondsUntil(iso: string | null | undefined): number | null {
  if (!iso) return null;
  const target = new Date(iso).getTime();
  if (Number.isNaN(target)) return null;
  return Math.max(0, Math.floor((target - Date.now()) / 1000));
}

export function countdown(seconds: number | null): string {
  if (seconds === null) return "";
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${m}:${s.toString().padStart(2, "0")}`;
}

export function traceErrorCode(trace: Trace): string | null {
  const err = trace.error;
  if (!err) return null;
  if (typeof err === "string") return err;
  return err.code || err.message || "ERROR";
}

export function formatTraceSummary(trace: Trace): string {
  if (trace.summary) return trace.summary;
  if (!trace.ok) {
    const code = traceErrorCode(trace);
    const message = typeof trace.error === "object" && trace.error ? trace.error.message : "";
    return [code, message].filter(Boolean).join(" — ") || "Tool call failed";
  }
  return trace.ok ? "Completed" : "Failed";
}

export function statusTone(status: string | null | undefined): "good" | "warn" | "bad" | "muted" | "info" {
  switch ((status || "").toUpperCase()) {
    case "PLACED":
    case "ACCEPTED":
      return "info";
    case "PREPARING":
    case "OUT_FOR_DELIVERY":
      return "warn";
    case "DELIVERED":
      return "good";
    case "CANCELLED":
      return "bad";
    default:
      return "muted";
  }
}
