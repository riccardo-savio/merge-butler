import { useMemo } from "react";
import useSWR from "swr";

import { swrFetcher } from "@/lib/api";
import { buildBoard } from "@/lib/board";
import { INBOX_JOB_STATUSES } from "@/lib/jobs";
import type { AppEvent, Job, MergeRequest } from "@/lib/types";

const SLOW_MS = 15_000;
const FAST_MS = 5_000;

// Own query for the sessions asking for the user: they must stay on the board
// however many sessions ran after them.
const INBOX_JOBS_KEY = `/api/jobs?limit=200&${INBOX_JOB_STATUSES.map((s) => `status=${s}`).join("&")}`;

/** MRs, sessions and open events, sorted into the board. Shared by the sidebar badge
 * and the overview page (SWR deduplicates the requests). */
export function useOverview() {
  const mrs = useSWR<MergeRequest[]>("/api/merge-requests", swrFetcher, { refreshInterval: SLOW_MS });
  const recentJobs = useSWR<Job[]>("/api/jobs?limit=30", swrFetcher, { refreshInterval: FAST_MS });
  const inboxJobs = useSWR<Job[]>(INBOX_JOBS_KEY, swrFetcher, { refreshInterval: FAST_MS });
  const openEvents = useSWR<AppEvent[]>("/api/events?open=true&limit=200", swrFetcher, {
    refreshInterval: SLOW_MS,
  });

  const jobs = useMemo(() => {
    const byId = new Map<number, Job>();
    for (const job of [...(recentJobs.data ?? []), ...(inboxJobs.data ?? [])]) byId.set(job.id, job);
    return [...byId.values()].sort((a, b) => b.id - a.id);
  }, [recentJobs.data, inboxJobs.data]);
  const board = useMemo(
    () => (mrs.data && openEvents.data ? buildBoard(mrs.data, jobs, openEvents.data) : null),
    [mrs.data, jobs, openEvents.data],
  );
  const error = (mrs.error ?? recentJobs.error ?? inboxJobs.error ?? openEvents.error) as Error | undefined;
  return { board, jobs, mrs: mrs.data, error };
}
