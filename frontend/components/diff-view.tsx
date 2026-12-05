import { parseDiff, type DiffLineKind } from "@/lib/diff";
import { cn } from "@/lib/utils";

const ROW: Record<DiffLineKind, string> = {
  hunk: "bg-blue-50 text-blue-700",
  add: "bg-green-50 text-green-900",
  del: "bg-red-50 text-red-900",
  ctx: "",
};

const NUMBER: Record<DiffLineKind, string> = {
  hunk: "text-blue-700",
  add: "text-green-700",
  del: "text-red-700",
  ctx: "text-zinc-400",
};

/** One card per file, with line numbers; the text is plain (agent output). */
export function DiffView({ diff, truncated }: { diff: string; truncated: boolean }) {
  const files = parseDiff(diff);
  if (files.length === 0) {
    return <p className="rounded-xl border bg-card p-5 text-[13px] text-muted-foreground">Nessuna modifica.</p>;
  }
  return (
    <div className="space-y-3">
      {files.map((file) => (
        <section key={file.path} aria-label={file.path} className="overflow-hidden rounded-xl border bg-card">
          <header className="flex items-center justify-between gap-2 border-b bg-zinc-50 px-4 py-2.5">
            <span className="truncate font-mono text-xs font-medium">{file.path}</span>
            <span className="shrink-0 font-mono text-xs">
              <span className="text-green-700">+{file.added}</span>{" "}
              <span className="text-red-700">−{file.removed}</span>
            </span>
          </header>
          <div className="max-h-[32rem] overflow-auto font-mono text-xs leading-5">
            {file.lines.map((line, index) => (
              <div key={index} className={cn("flex min-w-max", ROW[line.kind])}>
                <span className={cn("w-11 shrink-0 select-none pr-3 text-right", NUMBER[line.kind])}>
                  {line.kind === "del" ? line.oldNo : line.newNo ?? ""}
                </span>
                <span className="w-4 shrink-0 select-none">
                  {line.kind === "add" ? "+" : line.kind === "del" ? "-" : ""}
                </span>
                <span className="whitespace-pre pr-4">{line.text || " "}</span>
              </div>
            ))}
          </div>
        </section>
      ))}
      {truncated && <p className="text-xs text-muted-foreground">Diff troncato: il resto è nel worktree.</p>}
    </div>
  );
}
