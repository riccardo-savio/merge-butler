import { describe, expect, it } from "vitest";

import { buildBoard, type Column } from "@/lib/board";
import type { MergeRequest } from "@/lib/types";

import { event, job, mr } from "./factories";

function columnOf(board: ReturnType<typeof buildBoard>, key: string): Column | undefined {
  return (Object.entries(board.columns) as [Column, { key: string }[]][]).find(([, cards]) =>
    cards.some((card) => card.key === key),
  )?.[0];
}

describe("buildBoard", () => {
  it("places an MR by its latest session first", () => {
    const board = buildBoard(
      [mr({ id: 1 }), mr({ id: 2 }), mr({ id: 3 }), mr({ id: 4 })],
      [
        job({ id: 10, mr_id: 1, status: "needs_human" }),
        job({ id: 11, mr_id: 1, status: "running" }),
        job({ id: 12, mr_id: 2, status: "waiting_approval", summary: "Fix lint" }),
        job({ id: 13, mr_id: 3, status: "needs_human", needs_human_reason: "test rossi" }),
        job({ id: 14, mr_id: 4, status: "done" }),
      ],
      [],
    );
    expect(columnOf(board, "mr-1")).toBe("agent");
    expect(columnOf(board, "mr-2")).toBe("approve");
    expect(board.columns.approve[0]?.detail).toBe("Fix lint");
    expect(columnOf(board, "mr-3")).toBe("you");
    expect(board.columns.you[0]?.detail).toBe("test rossi");
    expect(columnOf(board, "mr-4")).toBe("fine");
    expect(board.attention).toBe(2);
  });

  it("follows the CI triage when no session is open", () => {
    const failed = (id: number, outcome: MergeRequest["ci_triage_outcome"]) =>
      mr({ id, head_pipeline_status: "failed", ci_triage_outcome: outcome });
    const board = buildBoard(
      [
        failed(1, "needs_human"),
        failed(2, "retry_suggested"),
        failed(3, "retrying"),
        failed(4, "agent"),
        failed(5, null),
        failed(6, "waiting"),
      ],
      [],
      [],
    );
    expect(["mr-1", "mr-2", "mr-3", "mr-4", "mr-5", "mr-6"].map((key) => columnOf(board, key))).toEqual([
      "you",
      "you",
      "agent",
      "agent",
      "agent",
      // Gate jobs wait for the reviewers, not for the user.
      "fine",
    ]);
  });

  it("puts an event held by a guardrail in front of the user", () => {
    const held = event({ id: 7, mr_id: 1, mr_iid: 1, payload: { guard: { reason: "2 correzioni" } } });
    const board = buildBoard([mr({ id: 1, head_pipeline_status: "failed", ci_triage_outcome: "agent" })], [], [held]);
    expect(columnOf(board, "mr-1")).toBe("you");
    expect(board.columns.you[0]).toMatchObject({ chip: { label: "Bloccato" }, event: { id: 7 } });
  });

  it("flags conflicts, trusted review threads and missing clones", () => {
    const board = buildBoard(
      [
        mr({ id: 1, has_conflicts: true }),
        mr({ id: 2, head_pipeline_status: "success" }),
        mr({ id: 3, head_pipeline_status: "success", repo_status: "unmapped" }),
      ],
      [],
      [event({ id: 5, kind: "review_threads", mr_id: 2, payload: { trusted: 1 } })],
    );
    expect(columnOf(board, "mr-1")).toBe("you");
    expect(columnOf(board, "mr-2")).toBe("agent");
    expect(columnOf(board, "mr-3")).toBe("fine");
    expect(board.columns.fine[0]?.warning).toMatch(/clone/);
  });

  it("adds one card per failed branch and keeps sessions whose MR is gone", () => {
    const board = buildBoard(
      [],
      [
        job({ id: 20, mr_id: null, mr_iid: null, repo_id: 1, ref: "feat/x", status: "running" }),
        job({ id: 21, mr_id: 99, mr_iid: 9, status: "needs_human", mr_title: "Vecchia MR" }),
        job({ id: 22, mr_id: 98, status: "done" }),
      ],
      [
        event({ id: 1, kind: "branch_ci_failed", repo_id: 1, ref: "feat/x" }),
        event({ id: 2, kind: "branch_ci_failed", repo_id: 1, ref: "feat/x" }),
      ],
    );
    expect(board.columns.agent.map((card) => [card.key, card.job?.id, card.event?.id])).toEqual([
      ["branch-1@feat/x", 20, 2],
    ]);
    expect(board.columns.you.map((card) => [card.key, card.title])).toEqual([["job-21", "Vecchia MR"]]);
    expect(board.columns.fine).toEqual([]);
  });

  it("names the tag when the branch failure comes from a tag pipeline", () => {
    const board = buildBoard(
      [],
      [],
      [
        event({ id: 1, kind: "branch_ci_failed", repo_id: 1, ref: "quality", payload: { tag: "0.16.0-a8" } }),
        event({ id: 2, kind: "branch_ci_failed", repo_id: 1, ref: "feat/x" }),
      ],
    );
    const titles = Object.values(board.columns)
      .flat()
      .map((card) => [card.target, card.title]);
    expect(titles).toEqual(
      expect.arrayContaining([
        ["quality", "Pipeline rossa sul tag 0.16.0-a8"],
        ["feat/x", "Pipeline rossa sul branch"],
      ]),
    );
  });
});
