"use client";

import { useEffect, useRef, useState } from "react";

import { StatusChip } from "@/components/ui/status-chip";
import { apiFetch } from "@/lib/api";
import { streamItems, type StreamItem } from "@/lib/jobs";
import type { JobStatus, JobStreamEvent } from "@/lib/types";
import { cn } from "@/lib/utils";

const POLL_MS = 2_000;

/** "mm:ss" since the first event of the session. */
function offset(ts: string, start: string): string {
  const seconds = Math.max(0, Math.round((new Date(ts).getTime() - new Date(start).getTime()) / 1000));
  return `${String(Math.floor(seconds / 60)).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;
}

function ItemLine({ item }: { item: StreamItem }) {
  return (
    <span className="flex min-w-0 flex-1 items-start gap-2.5">
      {item.chip && (
        <StatusChip tone={item.error ? "red" : "blue"} className="mt-px">
          {item.chip}
        </StatusChip>
      )}
      <span
        className={cn(
          "min-w-0 whitespace-pre-wrap break-words",
          (item.kind === "tool" || item.kind === "raw") && "font-mono text-xs leading-5",
          (item.kind === "note" || item.kind === "tool_result") && !item.error && "text-muted-foreground",
          item.kind === "result" && "font-medium",
          item.error && "text-red-800",
        )}
      >
        {item.title}
      </span>
    </span>
  );
}

/** Live session stream: polls new events (`after=<last id>`) while the job is active, and
 * fetches once more on every status change (approve, allow-approval write notes too). */
export function JobStream({ jobId, live, status }: { jobId: number; live: boolean; status: JobStatus }) {
  const [events, setEvents] = useState<JobStreamEvent[]>([]);
  const [error, setError] = useState<string | null>(null);
  const lastId = useRef(0);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const load = async () => {
      try {
        const batch = await apiFetch<JobStreamEvent[]>(
          `/api/jobs/${jobId}/events?after=${lastId.current}`,
        );
        if (cancelled) return;
        const last = batch[batch.length - 1];
        if (last) {
          lastId.current = last.id;
          setEvents((prev) => [...prev, ...batch]);
        }
        setError(null);
      } catch (err) {
        if (!cancelled) setError((err as Error).message);
      }
      if (!cancelled && live) timer = setTimeout(load, POLL_MS);
    };
    void load();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [jobId, live, status]);

  const items = events.flatMap(streamItems);
  const start = events[0]?.ts;
  if (items.length === 0 || !start) {
    return (
      <p className="rounded-xl border bg-card p-5 text-[13px] text-muted-foreground">
        {error ?? "Nessun evento ancora."}
      </p>
    );
  }
  return (
    <ol className="rounded-xl border bg-card py-2 text-[13px]">
      {items.map((item, index) => {
        const row = cn(
          "flex gap-3 px-5 py-2.5",
          index > 0 && "border-t border-zinc-100",
          item.error && "bg-red-50",
        );
        const time = (
          <span className="w-11 shrink-0 pt-px font-mono text-xs text-muted-foreground">{offset(item.ts, start)}</span>
        );
        return (
          <li key={item.id}>
            {item.body ? (
              <details className="group">
                {/* Agent output and tool results are untrusted: plain text only. */}
                <summary className={cn(row, "cursor-pointer list-none hover:bg-zinc-50")}>
                  {time}
                  <ItemLine item={item} />
                </summary>
                <pre className="mx-5 mb-3 ml-[4.75rem] max-h-80 overflow-auto whitespace-pre-wrap break-all rounded-lg bg-zinc-100 p-2.5 font-mono text-[11px] leading-snug text-foreground">
                  {item.body}
                </pre>
              </details>
            ) : (
              <div className={row}>
                {time}
                <ItemLine item={item} />
              </div>
            )}
          </li>
        );
      })}
      {error && <li className="px-5 py-2.5 text-red-700">{error}</li>}
    </ol>
  );
}
