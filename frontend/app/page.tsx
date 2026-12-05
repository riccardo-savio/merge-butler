"use client";

import { CircleAlert } from "lucide-react";
import useSWR from "swr";

import { ActivityFeed } from "@/components/activity-feed";
import { LOOP_LABEL } from "@/components/app-sidebar";
import { BoardView } from "@/components/board";
import { DriverOutcomes } from "@/components/driver-outcomes";
import { swrFetcher } from "@/lib/api";
import { activityFeed } from "@/lib/activity";
import type { AppEvent, PollerStatus } from "@/lib/types";
import { useOverview } from "@/lib/use-overview";

/** Loops whose last run failed: the board may be stale until they recover. */
function PollerAlert() {
  const { data } = useSWR<PollerStatus>("/api/poller/status", swrFetcher, { refreshInterval: 5_000 });
  const failing = data?.loops.filter((loop) => loop.last_error) ?? [];
  if (failing.length === 0) return null;
  return (
    <div role="alert" className="flex gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-red-900">
      <CircleAlert className="mt-0.5 size-4 shrink-0 text-red-700" aria-hidden="true" />
      <div className="space-y-0.5">
        <p className="font-semibold">Aggiornamento non riuscito: i dati potrebbero non essere aggiornati.</p>
        {failing.map((loop) => (
          <p key={loop.name} className="text-[13px]">
            {LOOP_LABEL[loop.name] ?? loop.name}: {loop.last_error}
          </p>
        ))}
      </div>
    </div>
  );
}

function summary(mrCount: number, branchCount: number, attention: number): string {
  const parts = [`${mrCount} merge request aperte`];
  if (branchCount > 0) parts.push(`${branchCount} branch con la pipeline rossa`);
  const head = parts.join(" e ");
  if (attention === 0) return `${head}. Niente aspetta te.`;
  return `${head}. ${attention === 1 ? "1 cosa aspetta" : `${attention} cose aspettano`} te.`;
}

export default function OverviewPage() {
  const { board, jobs, mrs, error } = useOverview();
  const events = useSWR<AppEvent[]>("/api/events?limit=40", swrFetcher, { refreshInterval: 15_000 });
  const branchCount = board
    ? Object.values(board.columns).flat().filter((card) => card.key.startsWith("branch-")).length
    : 0;

  return (
    <div className="flex flex-col gap-6">
      <div className="space-y-1">
        <h1 className="text-2xl font-semibold tracking-tight">Panoramica</h1>
        <p className="text-zinc-600">
          {board && mrs ? summary(mrs.length, branchCount, board.attention) : "Caricamento…"}
        </p>
      </div>
      <PollerAlert />
      {error && <p className="text-[13px] text-red-700">{error.message}</p>}
      {board && <BoardView board={board} />}
      <DriverOutcomes />
      <ActivityFeed items={activityFeed(events.data ?? [], jobs)} />
    </div>
  );
}
