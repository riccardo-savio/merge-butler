import { describe, expect, it } from "vitest";

import { parseDiff } from "@/lib/diff";

const DIFF = [
  "diff --git a/app/api/export.py b/app/api/export.py",
  "index 1111111..2222222 100644",
  "--- a/app/api/export.py",
  "+++ b/app/api/export.py",
  "@@ -1,4 +1,3 @@",
  " import csv",
  "-from datetime import datetime",
  " from io import StringIO",
  "+from typing import Any",
  "diff --git a/README.md b/README.md",
  "--- a/README.md",
  "+++ b/README.md",
  "@@ -10,0 +11 @@ intro",
  "+Nuova riga",
  "\\ No newline at end of file",
  "",
].join("\n");

describe("parseDiff", () => {
  it("splits files, counts changes and numbers the lines", () => {
    const [exportPy, readme] = parseDiff(DIFF);
    expect(exportPy).toMatchObject({ path: "app/api/export.py", added: 1, removed: 1 });
    expect(exportPy?.lines.map((l) => [l.kind, l.oldNo, l.newNo, l.text])).toEqual([
      ["hunk", null, null, "@@ -1,4 +1,3 @@"],
      ["ctx", 1, 1, "import csv"],
      ["del", 2, null, "from datetime import datetime"],
      ["ctx", 3, 2, "from io import StringIO"],
      ["add", null, 3, "from typing import Any"],
    ]);
    expect(readme).toMatchObject({ path: "README.md", added: 1, removed: 0 });
    expect(readme?.lines.at(-1)).toMatchObject({ kind: "add", newNo: 11 });
  });

  it("returns nothing for an empty diff", () => {
    expect(parseDiff("")).toEqual([]);
  });
});
