"use client";

import { useState } from "react";

import { formatTraceSummary, traceErrorCode } from "@/lib/format";
import type { Trace } from "@/lib/types";
import { IconCheck, IconChevronDown, IconX } from "./Icons";

/** Compact, expandable record of every backend tool call the agent made. */
export function TraceChain({ traces, live = false }: { traces: Trace[]; live?: boolean }) {
  const [openStep, setOpenStep] = useState<number | null>(null);
  if (!traces || traces.length === 0) return null;

  const selected = traces.find((t, i) => (t.step ?? i + 1) === openStep) || null;

  return (
    <div className={`trace-chain${live ? " trace-live" : ""}`}>
      <div className="trace-chips" aria-label="Tool calls made by the agent">
        {traces.map((trace, i) => {
          const step = trace.step ?? i + 1;
          const active = openStep === step;
          return (
            <button
              key={`${step}-${trace.tool}`}
              type="button"
              className={`trace-chip ${trace.ok ? "ok" : "fail"}${active ? " active" : ""}`}
              onClick={() => setOpenStep(active ? null : step)}
              aria-expanded={active}
              title={`${trace.tool}: ${formatTraceSummary(trace)}`}
            >
              <span className="trace-dot">{trace.ok ? <IconCheck size={11} /> : <IconX size={11} />}</span>
              <span className="trace-step">{step}</span>
              <span className="trace-tool">{trace.tool}</span>
              {typeof trace.duration_ms === "number" ? <span className="trace-ms">{trace.duration_ms} ms</span> : null}
              <IconChevronDown size={12} className={`trace-chev${active ? " open" : ""}`} />
            </button>
          );
        })}
      </div>
      {selected ? (
        <div className="trace-panel">
          <div className="trace-panel-head">
            <span className={`pill ${selected.ok ? "pill-good" : "pill-bad"}`}>
              {selected.ok ? "Success" : traceErrorCode(selected) || "Failed"}
            </span>
            <strong>{selected.tool}</strong>
            <span className="muted mono small">
              {selected.channel ? `channel=${selected.channel}` : "agent"}
              {typeof selected.duration_ms === "number" ? ` · ${selected.duration_ms} ms` : ""}
            </span>
          </div>
          <p className="trace-summary">{formatTraceSummary(selected)}</p>
          {selected.arguments && Object.keys(selected.arguments).length > 0 ? (
            <div className="trace-kv">
              <span className="eyebrow">Arguments</span>
              <pre>{JSON.stringify(selected.arguments, null, 2)}</pre>
            </div>
          ) : null}
          {selected.error && typeof selected.error === "object" && selected.error.message ? (
            <p className="inline-error">
              {selected.error.code}: {selected.error.message}
            </p>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
