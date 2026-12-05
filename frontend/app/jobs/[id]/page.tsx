"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";
import useSWR from "swr";

import { DecisionPanel, type JobAction } from "@/components/decision-panel";
import { DiffView } from "@/components/diff-view";
import { JobFacts } from "@/components/job-facts";
import { JobSteps } from "@/components/job-steps";
import { JobStream } from "@/components/job-stream";
import { JobSummary } from "@/components/job-summary";
import { ThreadReplies } from "@/components/thread-replies";
import { StatusChip } from "@/components/ui/status-chip";
import { apiFetch, swrFetcher } from "@/lib/api";
import { EVENT_KIND_LABEL, shortTarget } from "@/lib/events";
import { capitalize } from "@/lib/format";
import { isActiveJob, JOB_STATUS_LABEL, JOB_STATUS_TONE, jobRefreshMs, jobSteps } from "@/lib/jobs";
import type { Job, JobDetail, JobDiff } from "@/lib/types";
import { useAction } from "@/lib/use-action";
import { cn } from "@/lib/utils";

type Tab = "summary" | "session" | "changes" | "replies";

function TabButton({
  id,
  current,
  label,
  count,
  onSelect,
}: {
  id: Tab;
  current: Tab;
  label: string;
  count?: number;
  onSelect: (tab: Tab) => void;
}) {
  const selected = id === current;
  return (
    <button
      type="button"
      role="tab"
      id={`tab-${id}`}
      aria-selected={selected}
      aria-controls={`panel-${id}`}
      onClick={() => onSelect(id)}
      className={cn(
        "-mb-px inline-flex h-11 items-center gap-1.5 border-b-2 px-1 text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
        selected ? "border-foreground text-foreground" : "border-transparent text-muted-foreground hover:text-foreground",
      )}
    >
      {label}
      {count !== undefined && (
        <span
          className={cn(
            "rounded-full px-1.5 text-xs",
            selected ? "bg-primary text-primary-foreground" : "bg-zinc-100 text-zinc-600",
          )}
        >
          {count}
        </span>
      )}
    </button>
  );
}

function TabPanel({ id, current, children }: { id: Tab; current: Tab; children: React.ReactNode }) {
  // Kept mounted when hidden: the session stream keeps polling in the background.
  return (
    <div role="tabpanel" id={`panel-${id}`} aria-labelledby={`tab-${id}`} hidden={id !== current}>
      {children}
    </div>
  );
}

export default function JobPage() {
  const params = useParams<{ id: string }>();
  const jobId = Number(params.id);
  const job = useSWR<JobDetail>(`/api/jobs/${jobId}`, swrFetcher, {
    refreshInterval: (data) => (data ? jobRefreshMs(data.status) : 2_000),
  });
  // The sha (ignored by the backend) keys the cache: a rerun with new commits refetches.
  const diff = useSWR<JobDiff>(
    job.data?.result_sha ? `/api/jobs/${jobId}/diff?sha=${job.data.result_sha}` : null,
    swrFetcher,
  );
  const [tab, setTab] = useState<Tab>("summary");
  const { busy, error: actionError, run } = useAction();

  if (job.error) return <p className="text-[13px] text-red-700">{(job.error as Error).message}</p>;
  if (!job.data) return <p className="text-[13px] text-muted-foreground">Caricamento…</p>;
  const data = job.data;

  const act = (action: JobAction) => {
    if (action === "discard" && !window.confirm("Scartare i commit proposti?")) return;
    void run(async () => {
      await apiFetch<Job>(`/api/jobs/${jobId}/${action}`, { method: "POST" });
      await job.mutate();
    });
  };

  return (
    <div className="flex flex-col gap-5">
      <nav aria-label="Percorso" className="flex flex-wrap items-center gap-1.5 text-[13px] text-muted-foreground">
        <Link href="/" className="text-indigo-700 hover:underline">
          Panoramica
        </Link>
        <span aria-hidden="true">/</span>
        <span className="font-mono text-xs">{shortTarget(data.project_path, data.mr_iid, data.ref)}</span>
        <span aria-hidden="true">/</span>
        <span className="text-foreground">Sessione #{data.id}</span>
      </nav>

      <div className="space-y-1.5">
        <div className="flex flex-wrap items-center gap-2.5">
          <h1 className="text-2xl font-semibold tracking-tight">{data.mr_title ?? `Sessione #${data.id}`}</h1>
          <StatusChip tone={JOB_STATUS_TONE[data.status]} live={isActiveJob(data.status)}>
            {capitalize(JOB_STATUS_LABEL[data.status])}
          </StatusChip>
        </div>
        <p className="text-zinc-600">
          <span className="font-mono text-xs">{data.project_path}</span>
          {data.ref && (
            <>
              {" · "}
              <span className="font-mono text-xs">{data.ref}</span>
            </>
          )}
          {" · avviata per: "}
          {data.kinds.map((kind) => EVENT_KIND_LABEL[kind]).join(", ")}
          {data.mr_web_url && (
            <>
              {" · "}
              <a href={data.mr_web_url} target="_blank" rel="noreferrer" className="text-indigo-700 hover:underline">
                Apri la MR su GitLab
              </a>
            </>
          )}
        </p>
      </div>

      <JobSteps steps={jobSteps(data)} />

      <div className="flex flex-wrap items-start gap-5">
        <div className="flex min-w-0 flex-[999_1_520px] flex-col gap-4">
          <div role="tablist" aria-label="Dettagli della sessione" className="flex flex-wrap gap-5 border-b">
            <TabButton id="summary" current={tab} label="Riepilogo" onSelect={setTab} />
            <TabButton id="session" current={tab} label="Sessione" onSelect={setTab} />
            {data.result_sha && (
              <TabButton
                id="changes"
                current={tab}
                label="Modifiche"
                count={data.files_changed ?? undefined}
                onSelect={setTab}
              />
            )}
            {data.threads.length > 0 && (
              <TabButton id="replies" current={tab} label="Risposte" count={data.threads.length} onSelect={setTab} />
            )}
          </div>
          <TabPanel id="summary" current={tab}>
            <JobSummary job={data} />
          </TabPanel>
          <TabPanel id="session" current={tab}>
            <JobStream jobId={jobId} live={isActiveJob(data.status)} status={data.status} />
          </TabPanel>
          {data.result_sha && (
            <TabPanel id="changes" current={tab}>
              {!diff.data ? (
                <p className="text-[13px] text-muted-foreground">Caricamento…</p>
              ) : diff.data.available ? (
                <DiffView diff={diff.data.diff} truncated={diff.data.truncated} />
              ) : (
                <p className="rounded-xl border bg-card p-5 text-[13px] text-muted-foreground">{diff.data.reason}</p>
              )}
            </TabPanel>
          )}
          {data.threads.length > 0 && (
            <TabPanel id="replies" current={tab}>
              <ThreadReplies
                jobId={jobId}
                threads={data.threads}
                pushed={data.pushed_at !== null}
                onChange={() => job.mutate()}
              />
            </TabPanel>
          )}
        </div>

        <aside aria-label="Decisione e dettagli" className="flex min-w-0 flex-[1_1_300px] flex-col gap-4">
          <DecisionPanel job={data} busy={busy} error={actionError} onAction={act} />
          <JobFacts job={data} />
        </aside>
      </div>
    </div>
  );
}
