"use client";

import { Trash2 } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import useSWR from "swr";

import { Button } from "@/components/ui/button";
import { StatusChip } from "@/components/ui/status-chip";
import { apiFetch, swrFetcher } from "@/lib/api";
import { repoName } from "@/lib/events";
import { timeAgo } from "@/lib/format";
import { jobStatusLabel } from "@/lib/jobs";
import type { Tone } from "@/lib/tone";
import type { Worktree, WorktreeCleanup, WorktreeList, WorktreeState } from "@/lib/types";
import { useAction } from "@/lib/use-action";

const STATE_LABEL: Record<WorktreeState, string> = {
  active: "Sessione attiva",
  kept: "Da ispezionare",
  expired: "Scaduto",
  finished: "Sessione chiusa",
  orphan: "Orfano",
};

const STATE_TONE: Record<WorktreeState, Tone> = {
  active: "blue",
  kept: "amber",
  expired: "gray",
  finished: "gray",
  orphan: "red",
};

function expiresIn(iso: string | null): string | null {
  if (!iso) return null;
  const days = Math.ceil((new Date(iso).getTime() - Date.now()) / 86_400_000);
  return days > 0 ? `rimosso tra ${days} g` : "in rimozione";
}

function details(worktree: Worktree): string {
  const parts = [repoName(worktree.project_path), worktree.head?.slice(0, 8) ?? "?"];
  if (worktree.job_status) parts.push(`sessione ${jobStatusLabel(worktree.job_status)}`);
  else if (worktree.state === "orphan") parts.push("nessuna sessione collegata");
  if (worktree.job_ended_at) parts.push(`chiusa ${timeAgo(worktree.job_ended_at)}`);
  const expiry = expiresIn(worktree.expires_at);
  if (expiry) parts.push(expiry);
  return parts.join(" · ");
}

export function WorktreePanel() {
  const { data, error, mutate } = useSWR<WorktreeList>("/api/worktrees", swrFetcher, {
    refreshInterval: 30_000,
  });
  const [message, setMessage] = useState<string | null>(null);
  const { busy, error: actionError, run } = useAction();

  const remove = (worktree: Worktree) => {
    if (!window.confirm(`Rimuovere ${worktree.path}? Le modifiche non pushate andranno perse.`)) {
      return;
    }
    setMessage(null);
    void run(async () => {
      await apiFetch(`/api/worktrees/${worktree.repo_id}/${encodeURIComponent(worktree.name)}`, {
        method: "DELETE",
      });
      await mutate();
    });
  };

  const cleanup = () => {
    setMessage(null);
    void run(async () => {
      const result = await apiFetch<WorktreeCleanup>("/api/worktrees/cleanup", { method: "POST" });
      setMessage(
        `${result.removed} rimossi · ${result.kept} conservati · ${result.orphans} orfani` +
          (result.errors.length ? ` · errori: ${result.errors.join("; ")}` : ""),
      );
      await mutate();
    });
  };

  return (
    <section aria-labelledby="worktrees" className="overflow-hidden rounded-xl border bg-card">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b px-5 py-3.5">
        <div className="space-y-0.5">
          <h2 id="worktrees" className="text-[13px] font-semibold">
            Worktree
          </h2>
          <p className="text-xs text-muted-foreground">
            Uno per sessione in &lt;repo&gt;/.worktrees/. Quelli da ispezionare restano fino alla scadenza; gli
            orfani si rimuovono a mano.
          </p>
        </div>
        <Button variant="outline" onClick={cleanup} disabled={busy}>
          Pulisci ora
        </Button>
      </div>
      {(message || actionError || error || (data?.errors.length ?? 0) > 0) && (
        <div className="space-y-1 border-b px-5 py-2.5 text-xs">
          {message && <p className="text-zinc-600">{message}</p>}
          {actionError && <p className="text-red-700">{actionError}</p>}
          {error && <p className="text-red-700">{(error as Error).message}</p>}
          {data?.errors.map((e) => (
            <p key={e} className="text-red-700">
              {e}
            </p>
          ))}
        </div>
      )}
      {data && data.worktrees.length === 0 && (
        <p className="px-5 py-4 text-[13px] text-muted-foreground">Nessun worktree.</p>
      )}
      {data && data.worktrees.length > 0 && (
        <ul>
          {data.worktrees.map((worktree) => (
            <li
              key={worktree.path}
              className="flex flex-wrap items-center gap-3 border-t border-zinc-100 px-5 py-3 first:border-t-0"
            >
              {worktree.job_id !== null ? (
                <Link
                  href={`/jobs/${worktree.job_id}`}
                  className="min-w-[80px] font-mono text-[13px] font-medium text-indigo-700 hover:underline"
                >
                  {worktree.name}
                </Link>
              ) : (
                <span className="min-w-[80px] font-mono text-[13px] font-medium">{worktree.name}</span>
              )}
              <StatusChip tone={STATE_TONE[worktree.state]}>{STATE_LABEL[worktree.state]}</StatusChip>
              <span className="min-w-[200px] flex-1 truncate font-mono text-xs text-muted-foreground" title={worktree.path}>
                {details(worktree)}
              </span>
              <Button
                variant="ghost"
                size="icon"
                aria-label={`Rimuovi ${worktree.name}`}
                disabled={worktree.state === "active" || busy}
                onClick={() => remove(worktree)}
                className={worktree.state === "orphan" ? "text-red-700" : undefined}
              >
                <Trash2 aria-hidden="true" />
              </Button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
