import { ArrowUp, Check, CircleX, MessageSquare, OctagonX, Play, RotateCw, Shield } from "lucide-react";
import Link from "next/link";

import type { ActivityIcon, ActivityItem } from "@/lib/activity";
import { timeAgo } from "@/lib/format";
import type { Tone } from "@/lib/tone";
import { cn } from "@/lib/utils";

const ICON: Record<ActivityIcon, typeof Play> = {
  play: Play,
  fail: CircleX,
  shield: Shield,
  retry: RotateCw,
  check: Check,
  push: ArrowUp,
  message: MessageSquare,
  stop: OctagonX,
};

const BUBBLE: Record<Tone, string> = {
  red: "bg-red-50 text-red-700",
  amber: "bg-amber-50 text-amber-700",
  blue: "bg-blue-50 text-blue-700",
  green: "bg-green-50 text-green-700",
  gray: "bg-zinc-100 text-zinc-700",
};

export function ActivityFeed({ items }: { items: ActivityItem[] }) {
  return (
    <section aria-labelledby="activity" className="rounded-xl border bg-card py-2">
      <h2 id="activity" className="px-4 pb-1 pt-2 text-[13px] font-semibold">
        Attività recente
      </h2>
      {items.length === 0 ? (
        <p className="px-4 py-3 text-[13px] text-muted-foreground">Ancora niente: il poller non ha trovato eventi.</p>
      ) : (
        <ul>
          {items.map((item, index) => {
            const Icon = ICON[item.icon];
            const body = (
              <>
                <span className={cn("flex size-7 shrink-0 items-center justify-center rounded-full", BUBBLE[item.tone])}>
                  <Icon className="size-3.5" aria-hidden="true" />
                </span>
                <span className="min-w-0 flex-1">
                  {item.text} <span className="font-mono text-xs text-muted-foreground">{item.target}</span>
                </span>
                <span className="whitespace-nowrap text-xs text-muted-foreground">{timeAgo(item.at)}</span>
              </>
            );
            const row = "flex items-center gap-3 px-4 py-2.5";
            return (
              <li key={item.key} className={cn(index > 0 && "border-t border-zinc-100")}>
                {item.jobId !== null ? (
                  <Link href={`/jobs/${item.jobId}`} className={cn(row, "hover:bg-zinc-50")}>
                    {body}
                  </Link>
                ) : (
                  <div className={row}>{body}</div>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
