import { eventTarget, guardReason, shortTarget, triageOutcome } from "@/lib/events";
import type { Tone } from "@/lib/tone";
import type { AppEvent, Job } from "@/lib/types";

export type ActivityIcon = "play" | "fail" | "shield" | "retry" | "check" | "push" | "message" | "stop";

export interface ActivityItem {
  key: string;
  at: string;
  icon: ActivityIcon;
  tone: Tone;
  text: string;
  target: string;
  /** Job page of the item, when there is one. */
  jobId: number | null;
}

function fromEvent(event: AppEvent): ActivityItem[] {
  const base = { at: event.created_at, target: eventTarget(event), jobId: event.job_id };
  const items: ActivityItem[] = [];
  const guard = event.status === "new" ? guardReason(event) : null;
  if (guard) {
    items.push({ ...base, key: `event-${event.id}-guard`, icon: "shield", tone: "amber", text: `Fermato dal guardrail: ${guard}` });
  } else if (triageOutcome(event) === "retrying") {
    items.push({ ...base, key: `event-${event.id}-retry`, icon: "retry", tone: "gray", text: "Retry automatico dei job falliti" });
  }
  const text: Record<AppEvent["kind"], [string, ActivityIcon, Tone]> = {
    ci_failed: ["Pipeline rossa", "fail", "red"],
    branch_ci_failed: ["Pipeline rossa sul branch", "fail", "red"],
    review_threads: ["Nuovi thread di review", "message", "gray"],
    conflict: ["Conflitto con il branch di destinazione", "fail", "red"],
  };
  const [label, icon, tone] = text[event.kind];
  items.push({ ...base, key: `event-${event.id}`, icon, tone, text: label });
  return items;
}

function fromJob(job: Job): ActivityItem[] {
  const base = { target: shortTarget(job.project_path, job.mr_iid, job.ref), jobId: job.id };
  const items: ActivityItem[] = [];
  if (job.started_at) {
    items.push({ ...base, key: `job-${job.id}-start`, at: job.started_at, icon: "play", tone: "blue", text: `Sessione #${job.id} avviata` });
  }
  if (job.pushed_at) {
    const n = job.pushed_commits.length;
    items.push({ ...base, key: `job-${job.id}-push`, at: job.pushed_at, icon: "push", tone: "green", text: `Push di ${n} commit` });
  }
  const end: Partial<Record<Job["status"], [string, ActivityIcon, Tone]>> = {
    waiting_approval: ["Proposta pronta da approvare", "check", "amber"],
    needs_human: [`Sessione #${job.id} ferma: serve te`, "stop", "red"],
    failed: [`Sessione #${job.id} fallita`, "stop", "red"],
    done: [`Sessione #${job.id} conclusa`, "check", "green"],
  };
  const closing = end[job.status];
  // Pushed jobs already have their push line: no "concluded" right after it.
  if (job.ended_at && closing && !(job.status === "done" && job.pushed_at)) {
    const [text, icon, tone] = closing;
    items.push({ ...base, key: `job-${job.id}-end`, at: job.ended_at, icon, tone, text });
  }
  return items;
}

/** Newest first: what happened on events and sessions, merged into one feed. */
export function activityFeed(events: AppEvent[], jobs: Job[], limit = 8): ActivityItem[] {
  return [...events.flatMap(fromEvent), ...jobs.flatMap(fromJob)]
    .sort((a, b) => b.at.localeCompare(a.at))
    .slice(0, limit);
}
