"use client";

import { ExternalLink } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { StatusChip } from "@/components/ui/status-chip";
import { apiFetch } from "@/lib/api";
import {
  canPublishThread,
  THREAD_CLASS_LABEL,
  THREAD_STATUS_LABEL,
  THREAD_STATUS_TONE,
} from "@/lib/jobs";
import type { JobThread } from "@/lib/types";
import { useAction } from "@/lib/use-action";

function initials(name: string | null): string {
  if (!name) return "?";
  const parts = name.split(/[.\s_-]+/).filter(Boolean);
  return ((parts[0]?.[0] ?? "") + (parts[1]?.[0] ?? "")).toUpperCase() || "?";
}

function ThreadReply({
  jobId,
  thread,
  pushed,
  onChange,
}: {
  jobId: number;
  thread: JobThread;
  pushed: boolean;
  onChange: () => Promise<unknown>;
}) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(thread.reply_markdown ?? "");
  const { busy, error, run: runAction } = useAction();
  const base = `/api/jobs/${jobId}/threads/${thread.id}`;
  const editorId = `reply-${thread.id}`;

  const run = (path: string, init: RequestInit) =>
    void runAction(async () => {
      await apiFetch<JobThread>(path, init);
      setEditing(false);
      await onChange();
    });

  const draft = thread.status === "draft";
  const waitsForPush = thread.thread_class === "code_change" && !pushed;
  return (
    <article className="flex flex-col gap-3 rounded-xl border bg-card p-4">
      <div className="flex flex-wrap items-center gap-2">
        <span
          aria-hidden="true"
          className="flex size-7 items-center justify-center rounded-full bg-indigo-100 text-xs font-semibold text-indigo-800"
        >
          {initials(thread.author)}
        </span>
        <span className="font-medium">{thread.author ?? "autore sconosciuto"}</span>
        <StatusChip tone={thread.thread_class === "disagree" || thread.thread_class === "needs_human" ? "red" : "gray"}>
          {THREAD_CLASS_LABEL[thread.thread_class]}
        </StatusChip>
        <StatusChip tone={THREAD_STATUS_TONE[thread.status]}>{THREAD_STATUS_LABEL[thread.status]}</StatusChip>
        <span className="font-mono text-xs text-muted-foreground">{thread.discussion_id.slice(0, 8)}</span>
        {thread.note_url && (
          <a
            href={thread.note_url}
            target="_blank"
            rel="noreferrer"
            className="ml-auto text-zinc-600 hover:text-foreground"
            aria-label="Apri la nota su GitLab"
          >
            <ExternalLink className="size-3.5" />
          </a>
        )}
      </div>
      {editing ? (
        <>
          <label htmlFor={editorId} className="sr-only">
            Risposta al thread
          </label>
          <textarea
            id={editorId}
            className="min-h-28 w-full rounded-lg border bg-card p-2.5 font-mono text-xs leading-5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
        </>
      ) : (
        // Agent output: plain text, never rendered as HTML.
        <p className="whitespace-pre-wrap break-words rounded-lg bg-zinc-100 p-3 text-[13px] leading-5">
          {thread.reply_markdown ?? "(nessuna risposta)"}
        </p>
      )}
      {thread.commits.length > 0 && (
        <p className="font-mono text-xs text-muted-foreground">
          commit {thread.commits.map((sha) => sha.slice(0, 12)).join(", ")}
        </p>
      )}
      {thread.error && <p className="text-[13px] text-red-700">{thread.error}</p>}
      {error && <p className="text-[13px] text-red-700">{error}</p>}
      {draft && (
        <div className="flex flex-wrap items-center gap-2">
          {editing ? (
            <>
              <Button
                disabled={busy || !text.trim()}
                onClick={() => run(base, { method: "PATCH", body: JSON.stringify({ reply_markdown: text }) })}
              >
                Salva
              </Button>
              <Button variant="outline" disabled={busy} onClick={() => setEditing(false)}>
                Annulla
              </Button>
            </>
          ) : (
            <>
              <Button
                disabled={busy || !canPublishThread(thread, pushed)}
                onClick={() => run(`${base}/publish`, { method: "POST" })}
              >
                Pubblica
              </Button>
              <Button
                variant="outline"
                disabled={busy}
                onClick={() => {
                  // Start from the current draft, not from an earlier (cancelled) edit.
                  setText(thread.reply_markdown ?? "");
                  setEditing(true);
                }}
              >
                Modifica
              </Button>
              <Button variant="ghost" disabled={busy} onClick={() => run(`${base}/discard`, { method: "POST" })}>
                Scarta
              </Button>
              {waitsForPush && (
                <span className="text-xs text-muted-foreground">Si pubblica dopo il push della modifica.</span>
              )}
            </>
          )}
        </div>
      )}
    </article>
  );
}

/** Replies to the review threads of a job: drafts can be edited, published or discarded. */
export function ThreadReplies({
  jobId,
  threads,
  pushed,
  onChange,
}: {
  jobId: number;
  threads: JobThread[];
  pushed: boolean;
  onChange: () => Promise<unknown>;
}) {
  return (
    <div className="flex flex-col gap-3">
      {threads.map((thread) => (
        <ThreadReply key={thread.id} jobId={jobId} thread={thread} pushed={pushed} onChange={onChange} />
      ))}
    </div>
  );
}
