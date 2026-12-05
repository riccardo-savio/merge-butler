"use client";

import { ChevronDown, ChevronUp, Copy, ExternalLink, RotateCcw, X } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Segmented } from "@/components/ui/segmented";
import { StatusChip } from "@/components/ui/status-chip";
import { Switch } from "@/components/ui/switch";
import { blankToNull, REPO_STATUS_LABEL, REPO_STATUS_TONE, updateRepo } from "@/lib/repos";
import type { AutonomyLevel, Repo, RepoUpdate } from "@/lib/types";
import { cn } from "@/lib/utils";

const AUTONOMY: readonly { value: AutonomyLevel; label: string }[] = [
  { value: "observe", label: "Osserva" },
  { value: "propose", label: "Proponi" },
  { value: "push", label: "Push" },
  { value: "full", label: "Completa" },
];

const AUTONOMY_LABEL = Object.fromEntries(AUTONOMY.map((a) => [a.value, a.label])) as Record<AutonomyLevel, string>;

/** Text input that PATCHes on blur/Enter, only when the value changed. */
function CommitInput({
  id,
  value,
  placeholder,
  onCommit,
}: {
  id?: string;
  value: string;
  placeholder?: string;
  onCommit: (value: string) => Promise<void>;
}) {
  const [draft, setDraft] = useState(value);
  const [lastValue, setLastValue] = useState(value);
  if (value !== lastValue) {
    // Server value changed (e.g. after a rescan): resync the draft.
    setLastValue(value);
    setDraft(value);
  }
  const commit = async () => {
    if (draft.trim() === value.trim()) return;
    try {
      await onCommit(draft);
    } catch {
      setDraft(value);
    }
  };
  return (
    <Input
      id={id}
      value={draft}
      placeholder={placeholder}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => {
        if (e.key === "Enter") e.currentTarget.blur();
        if (e.key === "Escape") setDraft(value);
      }}
      className="font-mono text-xs"
    />
  );
}

/** Chips for a list of paths; Enter or comma adds, × removes. */
function TagInput({
  id,
  values,
  placeholder,
  onChange,
}: {
  id: string;
  values: string[];
  placeholder: string;
  onChange: (values: string[]) => void;
}) {
  const [draft, setDraft] = useState("");
  const add = () => {
    const value = draft.trim().replace(/,$/, "");
    setDraft("");
    if (value && !values.includes(value)) onChange([...values, value]);
  };
  return (
    <div className="flex min-h-9 flex-wrap items-center gap-1.5 rounded-lg border bg-card px-1.5 py-1 focus-within:ring-2 focus-within:ring-ring">
      {values.map((value) => (
        <span key={value} className="inline-flex items-center gap-1 rounded-full bg-zinc-100 py-0.5 pl-2.5 pr-1 font-mono text-[11px]">
          {value}
          <button
            type="button"
            aria-label={`Rimuovi ${value}`}
            className="rounded-full p-0.5 text-zinc-600 hover:bg-zinc-200 hover:text-foreground"
            onClick={() => onChange(values.filter((v) => v !== value))}
          >
            <X className="size-3" aria-hidden="true" />
          </button>
        </span>
      ))}
      <input
        id={id}
        value={draft}
        placeholder={values.length === 0 ? placeholder : "aggiungi…"}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={add}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === ",") {
            e.preventDefault();
            add();
          }
        }}
        className="h-7 min-w-[8rem] flex-1 bg-transparent px-1 font-mono text-xs placeholder:font-sans placeholder:text-muted-foreground focus:outline-none"
      />
    </div>
  );
}

function CopyCommand({ command }: { command: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="flex items-center gap-2 rounded-lg bg-zinc-100 py-1.5 pl-2.5 pr-1.5">
      <code className="min-w-0 flex-1 truncate font-mono text-xs" title={command}>
        {command}
      </code>
      <Button
        variant="outline"
        size="sm"
        onClick={() => void navigator.clipboard?.writeText(command).then(() => setCopied(true))}
      >
        <Copy aria-hidden="true" />
        {copied ? "Copiato" : "Copia"}
      </Button>
    </div>
  );
}

/** PATCH a repo, surface the error, rethrow so inputs can roll back. */
function useRepoSave(repo: Repo, onChanged: () => void) {
  const [error, setError] = useState<string | null>(null);
  const save = async (changes: RepoUpdate) => {
    setError(null);
    try {
      await updateRepo(repo.id, changes);
      onChanged();
    } catch (err) {
      setError((err as Error).message);
      throw err;
    }
  };
  const saveQuietly = (changes: RepoUpdate) => void save(changes).catch(() => undefined);
  return { error, save, saveQuietly };
}

const PROBLEM_TEXT: Partial<Record<Repo["status"], string>> = {
  unmapped: "Nessun clone in REPO_ROOTS: l'agente non può intervenire sulle sue MR. Clonalo e riscansiona, oppure indica il percorso.",
  missing: "Il clone non è più nel percorso registrato. Indica quello nuovo o riscansiona.",
  unresolved: "Il remote di questo clone non corrisponde a nessun progetto GitLab visibile al tuo token.",
};

function ProblemCard({ repo, onChanged }: { repo: Repo; onChanged: () => void }) {
  const { error, save, saveQuietly } = useRepoSave(repo, onChanged);
  const inputId = `problem-path-${repo.id}`;
  return (
    <article className="flex flex-col gap-2.5 rounded-xl border bg-card p-4">
      <div className="flex items-center justify-between gap-2">
        <span className="truncate font-mono text-[13px] font-medium">
          {repo.status === "unresolved" ? repo.local_path : repo.path_with_namespace}
        </span>
        <StatusChip tone={REPO_STATUS_TONE[repo.status]}>{REPO_STATUS_LABEL[repo.status]}</StatusChip>
      </div>
      <p className="text-[13px] text-zinc-600">{PROBLEM_TEXT[repo.status]}</p>
      {repo.last_scan_error && <p className="text-xs text-red-700">{repo.last_scan_error}</p>}
      {repo.clone_command && <CopyCommand command={repo.clone_command} />}
      {repo.status === "unresolved" ? (
        <div>
          <Button variant="outline" size="sm" onClick={() => saveQuietly({ enabled: false })}>
            Disattiva
          </Button>
        </div>
      ) : (
        <div className="space-y-1">
          <label htmlFor={inputId} className="text-xs font-medium">
            Percorso locale
          </label>
          <CommitInput
            id={inputId}
            value={repo.local_path ?? ""}
            placeholder="~/projects/…"
            onCommit={(v) => save({ local_path: blankToNull(v) })}
          />
        </div>
      )}
      {error && <p className="text-xs text-red-700">{error}</p>}
    </article>
  );
}

/** Repos the agent cannot work on yet, each with the way to fix it. */
export function RepoProblems({ repos, onChanged }: { repos: Repo[]; onChanged: () => void }) {
  const problems = repos.filter((repo) => repo.enabled && repo.status in PROBLEM_TEXT);
  if (problems.length === 0) return null;
  return (
    <section aria-labelledby="problems" className="flex flex-col gap-2.5">
      <h2 id="problems" className="flex items-center gap-2 text-[13px] font-semibold">
        <span aria-hidden="true" className="size-2 rounded-full bg-amber-600" />
        Da sistemare
        <span className="font-medium text-muted-foreground">{problems.length}</span>
      </h2>
      <div className="grid gap-3 [grid-template-columns:repeat(auto-fit,minmax(320px,1fr))]">
        {problems.map((repo) => (
          <ProblemCard key={repo.id} repo={repo} onChanged={onChanged} />
        ))}
      </div>
    </section>
  );
}

function commandSource(own: string | null, detected: string | null): string {
  if (own) return "personalizzato";
  return detected ? "rilevato" : "nessuno";
}

function RepoRow({ repo, onChanged }: { repo: Repo; onChanged: () => void }) {
  const [open, setOpen] = useState(false);
  const { error, save, saveQuietly } = useRepoSave(repo, onChanged);
  const name = repo.path_with_namespace.split("/").at(-1) ?? repo.path_with_namespace;
  const field = (key: string) => `repo-${repo.id}-${key}`;

  return (
    <li className="border-t border-zinc-100 px-5 py-3.5 first:border-t-0">
      <div className="grid items-center gap-x-5 gap-y-3 xl:grid-cols-[minmax(0,1.4fr)_auto_minmax(0,1.2fr)_auto_40px]">
        <div className="flex min-w-0 flex-col gap-0.5">
          <a
            href={repo.web_url}
            target="_blank"
            rel="noreferrer"
            className={cn(
              "group flex items-center gap-1 truncate font-mono text-[13px] font-medium hover:underline",
              repo.enabled ? "text-foreground" : "text-muted-foreground",
            )}
          >
            {repo.path_with_namespace}
            <ExternalLink className="size-3 shrink-0 opacity-0 group-hover:opacity-60" aria-hidden="true" />
          </a>
          <span className="flex items-center gap-2 truncate font-mono text-xs text-muted-foreground">
            {repo.local_path ?? "nessun clone locale"}
            {repo.status !== "ok" && (
              <StatusChip tone={REPO_STATUS_TONE[repo.status]} className="font-sans">
                {REPO_STATUS_LABEL[repo.status]}
              </StatusChip>
            )}
          </span>
        </div>
        <Segmented
          label={`Autonomia di ${name}`}
          value={repo.autonomy_level ?? repo.effective_autonomy}
          options={AUTONOMY}
          onChange={(level) => saveQuietly({ autonomy_level: level })}
          disabled={!repo.enabled}
        />
        <div className="flex min-w-0 flex-col gap-0.5 text-xs">
          {repo.effective_test_command ? (
            <>
              <span className="truncate font-mono">{repo.effective_test_command}</span>
              <span className="truncate text-muted-foreground">
                test {commandSource(repo.test_command, repo.detected_test_command)}
                {repo.effective_lint_command && (
                  <>
                    {" · lint "}
                    <span className="font-mono">{repo.effective_lint_command}</span>
                  </>
                )}
              </span>
            </>
          ) : (
            <span className="text-muted-foreground">
              Nessun comando di test: impostalo dalle impostazioni se il repo ne ha uno.
            </span>
          )}
        </div>
        <Switch
          checked={repo.enabled}
          onCheckedChange={(enabled) => saveQuietly({ enabled })}
          aria-label={`${name} attivo`}
        />
        <Button
          variant="ghost"
          size="icon"
          aria-label={`Altre impostazioni di ${name}`}
          aria-expanded={open}
          onClick={() => setOpen(!open)}
        >
          {open ? <ChevronUp aria-hidden="true" /> : <ChevronDown aria-hidden="true" />}
        </Button>
      </div>
      {error && <p className="mt-2 text-xs text-red-700">{error}</p>}
      {open && (
        <div className="mt-3.5 grid gap-4 rounded-[10px] border border-zinc-100 bg-zinc-50 p-4 [grid-template-columns:repeat(auto-fit,minmax(240px,1fr))]">
          <div className="space-y-1.5">
            <label htmlFor={field("path")} className="text-xs font-medium">
              Percorso locale
            </label>
            <div className="flex items-center gap-1">
              <CommitInput
                id={field("path")}
                value={repo.local_path ?? ""}
                placeholder="nessun clone locale"
                onCommit={(v) => save({ local_path: blankToNull(v) })}
              />
              {repo.local_path_manual && (
                <Button
                  variant="ghost"
                  size="icon"
                  title="Torna al percorso rilevato dalla scansione"
                  aria-label="Torna al percorso rilevato dalla scansione"
                  onClick={() => saveQuietly({ local_path: null })}
                >
                  <RotateCcw aria-hidden="true" />
                </Button>
              )}
            </div>
            <p className="text-xs text-muted-foreground">
              {repo.local_path_manual ? "Impostato a mano." : "Rilevato dalla scansione."}
            </p>
          </div>
          <div className="space-y-1.5">
            <label htmlFor={field("test")} className="text-xs font-medium">
              Comando di test
            </label>
            <CommitInput
              id={field("test")}
              value={repo.test_command ?? ""}
              placeholder={repo.detected_test_command ?? "nessuno"}
              onCommit={(v) => save({ test_command: blankToNull(v) })}
            />
            <p className="text-xs text-muted-foreground">Vuoto: usa quello rilevato.</p>
          </div>
          <div className="space-y-1.5">
            <label htmlFor={field("lint")} className="text-xs font-medium">
              Comando di lint
            </label>
            <CommitInput
              id={field("lint")}
              value={repo.lint_command ?? ""}
              placeholder={repo.detected_lint_command ?? "nessuno"}
              onCommit={(v) => save({ lint_command: blankToNull(v) })}
            />
            <p className="text-xs text-muted-foreground">Vuoto: usa quello rilevato.</p>
          </div>
          <div className="space-y-1.5">
            <label htmlFor={field("denied")} className="text-xs font-medium">
              Path vietati
            </label>
            <TagInput
              id={field("denied")}
              values={repo.denied_paths}
              placeholder="es. migrations/, secrets/*"
              onChange={(paths) => saveQuietly({ denied_paths: paths })}
            />
            <p className="text-xs text-muted-foreground">L'agente non può modificarli.</p>
          </div>
          <div className="flex items-start gap-2.5">
            <Switch
              checked={repo.skip_git_hooks}
              onCheckedChange={(skip) => saveQuietly({ skip_git_hooks: skip })}
              aria-labelledby={field("hooks")}
            />
            <span className="space-y-0.5 text-xs">
              <span id={field("hooks")} className="block font-medium">
                Salta gli hook git locali
              </span>
              <span className="block text-muted-foreground">
                Per repo i cui hook falliscono su problemi già presenti. Policy, test e CI restano attivi.
              </span>
            </span>
          </div>
          <div className="space-y-1.5 text-xs">
            <span className="block font-medium">Autonomia</span>
            {repo.autonomy_level ? (
              <Button variant="outline" size="sm" onClick={() => saveQuietly({ autonomy_level: null })}>
                Usa il default
              </Button>
            ) : (
              <span className="block text-muted-foreground">
                Default della configurazione: {AUTONOMY_LABEL[repo.effective_autonomy]}.
              </span>
            )}
          </div>
        </div>
      )}
    </li>
  );
}

/** Every known repo with its settings; a search box narrows the list. */
export function RepoList({ repos, onChanged }: { repos: Repo[]; onChanged: () => void }) {
  const [query, setQuery] = useState("");
  const shown = repos.filter((repo) => {
    const q = query.trim().toLowerCase();
    return !q || repo.path_with_namespace.toLowerCase().includes(q) || (repo.local_path ?? "").toLowerCase().includes(q);
  });
  return (
    <section aria-labelledby="all-repos" className="overflow-hidden rounded-xl border bg-card">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b px-5 py-3.5">
        <h2 id="all-repos" className="text-[13px] font-semibold">
          Tutti i repo
        </h2>
        <label className="w-64 max-w-full">
          <span className="sr-only">Cerca un repo</span>
          <Input type="search" placeholder="Cerca un repo…" value={query} onChange={(e) => setQuery(e.target.value)} />
        </label>
      </div>
      {shown.length === 0 ? (
        <p className="px-5 py-6 text-[13px] text-muted-foreground">
          {repos.length === 0 ? "Nessun repo ancora: lancia una scansione." : "Nessun repo corrisponde alla ricerca."}
        </p>
      ) : (
        <ul>
          {shown.map((repo) => (
            <RepoRow key={repo.id} repo={repo} onChanged={onChanged} />
          ))}
        </ul>
      )}
    </section>
  );
}
