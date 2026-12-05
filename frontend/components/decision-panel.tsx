import { ArrowUp, Check, ExternalLink, RotateCw, TriangleAlert } from "lucide-react";

import { Button } from "@/components/ui/button";
import type { JobDetail, JobStatus } from "@/lib/types";
import { cn } from "@/lib/utils";

const CLOSED_TITLE: Partial<Record<JobStatus, string>> = {
  done: "Sessione conclusa",
  failed: "Sessione fallita",
  superseded: "Sessione superata",
  cancelled: "Sessione annullata",
  interrupted: "Sessione interrotta",
};

export type JobAction = "cancel" | "approve" | "discard" | "allow-approval" | "retry-ci" | "resolve";

interface Check {
  ok: boolean;
  text: string;
}

/** What the orchestrator already verified on a proposal. */
export function proposalChecks(job: JobDetail): Check[] {
  const checks: Check[] = [];
  if (job.test_output !== null) checks.push({ ok: true, text: "Test dell'orchestratore verdi" });
  const inspection = job.inspection;
  if (inspection) {
    const n = inspection.commits.length;
    const signed = inspection.commits.every((commit) => commit.co_author);
    checks.push({
      ok: signed,
      text: signed ? `${n} commit con Co-Authored-By` : "Commit senza trailer Co-Authored-By",
    });
    checks.push({ ok: true, text: `${inspection.diff_lines} righe in ${inspection.files_changed} file` });
    for (const warning of inspection.warnings) checks.push({ ok: false, text: warning });
  }
  return checks;
}

function Panel({ title, tone, children }: { title: string; tone: "amber" | "red" | "plain"; children: React.ReactNode }) {
  return (
    <section
      aria-label={title}
      className={cn(
        "flex flex-col gap-3.5 rounded-xl border bg-card p-5",
        tone === "amber" && "border-amber-300",
        tone === "red" && "border-red-200",
      )}
    >
      <h2 className="text-base font-semibold">{title}</h2>
      {children}
    </section>
  );
}

/** The one decision the job is waiting for, with what it is based on. */
export function DecisionPanel({
  job,
  busy,
  error,
  onAction,
}: {
  job: JobDetail;
  busy: boolean;
  error: string | null;
  onAction: (action: JobAction) => void;
}) {
  const errorLine = error && <p className="text-[13px] text-red-700">{error}</p>;
  // A transient CI failure (e.g. a race on an external repo): running the jobs again may be enough.
  const retryCi = job.can_retry_ci && (
    <>
      <p className="text-[13px] text-zinc-600">
        Se il fallimento è transitorio (rete, servizio esterno, push concorrente) basta rilanciare i job CI falliti su
        GitLab.
      </p>
      <Button variant="outline" className="w-full" onClick={() => onAction("retry-ci")} disabled={busy}>
        <RotateCw aria-hidden="true" />
        Rilancia job CI
      </Button>
    </>
  );
  const mrLink = job.mr_web_url && (
    <Button asChild variant="outline" className="w-full">
      <a href={job.mr_web_url} target="_blank" rel="noreferrer">
        Apri la MR su GitLab
        <ExternalLink aria-hidden="true" />
      </a>
    </Button>
  );

  if (job.status === "waiting_approval") {
    return (
      <Panel title="La tua decisione" tone="amber">
        <p className="-mt-2 text-[13px] text-zinc-600">
          La proposta è nel worktree locale, non ancora su GitLab (autonomia {job.effective_autonomy}).
        </p>
        <ul className="space-y-2 text-[13px]">
          {proposalChecks(job).map((check) => (
            <li key={check.text} className="flex gap-2">
              {check.ok ? (
                <Check className="mt-0.5 size-4 shrink-0 text-green-600" aria-label="ok" />
              ) : (
                <TriangleAlert className="mt-0.5 size-4 shrink-0 text-amber-600" aria-label="attenzione" />
              )}
              {check.text}
            </li>
          ))}
        </ul>
        <div className="flex flex-col gap-2">
          <Button className="w-full" onClick={() => onAction("approve")} disabled={busy}>
            <ArrowUp aria-hidden="true" />
            Approva e push
          </Button>
          <Button variant="destructive" className="w-full" onClick={() => onAction("discard")} disabled={busy}>
            Scarta la proposta
          </Button>
        </div>
        {errorLine}
        <p className="text-xs text-muted-foreground">
          Il push rifà i controlli (branch protetto, MR aperta, remote fermo) e non usa mai force.
        </p>
      </Panel>
    );
  }

  if (job.status === "needs_human") {
    return (
      <Panel title="Serve te" tone="red">
        <p className="-mt-2 text-[13px] text-zinc-700">{job.needs_human_reason ?? "La sessione si è fermata."}</p>
        {job.can_allow_approval && (
          <>
            <p className="text-[13px] text-zinc-600">
              Il diff supera MAX_DIFF_LINES / MAX_FILES: se lo hai rivisto e ti va bene, puoi renderlo approvabile.
            </p>
            <Button className="w-full" onClick={() => onAction("allow-approval")} disabled={busy}>
              Consenti approvazione
            </Button>
          </>
        )}
        {retryCi}
        {/* Draft replies are still to be published or discarded: the server refuses. */}
        {!job.threads.some((thread) => thread.status === "draft") && (
          <>
            <p className="text-[13px] text-zinc-600">
              Se l&apos;hai già sistemata tu (rebase, job rilanciato su GitLab…), chiudi la sessione.
            </p>
            <Button variant="outline" className="w-full" onClick={() => onAction("resolve")} disabled={busy}>
              <Check aria-hidden="true" />
              Segna come risolta
            </Button>
          </>
        )}
        {mrLink}
        {errorLine}
      </Panel>
    );
  }

  if (job.status === "queued" || job.status === "running" || job.status === "verifying") {
    const text =
      job.status === "queued"
        ? "In coda: parte appena c'è uno slot libero."
        : job.status === "running"
          ? "L'agente sta lavorando. Segui i passi nella scheda Sessione."
          : "L'orchestratore controlla commit, diff e test.";
    return (
      <Panel title={job.status === "verifying" ? "Verifica in corso" : "Sessione in corso"} tone="plain">
        <p className="-mt-2 text-[13px] text-zinc-600">{text}</p>
        {job.status !== "verifying" && (
          <Button variant="outline" className="w-full" onClick={() => onAction("cancel")} disabled={busy}>
            Annulla la sessione
          </Button>
        )}
        {errorLine}
      </Panel>
    );
  }

  if (job.pushed_at) {
    return (
      <Panel title="Pushato" tone="plain">
        <p className="-mt-2 text-[13px] text-zinc-600">
          {job.pushed_commits.length} commit su <span className="font-mono text-xs">{job.ref}</span>
        </p>
        <ul className="space-y-1 font-mono text-xs">
          {job.pushed_commits.map((sha) => (
            <li key={sha}>{sha.slice(0, 12)}</li>
          ))}
        </ul>
        {mrLink}
      </Panel>
    );
  }

  return (
    <Panel title={CLOSED_TITLE[job.status] ?? "Sessione chiusa"} tone={job.status === "failed" ? "red" : "plain"}>
      {(job.error ?? job.summary) && <p className="-mt-2 text-[13px] text-zinc-700">{job.error ?? job.summary}</p>}
      {retryCi}
      {mrLink}
      {errorLine}
    </Panel>
  );
}
