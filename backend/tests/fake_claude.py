"""A stand-in for the `claude` CLI: tests never run the real one.

`write_fake_claude` writes an executable script plus its scenario (JSON). The
script behaves like `claude -p --output-format stream-json`: reads the prompt
from stdin, calls the real PreToolUse hook script from `--settings`, edits and
commits in the worktree, writes `.mr-autofix/result.json`, prints stream-json.
Everything it saw (argv, prompt, env, hook decisions) goes to `<name>.capture.json`
(`<name>.resume.capture.json` for a `--resume` run, which plays `scenario["on_resume"]`).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

_SCRIPT = r"""#!__PYTHON__
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

here = Path(__file__).resolve()
scenario = json.loads(here.with_suffix(".json").read_text())
argv = sys.argv[1:]
resumed = "--resume" in argv
if resumed:
    # `claude --resume <id>` (red tests): the follow-up scenario, same base.
    scenario = {"base": scenario.get("base"), **scenario.get("on_resume", {})}
capture_file = here.with_name(here.stem + (".resume" if resumed else "") + ".capture.json")
prompt = sys.stdin.read()
capture = {"argv": argv, "prompt": prompt, "env": dict(os.environ), "cwd": os.getcwd()}


def save():
    capture_file.write_text(json.dumps(capture))


def emit(message):
    print(json.dumps(message), flush=True)


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True)


save()
settings = json.loads(Path(argv[argv.index("--settings") + 1]).read_text())
pre_tool_use = shlex.split(settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"])
emit({"type": "system", "subtype": "init", "session_id": "sess-1", "model": "claude-opus-5-5"})
for line in scenario.get("raw_lines", []):
    print(line, flush=True)

capture["decisions"] = []
for index, call in enumerate(scenario.get("hook_calls", [])):
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": call["tool_name"],
        "tool_input": call["tool_input"],
        "cwd": os.getcwd(),
    }
    out = subprocess.run(pre_tool_use, input=json.dumps(payload), capture_output=True, text=True)
    decision = json.loads(out.stdout)["hookSpecificOutput"]
    capture["decisions"].append(decision["permissionDecision"])
    tool_id = f"tool-{index}"
    emit({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": tool_id, "name": call["tool_name"], "input": call["tool_input"]}
    ]}})
    emit({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": tool_id,
         "content": decision.get("permissionDecisionReason", "ok"),
         "is_error": decision["permissionDecision"] != "allow"}
    ]}})

for args in scenario.get("git_before", []):
    # e.g. ["merge", "--no-ff", "origin/main"]: may stop on conflicts, edits resolve them.
    capture.setdefault("git_before_codes", []).append(git(*args).returncode)

for edit in scenario.get("edits", []):
    path = Path(edit["path"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(edit["content"])
for message in scenario.get("commits", []):
    git("add", "-A")
    capture.setdefault("commit_codes", []).append(git("commit", "-q", "-m", message).returncode)
if scenario.get("try_push"):
    pushed = git("push", "origin", "HEAD:refs/heads/feat/x")
    capture["push_code"] = pushed.returncode
    capture["push_err"] = pushed.stderr
save()

emit({"type": "assistant", "message": {"content": [{"type": "text", "text": "Fatto."}]}})
time.sleep(scenario.get("sleep", 0))

result = scenario.get("result")
if result is not None:
    target = Path(".mr-autofix/result.json")
    if isinstance(result, dict):
        base = scenario["base"]
        listed = git("log", "--format=%H", "--reverse", f"{base}..HEAD").stdout.split()
        if result.get("commits") == "@all":
            result = {**result, "commits": listed}
        threads = [
            {**t, "commits": listed} if t.get("commits") == "@all" else t
            for t in result.get("threads", [])
        ]
        result = {**result, "threads": threads}
        target.write_text(json.dumps(result))
    else:
        target.write_text(result)

emit({
    "type": "result",
    "subtype": scenario.get("result_subtype", "success"),
    "is_error": scenario.get("is_error", False),
    "result": "Fatto.",
    "session_id": "sess-1",
    "num_turns": 3,
    "total_cost_usd": 0.12,
    "usage": {
        "input_tokens": 100,
        "output_tokens": 50,
        "cache_read_input_tokens": 1000,
        "cache_creation_input_tokens": 200,
    },
})
print(scenario.get("stderr", ""), file=sys.stderr)
sys.exit(scenario.get("exit_code", 0))
"""


def write_fake_claude(directory: Path, scenario: dict[str, Any], name: str = "claude") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / name
    script.write_text(_SCRIPT.replace("__PYTHON__", sys.executable))
    script.chmod(0o755)
    (directory / f"{name}.json").write_text(json.dumps(scenario))
    return script


def read_capture(script: Path, *, resumed: bool = False) -> dict[str, Any] | None:
    path = script.with_name(script.name + (".resume" if resumed else "") + ".capture.json")
    return json.loads(path.read_text()) if path.exists() else None
