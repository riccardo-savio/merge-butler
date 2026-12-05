"use client";

import { FolderGit2, LayoutDashboard, Pause, Play, RefreshCw } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import useSWR, { useSWRConfig } from "swr";

import { MaraLogo } from "@/components/mara-logo";
import { Button } from "@/components/ui/button";
import { StatusChip, ToneDot } from "@/components/ui/status-chip";
import { apiFetch, swrFetcher } from "@/lib/api";
import { timeAgo } from "@/lib/format";
import type { AgentStatus, GitLabStatus, LoopStatus, PollerStatus, Repo } from "@/lib/types";
import { useAction } from "@/lib/use-action";
import { useOverview } from "@/lib/use-overview";
import { cn } from "@/lib/utils";

export const LOOP_LABEL: Record<LoopStatus["name"], string> = {
  reconcile: "Merge request",
  todos: "Todo",
  branch_pipelines: "Pipeline branch",
  ci_triage: "Triage CI",
  planner: "Planner",
  worktree_cleanup: "Pulizia worktree",
};

function NavLink({
  href,
  icon: Icon,
  label,
  active,
  trailing,
}: {
  href: string;
  icon: typeof LayoutDashboard;
  label: string;
  active: boolean;
  trailing: React.ReactNode;
}) {
  return (
    <Link
      href={href}
      aria-current={active ? "page" : undefined}
      className={cn(
        "flex h-10 items-center gap-2.5 rounded-lg border px-2.5 text-sm transition-colors",
        active
          ? "border-border bg-card font-medium text-foreground shadow-sm"
          : "border-transparent text-zinc-700 hover:bg-zinc-200/60",
      )}
    >
      <Icon className="size-4" aria-hidden="true" />
      <span className="flex-1">{label}</span>
      {trailing}
    </Link>
  );
}

function AgentCard() {
  const agent = useSWR<AgentStatus>("/api/agent/status", swrFetcher, { refreshInterval: 5_000 });
  const { busy, error, run } = useAction();
  const data = agent.data;
  if (!data) return null;

  const toggle = () =>
    void run(() =>
      agent.mutate(
        apiFetch<AgentStatus>("/api/agent/paused", {
          method: "PUT",
          body: JSON.stringify({ paused: !data.paused }),
        }),
        { revalidate: false },
      ),
    );

  const quiet = data.quiet_now && !data.paused;
  return (
    <div
      className={cn(
        "space-y-2.5 rounded-xl border bg-card p-3.5",
        (data.paused || quiet) && "border-amber-200 bg-amber-50",
      )}
    >
      <div className="flex items-center gap-2 font-semibold">
        {data.paused || quiet ? (
          <ToneDot tone="amber" />
        ) : (
          <ToneDot tone="green" className="ring-[3px] ring-green-100" />
        )}
        {data.paused ? "Agente in pausa" : quiet ? "Quiet hours" : "Agente attivo"}
      </div>
      <p className={cn("text-[13px]", data.paused || quiet ? "text-amber-900" : "text-zinc-600")}>
        {data.paused
          ? "Gli eventi vengono registrati, ma nessuna sessione parte."
          : `${data.running_job_ids.length} di ${data.max_parallel_sessions} sessioni in corso.${
              data.quiet_hours ? ` Quiet hours ${data.quiet_hours}.` : ""
            }`}
      </p>
      <Button
        variant={data.paused ? "default" : "outline"}
        className="w-full"
        onClick={toggle}
        disabled={busy}
        title="Kill switch: gli eventi continuano a essere registrati, nessuna nuova sessione parte"
      >
        {data.paused ? <Play aria-hidden="true" /> : <Pause aria-hidden="true" />}
        {data.paused ? "Riprendi" : "Metti in pausa"}
      </Button>
      {data.unavailable_reason && (
        <p role="alert" className="text-[13px] text-amber-900">
          Agente {data.driver} non disponibile: {data.unavailable_reason}
        </p>
      )}
      {error && <p className="text-xs text-red-700">Pausa non cambiata: {error}</p>}
    </div>
  );
}

function PollerChecks() {
  const poller = useSWR<PollerStatus>("/api/poller/status", swrFetcher, { refreshInterval: 5_000 });
  const { mutate } = useSWRConfig();
  const { busy, error, run } = useAction();
  const status = poller.data;

  const checkNow = () =>
    void run(async () => {
      await poller.mutate(apiFetch<PollerStatus>("/api/poller/run", { method: "POST" }), {
        revalidate: false,
      });
      await mutate(() => true);
    });

  return (
    <div className="space-y-2">
      <h2 className="text-xs font-semibold text-zinc-600">Controlli GitLab</h2>
      {status && !status.started && (
        <p className="text-[13px] text-red-700">Poller fermo: GitLab non configurato o disattivato.</p>
      )}
      <ul className="space-y-1.5 text-[13px]">
        {status?.loops.map((loop) => (
          <li
            key={loop.name}
            className="flex items-center gap-2"
            title={loop.last_error ?? `ogni ${loop.interval_seconds}s · ${loop.runs} giri`}
          >
            <ToneDot tone={loop.last_error ? "red" : loop.running ? "blue" : "green"} live={loop.running} />
            <span className="flex-1">{LOOP_LABEL[loop.name] ?? loop.name}</span>
            <span className={cn(loop.running ? "text-blue-700" : loop.last_error ? "text-red-700" : "text-muted-foreground")}>
              {loop.running ? "in corso" : loop.last_error ? "errore" : timeAgo(loop.last_finished_at)}
            </span>
          </li>
        ))}
      </ul>
      <Button variant="ghost" className="-ml-2.5 px-2.5" onClick={checkNow} disabled={busy}>
        <RefreshCw className={cn(busy && "animate-spin")} aria-hidden="true" />
        {busy ? "Controllo…" : "Controlla ora"}
      </Button>
      {error && <p className="text-xs text-red-700">Controllo non riuscito: {error}</p>}
    </div>
  );
}

function GitLabFooter() {
  const { data, error } = useSWR<GitLabStatus>("/api/gitlab/status", swrFetcher, {
    refreshInterval: 60_000,
  });
  if (error) {
    return (
      <span className="flex items-center gap-1.5 text-red-700">
        <ToneDot tone="red" className="size-1.5" />
        Backend non raggiungibile
      </span>
    );
  }
  if (!data) return <span>Verifica GitLab…</span>;
  return (
    <>
      <a
        href={data.url}
        target="_blank"
        rel="noreferrer"
        className="flex items-center gap-1.5 text-zinc-700 hover:text-foreground"
      >
        <ToneDot tone={data.reachable ? "green" : "red"} className="size-1.5" />
        {data.url.replace(/^https?:\/\//, "")}
      </a>
      <span title={data.error ?? undefined}>
        {data.reachable
          ? `GitLab ${data.version ?? "?"}${data.user ? ` · @${data.user.username}` : ""}`
          : `GitLab non raggiungibile${data.error ? `: ${data.error}` : ""}`}
      </span>
    </>
  );
}

export function AppSidebar() {
  const pathname = usePathname();
  const { board } = useOverview();
  const repos = useSWR<Repo[]>("/api/repos", swrFetcher);
  const attention = board?.attention ?? 0;

  return (
    <aside className="flex flex-[1_1_240px] flex-col gap-6 border-r bg-zinc-100 px-4 py-5 md:max-w-[280px]">
      <Link href="/" className="flex items-center gap-2.5 text-foreground">
        <MaraLogo size={32} className="shrink-0" />
        <span className="flex flex-col">
          <span className="text-[15px] font-semibold leading-5">MaRa</span>
          <span className="text-xs text-muted-foreground">agente locale</span>
        </span>
      </Link>

      <nav aria-label="Sezioni" className="flex flex-col gap-1">
        <NavLink
          href="/"
          icon={LayoutDashboard}
          label="Panoramica"
          active={pathname === "/" || pathname.startsWith("/jobs")}
          trailing={
            attention > 0 ? (
              <StatusChip tone="red" className="px-2">
                {attention}
              </StatusChip>
            ) : null
          }
        />
        <NavLink
          href="/repos"
          icon={FolderGit2}
          label="Repo"
          active={pathname.startsWith("/repos")}
          trailing={<span className="text-xs text-muted-foreground">{repos.data?.length ?? ""}</span>}
        />
      </nav>

      <AgentCard />
      <div className="hidden md:block">
        <PollerChecks />
      </div>

      <div className="mt-auto flex flex-col gap-0.5 text-xs text-muted-foreground">
        <GitLabFooter />
      </div>
    </aside>
  );
}
