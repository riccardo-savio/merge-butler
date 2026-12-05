import { guardReason, repoName, triageOutcome } from "@/lib/events";
import { ciState, hasConflict } from "@/lib/merge-requests";
import type { Tone } from "@/lib/tone";
import type { AppEvent, CiTriageOutcome, Job, MergeRequest } from "@/lib/types";

/** Board columns, left to right from "needs you" to "all good". */
export type Column = "you" | "approve" | "agent" | "fine";

export const COLUMNS: readonly { key: Column; label: string; tone: Tone }[] = [
  { key: "you", label: "Serve te", tone: "red" },
  { key: "approve", label: "Da approvare", tone: "amber" },
  { key: "agent", label: "Agente al lavoro", tone: "blue" },
  { key: "fine", label: "In ordine", tone: "green" },
];

export interface Chip {
  label: string;
  tone: Tone;
  /** Something is moving right now (pulsing dot). */
  live: boolean;
}

/** Why a card sits in its column: picks the buttons it shows. */
export type CardReason = "session" | "held" | "ci" | "conflict" | "review" | "fine";

export interface BoardCard {
  key: string;
  column: Column;
  reason: CardReason;
  repo: string;
  /** "!76" for an MR, the branch name otherwise. */
  target: string;
  title: string;
  chip: Chip;
  /** One sentence on what is going on. */
  detail: string | null;
  /** Problem that stops the agent from helping (no local clone...). */
  warning: string | null;
  mr: MergeRequest | null;
  job: Job | null;
  event: AppEvent | null;
  sortKey: string;
}

export interface Board {
  columns: Record<Column, BoardCard[]>;
  /** Cards waiting for the user (sidebar badge). */
  attention: number;
}

type Placement = Pick<BoardCard, "column" | "reason" | "chip" | "detail">;

function place(
  column: Column,
  reason: CardReason,
  label: string,
  tone: Tone,
  detail: string | null,
  live = false,
): Placement {
  return { column, reason, chip: { label, tone, live }, detail };
}

function fromJob(job: Job): Placement | null {
  switch (job.status) {
    case "queued":
      return place("agent", "session", "In coda", "blue", "La sessione parte appena c'è uno slot libero.");
    case "running":
      return place("agent", "session", "In corso", "blue", null, true);
    case "verifying":
      return place("agent", "session", "Verifica", "blue", "L'orchestratore controlla commit e test.", true);
    case "waiting_approval":
      return place("approve", "session", "Proposta pronta", "amber", job.summary);
    case "needs_human":
      return place("you", "session", "Sessione ferma", "red", job.needs_human_reason ?? job.summary);
    default:
      return null;
  }
}

function fromHeld(event: AppEvent): Placement | null {
  const reason = event.status === "new" ? guardReason(event) : null;
  return reason ? place("you", "held", "Bloccato", "amber", `Fermato dal guardrail: ${reason}.`) : null;
}

function fromTriage(outcome: CiTriageOutcome | null): Placement {
  switch (outcome) {
    case "needs_human":
      return place("you", "ci", "CI rossa", "red", "Il triage non sa classificare l'errore: serve uno sguardo.");
    case "retry_suggested":
      return place("you", "ci", "Retry consigliato", "amber", "Errore di infrastruttura: rilancia il job su GitLab.");
    case "waiting":
      // Only gate jobs failed: they wait for the reviewers' approval, not for the user.
      return place("fine", "ci", "Attende approvazione", "gray", null);
    case "retrying":
      return place("agent", "ci", "Retry in corso", "blue", "Errore di infrastruttura: job rilanciato in automatico.", true);
    case "agent":
      return place("agent", "ci", "In coda", "blue", "CI rossa: la sessione dell'agente parte a breve.");
    default:
      return place("agent", "ci", "Triage", "blue", "Analizzo i job falliti.", true);
  }
}

function trustedReview(event: AppEvent): boolean {
  return event.kind === "review_threads" && event.status === "new" && Number(event.payload.trusted ?? 0) > 0;
}

const FINE_CHIP: Record<ReturnType<typeof ciState>, Chip> = {
  success: { label: "CI verde", tone: "green", live: false },
  running: { label: "CI in corso", tone: "gray", live: true },
  none: { label: "Nessuna pipeline", tone: "gray", live: false },
  failed: { label: "CI rossa", tone: "red", live: false },
};

function latestJobs(jobs: Job[], key: (job: Job) => string | null): Map<string, Job> {
  const latest = new Map<string, Job>();
  for (const job of jobs) {
    const k = key(job);
    if (k === null) continue;
    const current = latest.get(k);
    if (!current || job.id > current.id) latest.set(k, job);
  }
  return latest;
}

const branchKey = (repoId: number, ref: string | null) => `${repoId}@${ref ?? ""}`;

/** Sorts MRs, branch pipelines and sessions into the four board columns. */
export function buildBoard(mrs: MergeRequest[], jobs: Job[], openEvents: AppEvent[]): Board {
  const byId = new Map(jobs.map((job) => [job.id, job]));
  const allJobs = [...byId.values()];
  const mrJobs = latestJobs(allJobs, (job) => (job.mr_id !== null ? String(job.mr_id) : null));
  const branchJobs = latestJobs(allJobs, (job) => (job.mr_id === null ? branchKey(job.repo_id, job.ref) : null));
  const used = new Set<number>();
  const cards: BoardCard[] = [];

  for (const mr of mrs) {
    const job = mrJobs.get(String(mr.id)) ?? null;
    const events = openEvents.filter((event) => event.mr_id === mr.id);
    const held = events.map(fromHeld).find((p) => p !== null) ?? null;
    let placement = (job && fromJob(job)) ?? held;
    if (!placement && ciState(mr.head_pipeline_status) === "failed") {
      placement = fromTriage(mr.ci_triage_outcome);
    }
    if (!placement && hasConflict(mr)) {
      placement = place("you", "conflict", "Conflitto", "red", `In conflitto con ${mr.target_branch}.`);
    }
    if (!placement && events.some(trustedReview)) {
      placement = place("agent", "review", "In coda", "blue", "Nuovi thread di review: l'agente prepara le risposte.");
    }
    placement ??= { column: "fine", reason: "fine", chip: FINE_CHIP[ciState(mr.head_pipeline_status)], detail: null };
    if (job && placement.column !== "fine") used.add(job.id);
    cards.push({
      key: `mr-${mr.id}`,
      ...placement,
      repo: repoName(mr.project_path),
      target: `!${mr.iid}`,
      title: mr.title,
      warning: mr.repo_status === "ok" ? null : "Nessun clone locale: l'agente non può intervenire.",
      mr,
      job,
      // The event the card's buttons act on: the held one first, then the CI failure.
      event:
        events.find((event) => fromHeld(event) !== null) ??
        events.find((event) => event.kind === "ci_failed") ??
        events[0] ??
        null,
      sortKey: mr.gitlab_updated_at ?? "",
    });
  }

  const branches = new Map<string, AppEvent>();
  for (const event of openEvents) {
    if (event.kind !== "branch_ci_failed") continue;
    const key = branchKey(event.repo_id, event.ref);
    const current = branches.get(key);
    if (!current || event.id > current.id) branches.set(key, event);
  }
  for (const [key, event] of branches) {
    const job = branchJobs.get(key) ?? null;
    const placement = (job && fromJob(job)) ?? fromHeld(event) ?? fromTriage(triageOutcome(event));
    if (job) used.add(job.id);
    cards.push({
      key: `branch-${key}`,
      ...placement,
      repo: repoName(event.project_path),
      target: event.ref ?? "?",
      title: typeof event.payload.tag === "string" ? `Pipeline rossa sul tag ${event.payload.tag}` : "Pipeline rossa sul branch",
      warning: null,
      mr: null,
      job,
      event,
      sortKey: event.created_at,
    });
  }

  // Sessions still asking for something whose MR is gone from the list (merged, closed).
  for (const job of allJobs) {
    if (used.has(job.id) || mrs.some((mr) => mr.id === job.mr_id)) continue;
    if (job.mr_id === null && branches.has(branchKey(job.repo_id, job.ref))) continue;
    const placement = fromJob(job);
    if (!placement) continue;
    cards.push({
      key: `job-${job.id}`,
      ...placement,
      repo: repoName(job.project_path),
      target: job.mr_iid !== null ? `!${job.mr_iid}` : job.ref ?? "?",
      title: job.mr_title ?? `Sessione #${job.id}`,
      warning: null,
      mr: null,
      job,
      event: null,
      sortKey: job.started_at ?? job.ended_at ?? "",
    });
  }

  const columns: Record<Column, BoardCard[]> = { you: [], approve: [], agent: [], fine: [] };
  for (const card of cards) columns[card.column].push(card);
  for (const list of Object.values(columns)) list.sort((a, b) => b.sortKey.localeCompare(a.sortKey));
  return { columns, attention: columns.you.length + columns.approve.length };
}
