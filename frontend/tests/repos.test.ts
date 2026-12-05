import { describe, expect, it } from "vitest";

import { blankToNull, parseList, sortRepos } from "@/lib/repos";
import type { Repo, RepoStatus } from "@/lib/types";

function repo(path: string, status: RepoStatus): Repo {
  return {
    id: path.length,
    gitlab_project_id: null,
    path_with_namespace: path,
    web_url: `https://gitlab.test/${path}`,
    status,
    clone_command: null,
    local_path: null,
    local_path_manual: false,
    enabled: status !== "disabled",
    autonomy_level: null,
    effective_autonomy: "push",
    test_command: null,
    lint_command: null,
    detected_test_command: null,
    detected_lint_command: null,
    effective_test_command: null,
    effective_lint_command: null,
    denied_paths: [],
    skip_git_hooks: false,
    last_scanned_at: null,
    last_scan_error: null,
  };
}

describe("parseList", () => {
  it("splits on commas and drops blanks", () => {
    expect(parseList(" a/, b/*.yml ,, ")).toEqual(["a/", "b/*.yml"]);
  });
});

describe("blankToNull", () => {
  it("maps blank input to null so the backend falls back to the default", () => {
    expect(blankToNull("   ")).toBeNull();
    expect(blankToNull(" make test ")).toBe("make test");
  });
});

describe("sortRepos", () => {
  it("lists problems first, then alphabetically", () => {
    const sorted = sortRepos([
      repo("z/ok", "ok"),
      repo("a/unmapped", "unmapped"),
      repo("m/unresolved", "unresolved"),
      repo("b/ok", "ok"),
    ]);
    expect(sorted.map((r) => r.path_with_namespace)).toEqual([
      "m/unresolved",
      "b/ok",
      "z/ok",
      "a/unmapped",
    ]);
  });
});
