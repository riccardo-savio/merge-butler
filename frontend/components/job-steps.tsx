import { Check, X } from "lucide-react";

import type { JobStep, StepState } from "@/lib/jobs";
import { cn } from "@/lib/utils";

const MARK: Record<StepState, string> = {
  done: "bg-green-600 text-white",
  current: "border-2 border-amber-600 bg-amber-50 text-amber-700",
  error: "bg-red-600 text-white",
  todo: "border-2 border-zinc-300 text-muted-foreground",
  skipped: "border-2 border-dashed border-zinc-300 text-muted-foreground",
};

const HINT: Record<StepState, string> = {
  done: "text-muted-foreground",
  current: "text-amber-700",
  error: "text-red-700",
  todo: "text-muted-foreground",
  skipped: "text-muted-foreground",
};

/** Trigger → session → verify → approve → push, with where the job is now. */
export function JobSteps({ steps }: { steps: JobStep[] }) {
  return (
    <ol aria-label="Avanzamento" className="flex flex-wrap gap-x-2 gap-y-3 rounded-xl border bg-card px-5 py-4">
      {steps.map((step, index) => (
        <li
          key={step.key}
          aria-current={step.state === "current" ? "step" : undefined}
          className="flex min-w-[150px] flex-1 items-center gap-2.5"
        >
          <span
            className={cn(
              "flex size-7 shrink-0 items-center justify-center rounded-full text-xs font-semibold",
              MARK[step.state],
            )}
          >
            {step.state === "done" ? (
              <Check className="size-3.5" aria-label="fatto" />
            ) : step.state === "error" ? (
              <X className="size-3.5" aria-label="fermo" />
            ) : (
              index + 1
            )}
          </span>
          <span className="flex flex-col">
            <span className={cn(step.state === "current" ? "font-semibold" : "font-medium", step.state === "todo" && "text-zinc-600")}>
              {step.label}
            </span>
            {step.hint && <span className={cn("text-xs", HINT[step.state])}>{step.hint}</span>}
          </span>
        </li>
      ))}
    </ol>
  );
}
