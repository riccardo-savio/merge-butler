import { apiFetch } from "@/lib/api";
import type { Tone } from "@/lib/tone";
import type { Repo, RepoStatus, RepoUpdate, ScanSummary } from "@/lib/types";

export const REPO_STATUS_LABEL: Record<RepoStatus, string> = {
  ok: "ok",
  unmapped: "Senza clone",
  missing: "Clone non trovato",
  unresolved: "Progetto non risolto",
  disabled: "Disattivato",
};

export const REPO_STATUS_TONE: Record<RepoStatus, Tone> = {
  ok: "green",
  unmapped: "amber",
  missing: "red",
  unresolved: "red",
  disabled: "gray",
};

export function updateRepo(id: number, changes: RepoUpdate): Promise<Repo> {
  return apiFetch<Repo>(`/api/repos/${id}`, {
    method: "PATCH",
    body: JSON.stringify(changes),
  });
}

export function scanRepos(): Promise<ScanSummary> {
  return apiFetch<ScanSummary>("/api/repos/scan", { method: "POST" });
}

/** "a, b ,, c" -> ["a", "b", "c"] */
export function parseList(value: string): string[] {
  return value
    .split(",")
    .map((item) => item.trim())
    .filter((item) => item.length > 0);
}

/** Empty input means "no override": send null so the backend falls back. */
export function blankToNull(value: string): string | null {
  const trimmed = value.trim();
  return trimmed.length > 0 ? trimmed : null;
}

/** Problems first, then alphabetical. */
export function sortRepos(repos: Repo[]): Repo[] {
  const rank: Record<RepoStatus, number> = {
    unresolved: 0,
    missing: 1,
    ok: 2,
    unmapped: 3,
    disabled: 4,
  };
  return [...repos].sort(
    (a, b) =>
      rank[a.status] - rank[b.status] ||
      a.path_with_namespace.localeCompare(b.path_with_namespace),
  );
}
