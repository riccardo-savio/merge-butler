"use client";

import { ExternalLink, RotateCw } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import useSWR from "swr";

import { Button } from "@/components/ui/button";
import { StatusChip } from "@/components/ui/status-chip";
import { apiFetch, swrFetcher } from "@/lib/api";
import { DECISION_LABEL, guardReason, triageOutcome } from "@/lib/events";
import type { AppEvent, AppEventDetail, CiJobDecision, Job } from "@/lib/types";
import { useAction } from "@/lib/use-action";

const DECISION_TONE: Record<CiJobDecision, "red" | "amber" | "blue" | "gray"> = {
  agent: "blue",
  retried: "gray",
  retry_suggested: "amber",
  gate: "amber",
  needs_human: "red",
  ignored: "gray",
};

/** Whether the agent could start on this event now (the backend still has the last word). */
export function canStartJob(event: AppEvent): boolean {
  if (event.job_id !== null || event.status !== "new") return false;
  if (event.kind === "conflict") return true;
  if (event.kind === "review_threads") return Number(event.payload.trusted ?? 0) > 0;
  return triageOutcome(event) === "agent";
}

/** Manual start of a session for an event, then straight to its page. */
export function useStartJob() {
  const router = useRouter();
  const { busy, error, run } = useAction();
  const start = (eventId: number) =>
    void run(async () => {
      const job = await apiFetch<Job>("/api/jobs", {
        method: "POST",
        body: JSON.stringify({ event_id: eventId }),
      });
      router.push(`/jobs/${job.id}`);
    });
  return { start, busy, error };
}

/** "Rilancia job CI": the failed jobs run again on GitLab, the event becomes obsolete. */
function RetryCiAction({ event, onDone }: { event: AppEventDetail; onDone: () => void }) {
  const { busy, error, run } = useAction();
  if (!event.can_retry_ci) return null;
  const retry = () =>
    void run(async () => {
      await apiFetch<AppEventDetail>(`/api/events/${event.id}/retry-ci`, { method: "POST" });
      onDone();
    });
  return (
    <div className="space-y-1.5">
      <Button size="sm" variant="outline" onClick={retry} disabled={busy}>
        <RotateCw aria-hidden="true" />
        Rilancia job CI
      </Button>
      {error && <p className="text-red-700">{error}</p>}
    </div>
  );
}

/** Link to the event's job, or a manual start for an event ready for the agent. */
function JobAction({ event }: { event: AppEventDetail }) {
  const { start, busy, error } = useStartJob();
  if (event.job_id !== null) {
    return (
      <Link href={`/jobs/${event.job_id}`} className="font-medium text-indigo-700 hover:underline">
        Sessione agente #{event.job_id}
      </Link>
    );
  }
  if (!canStartJob(event)) return null;
  const guard = guardReason(event);
  return (
    <div className="space-y-1.5">
      {guard && <p className="text-red-700">{guard}</p>}
      <Button size="sm" onClick={() => start(event.id)} disabled={busy}>
        {guard ? "Sblocca e avvia" : "Avvia sessione ora"}
      </Button>
      {error && <p className="text-red-700">{error}</p>}
    </div>
  );
}

/** Failed jobs of a CI event with the triage decision and the log excerpt. */
export function EventDetail({ eventId, withAction = true }: { eventId: number; withAction?: boolean }) {
  // Refreshed while open: the planner may take the event meanwhile (no stale "Avvia").
  const { data, error, mutate } = useSWR<AppEventDetail>(`/api/events/${eventId}`, swrFetcher, {
    refreshInterval: 5_000,
  });
  if (error) return <p className="text-xs text-red-700">{(error as Error).message}</p>;
  if (!data) return <p className="text-xs text-muted-foreground">Caricamento…</p>;
  return (
    <div className="space-y-3 text-xs">
      {withAction && <JobAction event={data} />}
      {withAction && <RetryCiAction event={data} onDone={() => void mutate()} />}
      {data.ci_failures.length === 0 ? (
        <pre className="whitespace-pre-wrap break-all font-mono text-[11px] text-muted-foreground">
          {JSON.stringify(data.payload, null, 2)}
        </pre>
      ) : (
        <ul className="space-y-3">
          {data.ci_failures.map((failure) => (
            <li key={failure.id} className="space-y-1">
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="font-mono font-medium">{failure.name}</span>
                {failure.stage && <span className="text-muted-foreground">{failure.stage}</span>}
                <StatusChip tone={DECISION_TONE[failure.decision]}>{DECISION_LABEL[failure.decision]}</StatusChip>
                {failure.web_url && (
                  <a
                    href={failure.web_url}
                    target="_blank"
                    rel="noreferrer"
                    aria-label={`Apri il job ${failure.name} su GitLab`}
                    className="text-zinc-600 hover:text-foreground"
                  >
                    <ExternalLink className="size-3.5" />
                  </a>
                )}
              </div>
              {failure.reason && <p className="text-zinc-600">{failure.reason}</p>}
              {failure.log_excerpt && (
                <details>
                  <summary className="cursor-pointer text-zinc-600 hover:text-foreground">Estratto del log</summary>
                  {/* Untrusted CI output: rendered as text, never as HTML. */}
                  <pre className="mt-1.5 max-h-72 overflow-auto rounded-lg bg-zinc-100 p-2.5 font-mono text-[11px] leading-snug">
                    {failure.log_excerpt}
                  </pre>
                </details>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
