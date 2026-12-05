"""A stand-in for the `pi` CLI (`pi --mode json`): tests never run the real one.

`write_fake_pi` writes an executable script plus its scenario (JSON), with the same
scenario keys as `fake_claude` (`hook_calls` with Pi tool names, `edits`, `commits`,
`result`, `sleep`, `exit_code`, `stderr`, `on_resume`, `raw_lines`, `git_before`,
`try_push`, `result_subtype`) plus `exit_before_session` (Pi dies before the `session`
line: unknown model, unreachable base URL...) and `version` (`--version`, default 0.73.1).

The script does what MaRa's extension would: it reads `MARA_HOOK_URL` and
`MARA_HOOK_TOKEN_FILE` and POSTs every tool call to /hooks/pre-tool-use (fail closed),
then /hooks/post-tool-use and /hooks/stop. It writes the session JSONL in `--session-dir`
(appends to `--session <file>` on a resume) and prints the stream in the format of
`tests/fixtures/pi/*.jsonl`. Everything it saw goes to `<name>.capture.json`
(`<name>.resume.capture.json` for a `--session` run, which plays `scenario["on_resume"]`).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

_SCRIPT = r"""#!__PYTHON__
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

here = Path(__file__).resolve()
scenario = json.loads(here.with_suffix(".json").read_text())
argv = sys.argv[1:]
if "--version" in argv:
    print(scenario.get("version", "0.73.1"), flush=True)
    sys.exit(0)

resumed = "--session" in argv
if resumed:
    # `pi --session <file>` (red tests): the follow-up scenario, same base.
    scenario = {"base": scenario.get("base"), **scenario.get("on_resume", {})}
capture_file = here.with_name(here.stem + (".resume" if resumed else "") + ".capture.json")
prompt = sys.stdin.read()
capture = {"argv": argv, "prompt": prompt, "env": dict(os.environ), "cwd": os.getcwd()}


def save():
    capture_file.write_text(json.dumps(capture))


def arg(name):
    return argv[argv.index(name) + 1] if name in argv else None


save()
if scenario.get("exit_before_session"):
    print(scenario.get("stderr", ""), file=sys.stderr)
    sys.exit(scenario.get("exit_code", 1))

model = arg("--model") or "unknown"
provider = arg("--provider") or "unknown"
session_id = "0198f3a2-7c1e-7a55-9c0d-5b6f1a2e4d10"
if resumed:
    session_file = Path(arg("--session"))
    if not session_file.is_file():
        print(f"Session file not found: {session_file}", file=sys.stderr)
        sys.exit(1)
else:
    session_file = Path(arg("--session-dir")) / f"2026-11-04T09-00-00-000Z_{session_id}.jsonl"
    session_file.parent.mkdir(parents=True, exist_ok=True)
    session_file.write_text(json.dumps(
        {"type": "session", "version": 3, "id": session_id, "cwd": os.getcwd()}
    ) + "\n")
capture["session_file"] = str(session_file)


def emit(message):
    print(json.dumps(message), flush=True)
    with session_file.open("a") as fh:
        fh.write(json.dumps(message) + "\n")


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True)


hook_url = os.environ["MARA_HOOK_URL"].rstrip("/")
header = Path(os.environ["MARA_HOOK_TOKEN_FILE"]).read_text()
match = re.match(r"^\s*X-Hook-Token:\s*(\S+)\s*$", header)
token = match.group(1) if match else ""
timeout = int(os.environ.get("MARA_HOOK_TIMEOUT_MS", "10000")) / 1000


def post(path, body):
    request = urllib.request.Request(
        hook_url + path,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "X-Hook-Token": token},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read() or b"{}")


def ask_policy(tool_name, tool_input):
    # Same body as the extension; every failure blocks (fail closed).
    try:
        out = post("/hooks/pre-tool-use", {
            "driver": "pi", "hook_event_name": "PreToolUse",
            "tool_name": tool_name, "tool_input": tool_input, "cwd": os.getcwd(),
        })["hookSpecificOutput"]
        return out["permissionDecision"], out.get("permissionDecisionReason", "")
    except Exception as exc:
        return "deny", f"MaRa: orchestratore non raggiungibile ({exc})"


def notify(path, body):
    try:
        post(path, body)
    except Exception:
        pass


def assistant(content, stop_reason, usage=None, error=None):
    message = {"role": "assistant", "content": content, "api": "openai-completions",
               "provider": provider, "model": model, "stopReason": stop_reason,
               "timestamp": 1762300000000}
    if usage is not None:
        message["usage"] = usage
    if error is not None:
        message["errorMessage"] = error
    return message


def say(message):
    emit({"type": "message_start", "message": message})
    emit({"type": "message_update", "message": message,
          "assistantMessageEvent": {"type": "text_delta", "contentIndex": 0, "delta": "x"}})
    emit({"type": "message_end", "message": message})


turns = 0
messages = [{"role": "user", "content": prompt, "timestamp": 1}]


def end_turn(message, results):
    global turns
    turns += 1
    emit({"type": "turn_end", "message": message, "toolResults": results})


emit({"type": "session", "version": 3, "id": session_id, "cwd": os.getcwd()})
for line in scenario.get("raw_lines", []):
    print(line, flush=True)
emit({"type": "agent_start"})

capture["decisions"] = []
for index, call in enumerate(scenario.get("hook_calls", [])):
    name, args = call["tool_name"], call["tool_input"]
    decision, reason = ask_policy(name, args)
    capture["decisions"].append(decision)
    call_id = f"call-{index}"
    emit({"type": "turn_start"})
    message = assistant(
        [{"type": "toolCall", "id": call_id, "name": name, "arguments": args}], "toolUse"
    )
    say(message)
    allowed = decision == "allow"
    text = "ok" if allowed else reason
    result = {"content": [{"type": "text", "text": text}]}
    emit({"type": "tool_execution_start", "toolCallId": call_id, "toolName": name, "args": args})
    emit({"type": "tool_execution_end", "toolCallId": call_id, "toolName": name,
          "result": result, "isError": not allowed})
    notify("/hooks/post-tool-use", {"driver": "pi", "hook_event_name": "PostToolUse",
                                    "tool_name": name, "tool_input": args,
                                    "is_error": not allowed, "tool_response": result,
                                    "cwd": os.getcwd()})
    tool_result = {"role": "toolResult", "toolCallId": call_id, "toolName": name,
                   "content": result["content"], "isError": not allowed,
                   "timestamp": 1762300001000}
    emit({"type": "message_start", "message": tool_result})
    emit({"type": "message_end", "message": tool_result})
    messages += [message, tool_result]
    end_turn(message, [tool_result])

for args in scenario.get("git_before", []):
    capture.setdefault("git_before_codes", []).append(git(*args).returncode)

for edit in scenario.get("edits", []):
    path = Path(edit["path"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(edit["content"])
for message_text in scenario.get("commits", []):
    git("add", "-A")
    capture.setdefault("commit_codes", []).append(
        git("commit", "-q", "-m", message_text).returncode
    )
if scenario.get("try_push"):
    pushed = git("push", "origin", "HEAD:refs/heads/feat/x")
    capture["push_code"] = pushed.returncode
    capture["push_err"] = pushed.stderr
save()

subtype = scenario.get("result_subtype", "success")
max_turns = int(os.environ.get("MARA_MAX_TURNS", "0"))
if subtype == "error_max_turns":
    # Empty turns up to the limit: the extension then aborts the last one.
    while turns < max_turns - 1:
        emit({"type": "turn_start"})
        end_turn(assistant([], "toolUse"), [])
stop_reason = {"success": "stop", "error_max_turns": "aborted"}.get(subtype, "error")
usage = {"input": 100, "output": 50, "cacheRead": 1000, "cacheWrite": 200,
         "totalTokens": 1350, "cost": {"input": 0.06, "output": 0.06, "cacheRead": 0,
                                       "cacheWrite": 0, "total": 0.12}}
final = assistant(
    [{"type": "text", "text": "Fatto."}], stop_reason, usage,
    error=(scenario.get("stderr") or "error") if stop_reason == "error" else None,
)
emit({"type": "turn_start"})
say(final)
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

end_turn(final, [])
if subtype == "error_max_turns":
    notify("/hooks/stop", {"driver": "pi", "hook_event_name": "Stop", "reason": "max_turns",
                           "cwd": os.getcwd()})
messages.append(final)
emit({"type": "agent_end", "messages": messages})
notify("/hooks/stop", {"driver": "pi", "hook_event_name": "Stop", "cwd": os.getcwd()})
print(scenario.get("stderr", ""), file=sys.stderr)
sys.exit(scenario.get("exit_code", 0))
"""


def write_fake_pi(directory: Path, scenario: dict[str, Any], name: str = "pi") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / name
    script.write_text(_SCRIPT.replace("__PYTHON__", sys.executable))
    script.chmod(0o755)
    (directory / f"{name}.json").write_text(json.dumps(scenario))
    return script


def read_capture(script: Path, *, resumed: bool = False) -> dict[str, Any] | None:
    path = script.with_name(script.name + (".resume" if resumed else "") + ".capture.json")
    return json.loads(path.read_text()) if path.exists() else None
