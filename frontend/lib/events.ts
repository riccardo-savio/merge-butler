import type { AppEvent, CiJobDecision, CiTriageOutcome, EventKind, EventStatus } from "@/lib/types";

export const EVENT_KIND_LABEL: Record<EventKind, string> = {
  ci_failed: "CI fallita",
  branch_ci_failed: "CI branch fallita",
  review_threads: "thread di review",
  conflict: "conflitto",
};

export const EVENT_STATUS_LABEL: Record<EventStatus, string> = {
  new: "nuovo",
  queued: "in coda",
  merged_into_job: "in un job",
  ignored: "ignorato",
  unmapped: "repo non mappato",
  obsolete: "obsoleto",
};

/** Last segment of a GitLab path: "team/sub/search-api" -> "search-api". */
export function repoName(projectPath: string): string {
  return projectPath.split("/").at(-1) ?? projectPath;
}

/** "repo!42" for an MR, "repo@branch" for a branch. */
export function shortTarget(projectPath: string, mrIid: number | null, ref: string | null): string {
  const repo = repoName(projectPath);
  return mrIid !== null ? `${repo}!${mrIid}` : `${repo}@${ref ?? "?"}`;
}

export function eventTarget(event: AppEvent): string {
  return shortTarget(event.project_path, event.mr_iid, event.ref);
}

export function payloadString(event: AppEvent, key: string): string | null {
  const value = event.payload[key];
  return typeof value === "string" ? value : null;
}

export const TRIAGE_LABEL: Record<CiTriageOutcome, string> = {
  agent: "da correggere (agente)",
  retrying: "retry in corso",
  waiting: "in attesa (approvazione)",
  retry_suggested: "retry consigliato",
  needs_human: "needs_human",
};

export const DECISION_LABEL: Record<CiJobDecision, string> = {
  agent: "agente",
  retried: "retry fatto",
  retry_suggested: "retry consigliato",
  gate: "controllo",
  needs_human: "needs_human",
  ignored: "allow_failure",
};

const TRIAGE_OUTCOMES = new Set<string>(Object.keys(TRIAGE_LABEL));

/** Triage outcome stored in a CI event payload, if the event was triaged. */
export function triageOutcome(event: AppEvent): CiTriageOutcome | null {
  const triage = event.payload.triage;
  if (typeof triage !== "object" || triage === null) return null;
  const outcome = (triage as Record<string, unknown>).outcome;
  return typeof outcome === "string" && TRIAGE_OUTCOMES.has(outcome)
    ? (outcome as CiTriageOutcome)
    : null;
}

/** Why the planner holds the event back (F8 guardrail), if it does. */
export function guardReason(event: AppEvent): string | null {
  const guard = event.payload.guard;
  if (!guard || typeof guard !== "object") return null;
  const reason = (guard as Record<string, unknown>).reason;
  return typeof reason === "string" ? reason : null;
}
