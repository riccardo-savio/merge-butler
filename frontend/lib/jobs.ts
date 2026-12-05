import { EVENT_KIND_LABEL } from "@/lib/events";
import { capitalize, duration } from "@/lib/format";
import type { Tone } from "@/lib/tone";
import type {
  Job,
  JobDetail,
  JobOutcome,
  JobStatus,
  JobStreamEvent,
  JobThread,
  ThreadClass,
  ThreadReplyStatus,
} from "@/lib/types";

export const JOB_STATUS_LABEL: Record<JobStatus, string> = {
  queued: "in coda",
  running: "in esecuzione",
  verifying: "verifica",
  waiting_approval: "da approvare",
  pushed: "pushato",
  done: "fatto",
  needs_human: "serve un umano",
  failed: "fallito",
  superseded: "superato",
  cancelled: "annullato",
  interrupted: "interrotto",
};

export const JOB_STATUS_TONE: Record<JobStatus, Tone> = {
  queued: "blue",
  running: "blue",
  verifying: "blue",
  waiting_approval: "amber",
  pushed: "green",
  done: "green",
  needs_human: "red",
  failed: "red",
  superseded: "gray",
  cancelled: "gray",
  interrupted: "gray",
};

const ACTIVE: ReadonlySet<JobStatus> = new Set(["queued", "running", "verifying"]);

export function isActiveJob(status: JobStatus): boolean {
  return ACTIVE.has(status);
}

// Held for a human: no session runs, yet the job can still change in the background
// (superseded by a newer pipeline, settled when its drafts are handled).
const HELD: ReadonlySet<JobStatus> = new Set(["waiting_approval", "needs_human"]);

/** Statuses that ask for the user: always fetched, however many jobs ran after them. */
export const INBOX_JOB_STATUSES: readonly JobStatus[] = ["needs_human", "waiting_approval"];

/** Job page poll interval: fast while a session runs, slow while held, off once closed. */
export function jobRefreshMs(status: JobStatus): number {
  if (ACTIVE.has(status)) return 2_000;
  return HELD.has(status) ? 15_000 : 0;
}

export function jobTarget(job: Pick<Job, "project_path" | "mr_iid" | "ref">): string {
  return job.mr_iid !== null ? `${job.project_path}!${job.mr_iid}` : `${job.project_path}@${job.ref}`;
}

export const JOB_OUTCOME_LABEL: Record<JobOutcome, string> = {
  fixed: "corretto",
  partially_fixed: "corretto in parte",
  not_fixable: "non correggibile",
  needs_human: "serve un umano",
  retry_ci: "job CI rilanciati",
};

export const JOB_OUTCOME_TONE: Record<JobOutcome, Tone> = {
  fixed: "green",
  partially_fixed: "amber",
  not_fixable: "red",
  needs_human: "red",
  retry_ci: "blue",
};

/** Label of a job status coming as a plain string (e.g. from the worktree list). */
export function jobStatusLabel(status: string): string {
  return status in JOB_STATUS_LABEL ? JOB_STATUS_LABEL[status as JobStatus] : status;
}

// --- progress steps (job page header) --------------------------------------------------

export type StepState = "done" | "current" | "error" | "todo" | "skipped";
export type StepKey = "trigger" | "session" | "verify" | "approve" | "push";

export interface JobStep {
  key: StepKey;
  label: string;
  hint: string;
  state: StepState;
}

const STOPPED: ReadonlySet<JobStatus> = new Set([
  "needs_human",
  "failed",
  "superseded",
  "cancelled",
  "interrupted",
]);

type StepInput = Pick<
  JobDetail,
  | "status"
  | "kinds"
  | "started_at"
  | "ended_at"
  | "num_turns"
  | "inspection"
  | "pushed_at"
  | "pushed_commits"
  | "effective_autonomy"
>;

/** Where the job is in trigger → session → verify → approve → push, for the stepper. */
export function jobSteps(job: StepInput, now: Date = new Date()): JobStep[] {
  const ci = job.kinds.includes("ci_failed") || job.kinds.includes("branch_ci_failed");
  const firstKind = job.kinds[0];
  const steps: JobStep[] = [
    {
      key: "trigger",
      label: ci ? "Triage CI" : firstKind ? capitalize(EVENT_KIND_LABEL[firstKind]) : "Evento",
      hint: ci ? "da correggere" : "rilevato",
      state: "done",
    },
    { key: "session", label: "Sessione", hint: "", state: "todo" },
    { key: "verify", label: "Verifica", hint: "", state: "todo" },
    { key: "approve", label: "Approvazione", hint: "", state: "todo" },
    { key: "push", label: "Push", hint: "su GitLab", state: "todo" },
  ];
  const [, session, verify, approve, push] = steps as [JobStep, JobStep, JobStep, JobStep, JobStep];
  const turns = job.num_turns !== null ? ` · ${job.num_turns} turni` : "";
  const sessionDone = () => {
    session.state = "done";
    session.hint = `${duration(job.started_at, job.ended_at, now)}${turns}`;
  };
  const verifyDone = () => {
    verify.state = "done";
    verify.hint = "controlli ok";
  };
  const pushDone = () => {
    sessionDone();
    verifyDone();
    approve.state = job.effective_autonomy === "propose" ? "done" : "skipped";
    approve.hint = job.effective_autonomy === "propose" ? "approvata" : "automatica";
    push.state = "done";
    push.hint = `${job.pushed_commits.length} commit`;
  };

  if (job.pushed_at) {
    pushDone();
    return steps;
  }
  switch (job.status) {
    case "queued":
      session.state = "current";
      session.hint = "in coda";
      return steps;
    case "running":
      session.state = "current";
      session.hint = `in corso · ${duration(job.started_at, null, now)}`;
      return steps;
    case "verifying":
      sessionDone();
      verify.state = "current";
      verify.hint = "in corso";
      return steps;
    case "waiting_approval":
      sessionDone();
      verifyDone();
      approve.state = "current";
      approve.hint = "aspetta te";
      return steps;
    case "done":
    case "pushed":
      sessionDone();
      verifyDone();
      approve.state = "skipped";
      approve.hint = "non serve";
      push.state = "skipped";
      push.hint = "niente da pushare";
      return steps;
    default:
      break;
  }
  if (STOPPED.has(job.status)) {
    // Stopped where it was: after the verification if it ran, else in the session.
    const stop = job.inspection ? verify : session;
    if (stop === verify) sessionDone();
    stop.state = "error";
    stop.hint = JOB_STATUS_LABEL[job.status];
  }
  return steps;
}

// --- live session stream ---------------------------------------------------------------

export type StreamItemKind = "note" | "text" | "tool" | "tool_result" | "result" | "raw";

export interface StreamItem {
  id: string;
  ts: string;
  kind: StreamItemKind;
  /** Short tag in front of the line: the tool name, or "bloccato" for a refused call. */
  chip: string | null;
  title: string;
  body: string | null;
  error: boolean;
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" ? (value as Record<string, unknown>) : {};
}

function asText(value: unknown): string {
  if (typeof value === "string") return value;
  if (Array.isArray(value)) {
    return value
      .map((part) => {
        const record = asRecord(part);
        return typeof record.text === "string" ? record.text : JSON.stringify(part);
      })
      .join("\n");
  }
  return value === undefined || value === null ? "" : JSON.stringify(value, null, 2);
}

function firstLine(text: string): string {
  return (text.split("\n")[0] ?? "").slice(0, 160);
}

function toolDetail(input: Record<string, unknown>): string {
  const key = ["command", "file_path", "path", "pattern", "url", "query"].find(
    (k) => typeof input[k] === "string",
  );
  return key ? firstLine(String(input[key])) : "";
}

/** Pi's events (stored with Pi's own type, no subtype). A tool call is shown once, from the
 * assistant `message_end`; `tool_execution_start` is skipped and `tool_execution_end` is its result. */
function piItems(event: JobStreamEvent): StreamItem[] | null {
  const p = event.payload;
  const base = { id: `${event.id}`, ts: event.ts, chip: null, body: null, error: false };
  if (event.type === "session") {
    return [{ ...base, kind: "note", title: `sessione ${p.id ?? ""}` }];
  }
  if (event.type === "message_end") {
    const message = asRecord(p.message);
    if (message.role !== "assistant") return [];
    const blocks = Array.isArray(message.content) ? message.content : [];
    const items = blocks.flatMap((raw, index): StreamItem[] => {
      const block = asRecord(raw);
      const id = `${base.id}-${index}`;
      if (block.type === "text" && typeof block.text === "string" && block.text.trim()) {
        return [{ ...base, id, kind: "text", title: block.text.trim() }];
      }
      if (block.type === "toolCall") {
        const args = asRecord(block.arguments);
        return [
          { ...base, id, kind: "tool", chip: String(block.name ?? "tool"), title: toolDetail(args), body: JSON.stringify(args, null, 2) },
        ];
      }
      return [];
    });
    if (typeof message.errorMessage === "string" && message.errorMessage) {
      items.push({ ...base, id: `${base.id}-error`, kind: "note", title: message.errorMessage, error: true });
    }
    return items;
  }
  if (event.type === "tool_execution_end") {
    const error = p.isError === true;
    const result = asRecord(p.result);
    const text = asText(result.content ?? p.result);
    return [
      {
        ...base,
        kind: "tool_result",
        chip: error ? "bloccato" : null,
        title: error ? firstLine(text) : "risultato",
        body: text,
        error,
      },
    ];
  }
  if (event.type === "agent_end") {
    const messages = (Array.isArray(p.messages) ? p.messages : []).map(asRecord);
    const assistants = messages.filter((m) => m.role === "assistant");
    const last = assistants[assistants.length - 1];
    const stop = typeof last?.stopReason === "string" ? last.stopReason : "?";
    const text = last ? asText(last.content) : "";
    return [
      {
        ...base,
        kind: "result",
        title: `fine sessione: ${stop} · ${assistants.length} turni`,
        body: text || null,
        error: stop === "error" || stop === "aborted",
      },
    ];
  }
  return null;
}

/** Turns one stored stream-json line into the items shown in the live view. */
export function streamItems(event: JobStreamEvent): StreamItem[] {
  const p = event.payload;
  const base = { id: `${event.id}`, ts: event.ts, chip: null, body: null, error: false };
  const pi = piItems(event);
  if (pi) return pi;
  if (event.type.startsWith("orchestrator")) {
    if (event.type === "orchestrator:inspection") {
      const warnings = (p.warnings as string[] | undefined) ?? [];
      return [
        {
          ...base,
          kind: "note",
          title: `verifica: ${(p.commits as unknown[] | undefined)?.length ?? 0} commit, ${p.diff_lines ?? 0} righe`,
          body: warnings.length ? warnings.join("\n") : null,
          error: warnings.length > 0,
        },
      ];
    }
    const prompt = typeof p.prompt === "string" ? p.prompt : null;
    return [{ ...base, kind: "note", title: String(p.message ?? event.type), body: prompt }];
  }
  if (event.type === "system:init") {
    return [{ ...base, kind: "note", title: `sessione ${p.session_id ?? ""} · ${p.model ?? ""}` }];
  }
  if (event.type === "assistant" || event.type === "user") {
    const content = asRecord(p.message).content;
    const blocks = Array.isArray(content) ? content : [];
    return blocks.flatMap((raw, index): StreamItem[] => {
      const block = asRecord(raw);
      const id = `${base.id}-${index}`;
      if (block.type === "text" && typeof block.text === "string" && block.text.trim()) {
        return [{ ...base, id, kind: "text", title: block.text.trim() }];
      }
      if (block.type === "tool_use") {
        const input = asRecord(block.input);
        return [
          {
            ...base,
            id,
            kind: "tool",
            chip: String(block.name ?? "tool"),
            title: toolDetail(input),
            body: JSON.stringify(input, null, 2),
          },
        ];
      }
      if (block.type === "tool_result") {
        const error = block.is_error === true;
        const text = asText(block.content);
        return [
          {
            ...base,
            id,
            kind: "tool_result",
            chip: error ? "bloccato" : null,
            title: error ? firstLine(text) : "risultato",
            body: text,
            error,
          },
        ];
      }
      return [];
    });
  }
  if (event.type.startsWith("result")) {
    return [
      {
        ...base,
        kind: "result",
        title: `fine sessione: ${p.subtype ?? "?"} · ${p.num_turns ?? "?"} turni`,
        body: typeof p.result === "string" ? p.result : null,
        error: p.is_error === true,
      },
    ];
  }
  if (event.type === "raw") {
    return [{ ...base, kind: "raw", title: String(p.text ?? "") }];
  }
  return [];
}

/** The latest tool call of a stream, shown on the "agent at work" card. */
export function lastToolCall(events: JobStreamEvent[]): StreamItem | null {
  const tools = events.flatMap(streamItems).filter((item) => item.kind === "tool");
  return tools[tools.length - 1] ?? null;
}

// --- outcomes per driver ----------------------------------------------------------------

/** Published / waiting / needs-human / failed counts of a job list, for the driver comparison. */
export function driverOutcomeCounts(
  jobs: Pick<Job, "status" | "pushed_at">[],
): { label: string; count: number }[] {
  const count = (test: (job: Pick<Job, "status" | "pushed_at">) => boolean) => jobs.filter(test).length;
  return [
    { label: "Pubblicati", count: count((j) => j.status === "pushed" || j.pushed_at !== null) },
    { label: "Da approvare", count: count((j) => j.status === "waiting_approval") },
    { label: "Serve un umano", count: count((j) => j.status === "needs_human") },
    { label: "Falliti", count: count((j) => j.status === "failed") },
  ];
}

// --- review threads ---------------------------------------------------------------------

export const THREAD_CLASS_LABEL: Record<ThreadClass, string> = {
  code_change: "modifica al codice",
  answer_only: "solo risposta",
  disagree: "disaccordo",
  needs_human: "serve un umano",
};

export const THREAD_STATUS_LABEL: Record<ThreadReplyStatus, string> = {
  draft: "bozza",
  published: "pubblicata",
  discarded: "scartata",
};

export const THREAD_STATUS_TONE: Record<ThreadReplyStatus, Tone> = {
  draft: "amber",
  published: "green",
  discarded: "gray",
};

/** Whether a draft can be published by hand now (a code change needs its push first). */
export function canPublishThread(thread: JobThread, pushed: boolean): boolean {
  if (thread.status !== "draft" || !thread.reply_markdown?.trim()) return false;
  return thread.thread_class !== "code_change" || pushed;
}
