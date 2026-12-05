import type { MergeRequest } from "@/lib/types";

export interface RepoGroup {
  projectPath: string;
  mergeRequests: MergeRequest[];
}

/** Groups MRs by repo, repos sorted by path, MRs by most recently updated on GitLab. */
export function groupByRepo(mrs: MergeRequest[]): RepoGroup[] {
  const groups = new Map<string, MergeRequest[]>();
  for (const mr of mrs) {
    const list = groups.get(mr.project_path) ?? [];
    list.push(mr);
    groups.set(mr.project_path, list);
  }
  return [...groups.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([projectPath, list]) => ({
      projectPath,
      mergeRequests: [...list].sort((a, b) =>
        (b.gitlab_updated_at ?? "").localeCompare(a.gitlab_updated_at ?? ""),
      ),
    }));
}

export function hasConflict(mr: MergeRequest): boolean {
  return mr.has_conflicts || mr.detailed_merge_status === "conflict";
}

export type CiState = "failed" | "success" | "running" | "none";

export function ciState(status: string | null): CiState {
  if (status === null) return "none";
  if (status === "failed") return "failed";
  if (status === "success") return "success";
  return "running";
}
