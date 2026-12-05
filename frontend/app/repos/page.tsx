"use client";

import { ScanSearch } from "lucide-react";
import { useState } from "react";
import useSWR from "swr";

import { RepoList, RepoProblems } from "@/components/repo-list";
import { Button } from "@/components/ui/button";
import { WorktreePanel } from "@/components/worktree-panel";
import { swrFetcher } from "@/lib/api";
import { scanRepos, sortRepos } from "@/lib/repos";
import type { Repo, ScanSummary } from "@/lib/types";
import { useAction } from "@/lib/use-action";

export default function ReposPage() {
  const { data, error, isLoading, mutate } = useSWR<Repo[]>("/api/repos", swrFetcher);
  const [summary, setSummary] = useState<ScanSummary | null>(null);
  const { busy: scanning, error: scanError, run } = useAction();

  const scan = () =>
    void run(async () => {
      setSummary(await scanRepos());
      await mutate();
    });

  const repos = data ? sortRepos(data) : [];
  const withClone = repos.filter((repo) => repo.local_path).length;

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="space-y-1">
          <h1 className="text-2xl font-semibold tracking-tight">Repo</h1>
          <p className="text-zinc-600">
            {data
              ? `${repos.length} progetti GitLab, ${withClone} con un clone locale in REPO_ROOTS. Le modifiche si salvano da sole.`
              : "Progetti GitLab e cloni locali in REPO_ROOTS."}
          </p>
        </div>
        <Button variant="outline" onClick={scan} disabled={scanning}>
          <ScanSearch className={scanning ? "animate-pulse" : undefined} aria-hidden="true" />
          {scanning ? "Scansione…" : "Riscansiona i cloni"}
        </Button>
      </div>

      {summary && (
        <div className="rounded-xl border bg-card px-4 py-3 text-[13px]" role="status">
          <p>
            {summary.discovered} cloni trovati · {summary.created} nuovi · {summary.mapped} mappati ·{" "}
            {summary.unmapped} senza clone · {summary.unresolved} non risolti
          </p>
          {summary.errors.map((message) => (
            <p key={message} className="text-red-700">
              {message}
            </p>
          ))}
        </div>
      )}
      {scanError && <p className="text-[13px] text-red-700">Scansione fallita: {scanError}</p>}
      {isLoading && <p className="text-[13px] text-muted-foreground">Caricamento…</p>}
      {error && <p className="text-[13px] text-red-700">{(error as Error).message}</p>}

      {data && (
        <>
          <RepoProblems repos={repos} onChanged={() => mutate()} />
          <RepoList repos={repos} onChanged={() => mutate()} />
        </>
      )}
      <WorktreePanel />
    </div>
  );
}
