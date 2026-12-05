import { describe, expect, it } from "vitest";

import { activityFeed } from "@/lib/activity";

import { event, job } from "./factories";

describe("activityFeed", () => {
  it("merges events and sessions, newest first", () => {
    const feed = activityFeed(
      [
        event({ id: 1, mr_iid: 76, created_at: "2026-10-30T10:00:00Z" }),
        event({
          id: 2,
          kind: "branch_ci_failed",
          ref: "feat/x",
          created_at: "2026-10-30T10:05:00Z",
          payload: { guard: { reason: "2 correzioni" } },
        }),
      ],
      [
        job({
          id: 9,
          project_path: "team/billing-api",
          mr_iid: 31,
          status: "pushed",
          started_at: "2026-10-30T10:01:00Z",
          ended_at: "2026-10-30T10:03:00Z",
          pushed_at: "2026-10-30T10:04:00Z",
          pushed_commits: ["a"],
        }),
      ],
    );
    expect(feed.map((item) => [item.text, item.target])).toEqual([
      ["Fermato dal guardrail: 2 correzioni", "search-api@feat/x"],
      ["Pipeline rossa sul branch", "search-api@feat/x"],
      ["Push di 1 commit", "billing-api!31"],
      ["Sessione #9 avviata", "billing-api!31"],
      ["Pipeline rossa", "search-api!76"],
    ]);
    expect(feed[2]?.jobId).toBe(9);
  });

  it("closes a session with its outcome and honours the limit", () => {
    const feed = activityFeed(
      [],
      [job({ id: 3, status: "needs_human", started_at: "2026-10-30T09:00:00Z", ended_at: "2026-10-30T09:04:00Z" })],
      1,
    );
    expect(feed).toHaveLength(1);
    expect(feed[0]).toMatchObject({ text: "Sessione #3 ferma: serve te", tone: "red" });
  });
});
