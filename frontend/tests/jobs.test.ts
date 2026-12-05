import { describe, expect, it } from "vitest";

import {
  canPublishThread,
  isActiveJob,
  jobRefreshMs,
  jobStatusLabel,
  jobSteps,
  jobTarget,
  lastToolCall,
  streamItems,
} from "@/lib/jobs";
import type { JobInspection, JobStreamEvent } from "@/lib/types";

import { job } from "./factories";

function ev(id: number, type: string, payload: Record<string, unknown>): JobStreamEvent {
  return { id, ts: "2026-10-29T10:00:00Z", type, payload };
}

const INSPECTION: JobInspection = {
  head: "a",
  commits: [],
  diff_lines: 6,
  files_changed: 1,
  paths: [],
  dirty: [],
  warnings: [],
};

function steps(overrides: Parameters<typeof job>[0] & { inspection?: JobInspection | null; effective_autonomy?: "propose" | "push" }) {
  const { inspection = null, effective_autonomy = "propose", ...rest } = overrides;
  const now = new Date("2026-10-30T10:05:00Z");
  return jobSteps({ ...job({ started_at: "2026-10-30T10:00:00Z", ...rest }), inspection, effective_autonomy }, now).map(
    (step) => `${step.key}:${step.state}:${step.hint}`,
  );
}

describe("jobSteps", () => {
  it("tracks a session up to the approval", () => {
    expect(steps({ status: "running" })).toEqual([
      "trigger:done:da correggere",
      "session:current:in corso · 5m 0s",
      "verify:todo:",
      "approve:todo:",
      "push:todo:su GitLab",
    ]);
    expect(steps({ status: "waiting_approval", ended_at: "2026-10-30T10:03:12Z", num_turns: 18 })).toEqual([
      "trigger:done:da correggere",
      "session:done:3m 12s · 18 turni",
      "verify:done:controlli ok",
      "approve:current:aspetta te",
      "push:todo:su GitLab",
    ]);
  });

  it("skips the approval for automatic pushes and shows where a job stopped", () => {
    const pushed = steps({
      status: "pushed",
      effective_autonomy: "push",
      ended_at: "2026-10-30T10:03:00Z",
      pushed_at: "2026-10-30T10:04:00Z",
      pushed_commits: ["a", "b"],
    });
    expect(pushed.slice(3)).toEqual(["approve:skipped:automatica", "push:done:2 commit"]);
    expect(steps({ status: "needs_human", inspection: INSPECTION, ended_at: "2026-10-30T10:02:00Z" })[2]).toBe(
      "verify:error:serve un umano",
    );
    expect(steps({ status: "failed", kinds: ["review_threads"] }).slice(0, 2)).toEqual([
      "trigger:done:rilevato",
      "session:error:fallito",
    ]);
  });
});

describe("lastToolCall", () => {
  it("returns the latest tool call of the stream", () => {
    const call = (id: number, command: string) =>
      ev(id, "assistant", { message: { content: [{ type: "tool_use", name: "Bash", input: { command } }] } });
    expect(lastToolCall([call(1, "ls"), ev(2, "orchestrator", { message: "x" }), call(3, "pytest")])).toMatchObject({
      chip: "Bash",
      title: "pytest",
    });
    expect(lastToolCall([])).toBeNull();
  });
});

describe("jobs helpers", () => {
  it("knows which jobs are still active", () => {
    expect(isActiveJob("queued")).toBe(true);
    expect(isActiveJob("running")).toBe(true);
    expect(isActiveJob("waiting_approval")).toBe(false);
    expect(isActiveJob("failed")).toBe(false);
  });

  it("polls the job page fast while running, slowly while held, never once closed", () => {
    expect(jobRefreshMs("running")).toBe(2_000);
    expect(jobRefreshMs("verifying")).toBe(2_000);
    expect(jobRefreshMs("waiting_approval")).toBe(15_000);
    expect(jobRefreshMs("needs_human")).toBe(15_000);
    expect(jobRefreshMs("pushed")).toBe(0);
    expect(jobRefreshMs("superseded")).toBe(0);
  });

  it("formats the target", () => {
    expect(jobTarget({ project_path: "team/app", mr_iid: 7, ref: "feat/x" })).toBe("team/app!7");
    expect(jobTarget({ project_path: "team/app", mr_iid: null, ref: "feat/x" })).toBe(
      "team/app@feat/x",
    );
  });

  it("labels job statuses received as plain strings", () => {
    expect(jobStatusLabel("needs_human")).toBe("serve un umano");
    expect(jobStatusLabel("something_new")).toBe("something_new");
  });
});

describe("streamItems", () => {
  it("renders orchestrator notes with the prompt as body", () => {
    const [item] = streamItems(ev(1, "orchestrator", { message: "sessione avviata", prompt: "P" }));
    expect(item).toMatchObject({ kind: "note", title: "sessione avviata", body: "P" });
  });

  it("splits assistant messages into text and tool calls", () => {
    const items = streamItems(
      ev(2, "assistant", {
        message: {
          content: [
            { type: "text", text: " Guardo il log. " },
            { type: "tool_use", name: "Bash", input: { command: "uv run pytest\n-q" } },
            { type: "thinking", thinking: "..." },
          ],
        },
      }),
    );
    expect(items.map((i) => [i.kind, i.chip, i.title])).toEqual([
      ["text", null, "Guardo il log."],
      ["tool", "Bash", "uv run pytest"],
    ]);
  });

  it("flags blocked tool results", () => {
    const [item] = streamItems(
      ev(3, "user", {
        message: {
          content: [{ type: "tool_result", is_error: true, content: [{ type: "text", text: "push vietato" }] }],
        },
      }),
    );
    expect(item).toMatchObject({ kind: "tool_result", error: true, chip: "bloccato", title: "push vietato" });
  });

  it("summarises the end of the session and the inspection", () => {
    const [result] = streamItems(
      ev(4, "result:error_max_turns", { subtype: "error_max_turns", num_turns: 60, is_error: true }),
    );
    expect(result).toMatchObject({ kind: "result", error: true, title: "fine sessione: error_max_turns · 60 turni" });
    const [inspection] = streamItems(
      ev(5, "orchestrator:inspection", { commits: [{}], diff_lines: 4, warnings: ["dirty"] }),
    );
    expect(inspection).toMatchObject({ title: "verifica: 1 commit, 4 righe", body: "dirty", error: true });
  });

  it("ignores unknown lines and keeps raw ones", () => {
    expect(streamItems(ev(6, "stream_event", {}))).toEqual([]);
    expect(streamItems(ev(7, "raw", { text: "warning" }))[0]?.title).toBe("warning");
    expect(streamItems(ev(8, "system:init", { session_id: "s", model: "m" }))[0]?.title).toBe(
      "sessione s · m",
    );
  });
});

describe("canPublishThread", () => {
  const thread = {
    id: 1,
    discussion_id: "d",
    thread_class: "answer_only" as const,
    reply_markdown: "ok",
    status: "draft" as const,
    author: "r",
    commits: [],
    published_note_id: null,
    published_at: null,
    note_url: null,
    error: null,
  };

  it("needs a draft with text", () => {
    expect(canPublishThread(thread, false)).toBe(true);
    expect(canPublishThread({ ...thread, reply_markdown: "  " }, false)).toBe(false);
    expect(canPublishThread({ ...thread, status: "published" }, false)).toBe(false);
  });

  it("waits for the push of a code change", () => {
    const code = { ...thread, thread_class: "code_change" as const };
    expect(canPublishThread(code, false)).toBe(false);
    expect(canPublishThread(code, true)).toBe(true);
    expect(canPublishThread({ ...thread, thread_class: "disagree" }, false)).toBe(true);
  });
});
