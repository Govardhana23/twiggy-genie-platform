"use client";

import { clockTime, statusTone, titleCaseStatus } from "@/lib/format";
import type { TimelineEvent } from "@/lib/types";
import { IconCheck } from "./Icons";

export const ORDER_FLOW = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"] as const;

export const ORDER_FLOW_LABELS: Record<string, string> = {
  PLACED: "Order placed",
  ACCEPTED: "Restaurant accepted",
  PREPARING: "Being prepared",
  OUT_FOR_DELIVERY: "Out for delivery",
  DELIVERED: "Delivered",
  CANCELLED: "Cancelled",
};

export function StatusPill({ status }: { status: string }) {
  const tone = statusTone(status);
  return (
    <span className={`status-pill tone-${tone}`}>
      <span className="status-dot" />
      {titleCaseStatus(status)}
    </span>
  );
}

interface OrderTimelineProps {
  events: TimelineEvent[];
  status: string;
}

/**
 * Lifecycle timeline. Real OrderEvent rows are shown as completed steps; for
 * active orders the remaining simulated stages are previewed as upcoming.
 */
export function OrderTimeline({ events, status }: OrderTimelineProps) {
  const actual = events || [];
  const byStatus = new Map(actual.map((e) => [e.status, e]));
  const isCancelled = status === "CANCELLED";
  const currentFlowIndex = ORDER_FLOW.indexOf(status as (typeof ORDER_FLOW)[number]);

  const rows: {
    key: string;
    status: string;
    label: string;
    message?: string;
    at?: string | null;
    state: "done" | "current" | "upcoming";
  }[] = [];

  if (isCancelled) {
    for (const ev of actual) {
      rows.push({
        key: ev.status,
        status: ev.status,
        label: ev.label || ORDER_FLOW_LABELS[ev.status] || ev.status,
        message: ev.message,
        at: ev.at,
        state: "done",
      });
    }
  } else {
    for (const stage of ORDER_FLOW) {
      const ev = byStatus.get(stage);
      if (ev) {
        rows.push({
          key: stage,
          status: stage,
          label: ev.label || ORDER_FLOW_LABELS[stage] || stage,
          message: ev.message,
          at: ev.at,
          state: stage === status ? "current" : "done",
        });
      } else {
        const idx = ORDER_FLOW.indexOf(stage);
        rows.push({
          key: stage,
          status: stage,
          label: ORDER_FLOW_LABELS[stage] || stage,
          state: currentFlowIndex >= 0 && idx > currentFlowIndex ? "upcoming" : "upcoming",
        });
      }
    }
    // Any extra event statuses not part of the basic flow (defensive).
    for (const ev of actual) {
      if (!ORDER_FLOW.includes(ev.status as (typeof ORDER_FLOW)[number]) && ev.status !== "CANCELLED") {
        rows.push({
          key: ev.status,
          status: ev.status,
          label: ev.label || ev.status,
          message: ev.message,
          at: ev.at,
          state: "done",
        });
      }
    }
  }

  return (
    <ol className="timeline">
      {rows.map((row) => (
        <li key={row.key} className={`timeline-row state-${row.state}${row.status === "CANCELLED" ? " row-cancelled" : ""}`}>
          <span className="timeline-marker" aria-hidden="true">
            {row.state === "done" ? <IconCheck size={12} /> : row.state === "current" ? <span className="pulse-dot" /> : null}
          </span>
          <div className="timeline-body">
            <div className="timeline-head">
              <strong>{row.label}</strong>
              {row.at ? <span className="timeline-time">{clockTime(row.at)}</span> : null}
            </div>
            {row.message ? <p className="timeline-msg">{row.message}</p> : null}
            {row.state === "upcoming" ? <p className="timeline-msg muted">Upcoming</p> : null}
          </div>
        </li>
      ))}
    </ol>
  );
}
