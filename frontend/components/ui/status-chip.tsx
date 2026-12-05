import type { Tone } from "@/lib/tone";
import { cn } from "@/lib/utils";

const CHIP: Record<Tone, string> = {
  red: "bg-red-50 text-red-700",
  amber: "bg-amber-50 text-amber-700",
  blue: "bg-blue-50 text-blue-700",
  green: "bg-green-50 text-green-700",
  gray: "bg-zinc-100 text-zinc-700",
};

const DOT: Record<Tone, string> = {
  red: "bg-red-600",
  amber: "bg-amber-600",
  blue: "bg-blue-600",
  green: "bg-green-600",
  gray: "bg-zinc-500",
};

export function ToneDot({ tone, live = false, className }: { tone: Tone; live?: boolean; className?: string }) {
  return (
    <span
      aria-hidden="true"
      className={cn("inline-block size-2 shrink-0 rounded-full", DOT[tone], live && "animate-soft-pulse", className)}
    />
  );
}

/** Rounded status label; `live` adds a pulsing dot for things happening right now. */
export function StatusChip({
  tone,
  live = false,
  className,
  children,
}: {
  tone: Tone;
  live?: boolean;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-2.5 py-0.5 text-xs font-medium",
        CHIP[tone],
        className,
      )}
    >
      {live && <ToneDot tone={tone} live className="size-1.5" />}
      {children}
    </span>
  );
}
