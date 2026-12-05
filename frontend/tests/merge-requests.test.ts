import { describe, expect, it } from "vitest";

import { ciState, groupByRepo, hasConflict } from "@/lib/merge-requests";

import { mr } from "./factories";

describe("groupByRepo", () => {
  it("groups by project path, sorts repos alphabetically and MRs by recency", () => {
    const groups = groupByRepo([
      mr({ id: 1, project_path: "team/b", gitlab_updated_at: "2026-10-01T00:00:00Z" }),
      mr({ id: 2, project_path: "team/a", gitlab_updated_at: "2026-10-01T00:00:00Z" }),
      mr({ id: 3, project_path: "team/a", gitlab_updated_at: "2026-10-05T00:00:00Z" }),
    ]);

    expect(groups.map((g) => g.projectPath)).toEqual(["team/a", "team/b"]);
    expect(groups[0]?.mergeRequests.map((m) => m.id)).toEqual([3, 2]);
  });
});

describe("hasConflict", () => {
  it("detects conflicts from either flag or detailed status", () => {
    expect(hasConflict(mr({ has_conflicts: true }))).toBe(true);
    expect(hasConflict(mr({ detailed_merge_status: "conflict" }))).toBe(true);
    expect(hasConflict(mr({}))).toBe(false);
  });
});

describe("ciState", () => {
  it("maps GitLab pipeline statuses to the badge state", () => {
    expect(ciState("failed")).toBe("failed");
    expect(ciState("success")).toBe("success");
    expect(ciState("running")).toBe("running");
    expect(ciState("pending")).toBe("running");
    expect(ciState(null)).toBe("none");
  });
});
