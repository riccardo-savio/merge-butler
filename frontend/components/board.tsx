"use client";

import { ExternalLink } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import useSWR from "swr";

import { EventDetail, useStartJob } from "@/components/event-detail";
import { Button } from "@/components/ui/button";
import { StatusChip, ToneDot } from "@/components/ui/status-chip";
import { apiFetch, swrFetcher } from "@/lib/api";
import { type Board, type BoardCard, COLUMNS } from "@/lib/board";
import { EVENT_KIND_LABEL } from "@/lib/events";
import { duration, timeAgo } from "@/lib/format";
import { isActiveJob, lastToolCall } from "@/lib/jobs";
import type { Job, JobStreamEvent } from "@/lib/types";
import { useAction } from "@/lib/use-action";
import { cn } from "@/lib/utils";

/** Latest tool call of a running session, polled from the tail of its stream. */
function LiveStep({ jobId }: { jobId: number }) {
  const { data } = useSWR<JobStreamEvent[]>(`/api/jobs/${jobId}/events?tail=30`, swrFetcher, {
    refreshInterval: 3_000,
  });
  const step = data ? lastToolCall(data) : null;
  if (!step) return null;
  return (
    <p className="flex items-center gap-2 overflow-hidden rounded-md bg-zinc-100 px-2 py-1.5 font-mono text-xs text-zinc-700">
      <span className="shrink-0 font-sans font-medium text-blue-700">{step.chip}</span>
      <span className="truncate">{step.title}</span>
    </p>
  );
}

function MrLink({ card }: { card: BoardCard }) {
  if (!card.mr) return null;
  return (
    <Button asChild variant="ghost">
      <a href={card.mr.web_url} target="_blank" rel="noreferrer">
        Apri la MR
        <ExternalLink aria-hidden="true" />
      </a>
    </Button>
  );
}

/** A one-click job action on the card ("cancel", "resolve"); the board refreshes on its own. */
function JobActionButton({ job, action, label }: { job: Job; action: "cancel" | "resolve"; label: string }) {
  const { busy, error, run } = useAction();
  return (
    <>
      <Button
        variant="ghost"
        disabled={busy}
        onClick={() => void run(() => apiFetch<Job>(`/api/jobs/${job.id}/${action}`, { method: "POST" }))}
      >
        {label}
      </Button>
      {error && <p className="w-full text-xs text-red-700">{error}</p>}
    </>
  );
}

function CardActions({ card, onToggleDetails, detailsOpen }: {
  card: BoardCard;
  onToggleDetails: () => void;
  detailsOpen: boolean;
}) {
  const { start, busy, error } = useStartJob();
  const { job, event } = card;
  const details = event && (
    <Button variant="ghost" onClick={onToggleDetails} aria-expanded={detailsOpen}>
      {detailsOpen ? "Nascondi i dettagli" : event.kind === "ci_failed" || event.kind === "branch_ci_failed" ? "Vedi i job falliti" : "Dettagli"}
    </Button>
  );

  let actions: React.ReactNode = null;
  if (card.reason === "session" && job) {
    const href = `/jobs/${job.id}`;
    if (card.column === "approve") {
      actions = (
        <Button asChild>
          <Link href={href}>Rivedi e approva</Link>
        </Button>
      );
    } else if (card.column === "agent") {
      actions = (
        <>
          <Button asChild variant="outline">
            <Link href={href}>Segui dal vivo</Link>
          </Button>
          {(job.status === "queued" || job.status === "running") && (
            <JobActionButton job={job} action="cancel" label="Ferma" />
          )}
        </>
      );
    } else {
      actions = (
        <>
          <Button asChild>
            <Link href={href}>Apri la sessione</Link>
          </Button>
          <MrLink card={card} />
          {job.status === "needs_human" && <JobActionButton job={job} action="resolve" label="Segna risolta" />}
        </>
      );
    }
  } else if (card.reason === "held" && event) {
    actions = (
      <>
        <Button onClick={() => start(event.id)} disabled={busy}>
          Sblocca e avvia
        </Button>
        {details}
      </>
    );
  } else if (card.column === "you") {
    actions = (
      <>
        {details}
        <MrLink card={card} />
      </>
    );
  } else if (card.reason === "ci" && event) {
    actions = details;
  }
  if (!actions) return null;
  return (
    <div className="flex flex-wrap gap-2 pt-1">
      {actions}
      {error && <p className="w-full text-xs text-red-700">{error}</p>}
    </div>
  );
}

function CardBody({ card }: { card: BoardCard }) {
  const { job } = card;
  if (card.column === "approve" && job) {
    return (
      <>
        {card.detail && <p className="line-clamp-3 text-[13px] text-zinc-600">{card.detail}</p>}
        {job.diff_lines !== null && (
          <p className="text-xs text-muted-foreground">
            {job.diff_lines} righe in {job.files_changed ?? "?"} file
          </p>
        )}
      </>
    );
  }
  if (card.column === "agent" && job && isActiveJob(job.status)) {
    return (
      <>
        <p className="text-[13px] text-zinc-600">
          {card.detail ?? `Sta lavorando su: ${job.kinds.map((kind) => EVENT_KIND_LABEL[kind]).join(", ")}.`}
        </p>
        {job.status === "running" && <LiveStep jobId={job.id} />}
      </>
    );
  }
  return card.detail ? <p className="text-[13px] text-zinc-600">{card.detail}</p> : null;
}

function chipLabel(card: BoardCard): string {
  const job = card.job;
  if (card.reason === "session" && job?.status === "running" && job.started_at) {
    return duration(job.started_at, null);
  }
  return card.chip.label;
}

function TitleLink({ card, className }: { card: BoardCard; className: string }) {
  if (card.mr) {
    return (
      <a href={card.mr.web_url} target="_blank" rel="noreferrer" className={cn(className, "hover:underline")}>
        {card.title}
      </a>
    );
  }
  if (card.job) {
    return (
      <Link href={`/jobs/${card.job.id}`} className={cn(className, "hover:underline")}>
        {card.title}
      </Link>
    );
  }
  return <span className={className}>{card.title}</span>;
}

function CardWarning({ warning }: { warning: string | null }) {
  if (!warning) return null;
  return (
    <p className="text-xs text-amber-700">
      {warning}{" "}
      <Link href="/repos" className="font-medium text-indigo-700 hover:underline">
        Configura
      </Link>
    </p>
  );
}

export function BoardCardView({ card }: { card: BoardCard }) {
  const [open, setOpen] = useState(false);
  const compact = card.column === "fine";
  return (
    <article
      className={cn(
        "flex flex-col rounded-xl border bg-card",
        compact ? "gap-1.5 px-4 py-3.5" : "gap-2.5 p-4",
        card.column === "approve" && "border-amber-300",
      )}
    >
      <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
        <span className="break-all font-mono text-xs text-muted-foreground">
          {card.repo} {card.target}
        </span>
        <span className="flex items-center gap-1.5">
          {card.job?.driver === "pi" && <StatusChip tone="gray">pi</StatusChip>}
          <StatusChip tone={card.chip.tone} live={card.chip.live}>
            {chipLabel(card)}
          </StatusChip>
        </span>
      </div>
      <h3 className={cn("font-semibold", compact ? "text-sm" : "text-[15px] leading-[21px]")}>
        <TitleLink card={card} className="text-foreground" />
      </h3>
      {compact ? (
        card.mr && (
          <span className="text-xs text-muted-foreground">
            {card.mr.draft ? "Draft · " : ""}aggiornata {timeAgo(card.mr.gitlab_updated_at)}
          </span>
        )
      ) : (
        <CardBody card={card} />
      )}
      <CardWarning warning={card.warning} />
      {!compact && <CardActions card={card} detailsOpen={open} onToggleDetails={() => setOpen(!open)} />}
      {open && card.event && (
        <div className="rounded-lg border bg-zinc-50 p-3">
          <EventDetail eventId={card.event.id} withAction={false} />
        </div>
      )}
    </article>
  );
}

/** The four columns, from "needs you" on the left to "all good" on the right. */
export function BoardView({ board }: { board: Board }) {
  return (
    <div className="grid gap-4 md:grid-cols-2 min-[1360px]:grid-cols-4">
      {COLUMNS.map((column) => {
        const cards = board.columns[column.key];
        return (
          <section key={column.key} aria-labelledby={`col-${column.key}`} className="flex min-w-0 flex-col gap-2.5">
            <h2 id={`col-${column.key}`} className="flex items-center gap-2 text-[13px] font-semibold">
              <ToneDot tone={column.tone} />
              {column.label}
              <span className="font-medium text-muted-foreground">{cards.length}</span>
            </h2>
            {cards.length === 0 ? (
              <p className="rounded-xl border border-dashed px-4 py-6 text-center text-[13px] text-muted-foreground">
                {column.key === "you" ? "Niente che aspetti te." : "Nessuna MR qui."}
              </p>
            ) : (
              cards.map((card) => <BoardCardView key={card.key} card={card} />)
            )}
          </section>
        );
      })}
    </div>
  );
}
