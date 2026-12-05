"use client";

import { Copy } from "lucide-react";
import { useState } from "react";

import { duration, formatTokens } from "@/lib/format";
import type { JobDetail } from "@/lib/types";

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      aria-label={copied ? "Copiato" : "Copia il percorso"}
      title={copied ? "Copiato" : "Copia il percorso"}
      className="shrink-0 rounded p-1 text-zinc-600 hover:bg-muted hover:text-foreground"
      onClick={() => {
        void navigator.clipboard?.writeText(text).then(() => setCopied(true));
      }}
    >
      <Copy className="size-3.5" aria-hidden="true" />
    </button>
  );
}

/** Model, cost and where the work sits on disk. */
export function JobFacts({ job }: { job: JobDetail }) {
  const rows: [string, React.ReactNode][] = [
    ["Driver", <span key="d" className="font-mono text-xs">{job.driver}</span>],
    ["Modello", <span key="m" className="font-mono text-xs">{job.model ?? "–"}</span>],
    ["Durata", `${duration(job.started_at, job.ended_at)}${job.num_turns !== null ? ` · ${job.num_turns} turni` : ""}`],
    [
      "Token",
      `${formatTokens(job.tokens_in)} in · ${formatTokens(job.tokens_out)} out · ${formatTokens(job.tokens_cache)} cache`,
    ],
    ["Costo", job.cost_usd_estimate !== null ? `~$${job.cost_usd_estimate.toFixed(2)}` : "–"],
    ["Tentativo", String(job.attempt)],
  ];
  return (
    <section aria-labelledby="facts" className="rounded-xl border bg-card px-5 py-4">
      <h2 id="facts" className="mb-2.5 text-[13px] font-semibold">
        Dettagli
      </h2>
      <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-2 text-[13px]">
        {rows.map(([label, value]) => (
          <div key={label} className="contents">
            <dt className="text-muted-foreground">{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
        {job.worktree_path && (
          <div className="contents">
            <dt className="text-muted-foreground">Worktree</dt>
            <dd className="flex min-w-0 items-center gap-1.5">
              <span className="truncate font-mono text-xs" title={job.worktree_path}>
                {job.worktree_path}
              </span>
              <CopyButton text={job.worktree_path} />
            </dd>
          </div>
        )}
      </dl>
    </section>
  );
}
