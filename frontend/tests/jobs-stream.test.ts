import { describe, expect, it } from "vitest";

import { driverOutcomeCounts, streamItems } from "@/lib/jobs";
import type { JobStreamEvent } from "@/lib/types";

import { job } from "./factories";

// Lines trimmed from backend/tests/fixtures/pi/success.jsonl and error.jsonl.
const CALL = { type: "toolCall", id: "c1", name: "read", arguments: { path: "src/app.py" } };
const ASSISTANT = {
  role: "assistant",
  content: [{ type: "text", text: "Let me read the file." }, CALL],
  model: "qwen3-coder",
  stopReason: "toolUse",
};

function piEvent(id: number, type: string, payload: Record<string, unknown>): JobStreamEvent {
  return { id, ts: "2026-11-04T09:00:00Z", type, payload: { type, ...payload } };
}

describe("streamItems (Pi)", () => {
  it("shows the session id as a note", () => {
    const items = streamItems(
      piEvent(1, "session", { version: 3, id: "0198f3a2-7c1e-7a55-9c0d-5b6f1a2e4d10", cwd: "/work/tree" }),
    );
    expect(items).toMatchObject([{ kind: "note", title: "sessione 0198f3a2-7c1e-7a55-9c0d-5b6f1a2e4d10" }]);
  });

  it("turns an assistant message into text and tool items", () => {
    const items = streamItems(piEvent(4, "message_end", { message: ASSISTANT }));
    expect(items).toHaveLength(2);
    expect(items[0]).toMatchObject({ kind: "text", title: "Let me read the file." });
    expect(items[1]).toMatchObject({ kind: "tool", chip: "read", title: "src/app.py" });
  });

  it("does not show a tool call twice or the echoed tool result message", () => {
    expect(streamItems(piEvent(5, "tool_execution_start", { toolCallId: "c1", toolName: "read", args: {} }))).toEqual([]);
    const echoed = { role: "toolResult", toolCallId: "c1", content: [{ type: "text", text: "x" }], isError: false };
    expect(streamItems(piEvent(6, "message_end", { message: echoed }))).toEqual([]);
    expect(streamItems(piEvent(7, "turn_end", { message: ASSISTANT }))).toEqual([]);
  });

  it("shows a tool result and flags a refused call as blocked", () => {
    const ok = streamItems(
      piEvent(8, "tool_execution_end", {
        toolCallId: "c1",
        toolName: "read",
        result: { content: [{ type: "text", text: "def f(): pass" }] },
        isError: false,
      }),
    );
    expect(ok[0]).toMatchObject({ kind: "tool_result", chip: null, title: "risultato", body: "def f(): pass", error: false });

    const blocked = streamItems(
      piEvent(9, "tool_execution_end", {
        toolCallId: "c2",
        toolName: "bash",
        result: { content: [{ type: "text", text: "git push è vietato" }] },
        isError: true,
      }),
    );
    expect(blocked[0]).toMatchObject({ kind: "tool_result", chip: "bloccato", title: "git push è vietato", error: true });
  });

  it("closes the session with the last stop reason, flagging errors", () => {
    const done = streamItems(
      piEvent(10, "agent_end", {
        messages: [
          { role: "user", content: "fix" },
          ASSISTANT,
          { role: "assistant", content: [{ type: "text", text: "Fixed the failing test." }], stopReason: "stop" },
        ],
      }),
    );
    expect(done[0]).toMatchObject({
      kind: "result",
      title: "fine sessione: stop · 2 turni",
      body: "Fixed the failing test.",
      error: false,
    });

    const failed = streamItems(
      piEvent(11, "agent_end", {
        messages: [
          { role: "user", content: "fix" },
          { role: "assistant", content: [], stopReason: "error", errorMessage: "401 Unauthorized: invalid API key" },
        ],
      }),
    );
    expect(failed[0]).toMatchObject({ kind: "result", title: "fine sessione: error · 1 turni", error: true });
  });

  it("surfaces the error message of a failed assistant message", () => {
    const items = streamItems(
      piEvent(12, "message_end", {
        message: { role: "assistant", content: [], stopReason: "error", errorMessage: "401 Unauthorized: invalid API key" },
      }),
    );
    expect(items).toMatchObject([{ kind: "note", title: "401 Unauthorized: invalid API key", error: true }]);
  });

  it("keeps the Claude session start untouched", () => {
    const items = streamItems({
      id: 1,
      ts: "t",
      type: "system:init",
      payload: { session_id: "abc", model: "opus" },
    });
    expect(items).toMatchObject([{ kind: "note", title: "sessione abc · opus" }]);
  });
});

describe("driverOutcomeCounts", () => {
  it("counts published, waiting, needs-human and failed sessions", () => {
    const counts = driverOutcomeCounts([
      job({ id: 1, status: "pushed", pushed_at: "2026-11-04T09:00:00Z" }),
      job({ id: 2, status: "waiting_approval" }),
      job({ id: 3, status: "needs_human" }),
      job({ id: 4, status: "needs_human" }),
      job({ id: 5, status: "failed" }),
    ]);
    expect(counts).toEqual([
      { label: "Pubblicati", count: 1 },
      { label: "Da approvare", count: 1 },
      { label: "Serve un umano", count: 2 },
      { label: "Falliti", count: 1 },
    ]);
  });
});
