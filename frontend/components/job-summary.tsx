import { GitCommitHorizontal, MessageSquare, Shield } from "lucide-react";

import { StatusChip } from "@/components/ui/status-chip";
import { JOB_OUTCOME_LABEL, JOB_OUTCOME_TONE } from "@/lib/jobs";
import type { JobDetail } from "@/lib/types";

function Collapsible({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <details className="group rounded-lg border">
      <summary className="cursor-pointer px-3 py-2 text-[13px] font-medium hover:bg-zinc-50">{title}</summary>
      <div className="border-t px-3 py-2.5">{children}</div>
    </details>
  );
}

const PRE = "max-h-60 overflow-auto whitespace-pre-wrap break-all rounded-lg bg-zinc-100 p-2.5 font-mono text-[11px] leading-snug";

/** What the agent did, in words, with the evidence one click away. */
export function JobSummary({ job }: { job: JobDetail }) {
  const drafts = job.threads.filter((thread) => thread.status === "draft").length;
  const commits = job.inspection?.commits ?? [];
  const tests = job.result?.tests ?? null;
  return (
    <div className="flex flex-col gap-4 rounded-xl border bg-card p-5">
      {job.outcome && (
        <div>
          <StatusChip tone={JOB_OUTCOME_TONE[job.outcome]}>Esito: {JOB_OUTCOME_LABEL[job.outcome]}</StatusChip>
        </div>
      )}
      {/* Written by the agent: plain text only. */}
      {job.summary ? (
        <p className="whitespace-pre-wrap text-[15px] leading-6">{job.summary}</p>
      ) : (
        <p className="text-muted-foreground">L'agente non ha ancora scritto un riepilogo.</p>
      )}
      {job.error && <p className="text-[13px] text-red-700">Errore: {job.error}</p>}

      {(commits.length > 0 || drafts > 0 || job.hook_blocks.length > 0) && (
        <ul className="space-y-2 text-[13px]">
          {commits.map((commit) => (
            <li key={commit.sha} className="flex gap-2.5">
              <GitCommitHorizontal className="mt-0.5 size-4 shrink-0 text-zinc-600" aria-hidden="true" />
              <span>
                <span className="font-mono text-xs">{commit.sha.slice(0, 8)}</span> {commit.subject}
                {!commit.co_author && <span className="text-amber-700"> · senza Co-Authored-By</span>}
              </span>
            </li>
          ))}
          {drafts > 0 && (
            <li className="flex gap-2.5">
              <MessageSquare className="mt-0.5 size-4 shrink-0 text-zinc-600" aria-hidden="true" />
              {drafts === 1 ? "1 risposta in bozza" : `${drafts} risposte in bozza`}: le pubblichi tu dalla scheda
              Risposte.
            </li>
          )}
          {job.hook_blocks.length > 0 && (
            <li className="flex gap-2.5">
              <Shield className="mt-0.5 size-4 shrink-0 text-amber-600" aria-hidden="true" />
              La policy ha bloccato {job.hook_blocks.length === 1 ? "1 azione" : `${job.hook_blocks.length} azioni`} su{" "}
              {job.hook_decisions} controllate.
            </li>
          )}
        </ul>
      )}

      <div className="space-y-2">
        {job.test_output !== null && (
          <Collapsible title="Test eseguiti dall'orchestratore">
            <pre className={PRE}>{job.test_output || "(nessun output)"}</pre>
          </Collapsible>
        )}
        {tests && (
          <Collapsible
            title={`Test dichiarati dall'agente: ${tests.passed === null ? "esito ignoto" : tests.passed ? "verdi" : "rossi"}`}
          >
            <p className="mb-2 font-mono text-xs">{tests.command ?? "–"}</p>
            {tests.output_tail && <pre className={PRE}>{tests.output_tail}</pre>}
          </Collapsible>
        )}
        {job.hook_blocks.length > 0 && (
          <Collapsible title={`Azioni bloccate dalla policy (${job.hook_blocks.length})`}>
            <ul className="space-y-2.5 text-xs">
              {job.hook_blocks.map((block, index) => (
                <li key={index} className="space-y-1">
                  <p>
                    <span className="font-mono font-medium">{block.tool_name}</span>{" "}
                    <span className="text-red-700">{block.reason}</span>
                  </p>
                  <pre className={PRE}>{block.tool_input}</pre>
                </li>
              ))}
            </ul>
          </Collapsible>
        )}
      </div>
    </div>
  );
}
