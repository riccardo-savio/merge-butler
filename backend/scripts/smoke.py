"""Manual smoke test of a real agent session (`make smoke EVENT=<id>`).

Runs the REAL agent CLI of the configured driver (`pi` or `claude`; it costs
tokens), through the running backend (`make dev`), on a CI event whose triage
says `agent`. Refuses unless the repo's autonomy is `propose`: nothing is ever
pushed or published. The driver is the one set with AGENT_DRIVER; `--driver`
only checks that it matches.

    make smoke                          # lists the events ready for the agent
    make smoke EVENT=42                 # starts a session and follows it live
    make smoke DRIVER=pi EVENT=42       # same, refusing if the backend runs another driver
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from typing import Any

import httpx

FINAL = {
    "waiting_approval",
    "pushed",
    "done",
    "needs_human",
    "failed",
    "superseded",
    "cancelled",
    "interrupted",
}


def _pi_text(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    return "\n".join(
        b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text"
    )


def _pi_line(kind: str, payload: dict[str, Any]) -> str | None:
    if kind == "session":
        return f"[init] sessione {payload.get('id')}"
    if kind == "message_end":
        message = payload.get("message") or {}
        if message.get("role") != "assistant":
            return None
        parts = []
        if text := _pi_text(message).strip():
            parts.append(text[:300])
        for block in message.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "toolCall":
                args = block.get("arguments") or {}
                detail = args.get("command") or args.get("path") or args.get("pattern") or ""
                parts.append(f"→ {block.get('name')} {str(detail)[:200]}")
        if message.get("stopReason") == "error":
            parts.append(f"[errore] {str(message.get('errorMessage'))[:300]}")
        return "\n".join(f"[agente] {p}" for p in parts if p) or None
    if kind == "tool_execution_end" and payload.get("isError"):
        return f"[bloccato/errore] {payload.get('toolName')}: {str(payload.get('result'))[:300]}"
    if kind == "agent_end":
        messages = payload.get("messages") or []
        assistants = [m for m in messages if isinstance(m, dict) and m.get("role") == "assistant"]
        reason = assistants[-1].get("stopReason") if assistants else None
        return f"[fine] {reason}, messaggi {len(messages)}"
    return None


def _line(event: dict[str, Any]) -> str | None:
    kind = event["type"]
    payload = event["payload"]
    if kind == "orchestrator":
        return f"[orchestratore] {payload.get('message')}"
    if kind in ("session", "message_end", "tool_execution_end", "agent_end"):
        return _pi_line(kind, payload)
    if kind == "system:init":
        return f"[init] modello {payload.get('model')}, sessione {payload.get('session_id')}"
    if kind == "assistant":
        parts = []
        for block in payload.get("message", {}).get("content", []):
            if block.get("type") == "text":
                parts.append(block.get("text", "").strip()[:300])
            elif block.get("type") == "tool_use":
                arg = block.get("input", {})
                detail = arg.get("command") or arg.get("file_path") or arg.get("pattern") or ""
                parts.append(f"→ {block.get('name')} {str(detail)[:200]}")
        return "\n".join(f"[agente] {p}" for p in parts if p) or None
    if kind == "user":
        for block in payload.get("message", {}).get("content", []):
            if block.get("type") == "tool_result" and block.get("is_error"):
                return f"[bloccato/errore] {str(block.get('content'))[:300]}"
        return None
    if kind.startswith("result"):
        return (
            f"[fine] {payload.get('subtype')}, turni {payload.get('num_turns')}, "
            f"costo ${payload.get('total_cost_usd')}"
        )
    if kind == "orchestrator:inspection":
        warnings = payload.get("warnings") or []
        commits = ", ".join(c["sha"][:12] for c in payload.get("commits", []))
        text = f"[verifica] commit: {commits or 'nessuno'}, righe {payload.get('diff_lines')}"
        return text + "".join(f"\n[avviso] {w}" for w in warnings)
    return None


def list_ready(api: httpx.Client) -> int:
    events = api.get("/api/events", params={"open": True, "limit": 200}).json()
    ready = [
        e
        for e in events
        if e["kind"] in ("ci_failed", "branch_ci_failed")
        and (e["payload"].get("triage") or {}).get("outcome") == "agent"
    ]
    if not ready:
        print("Nessun evento CI pronto per l'agente (triage 'agent').")
        return 0
    for e in ready:
        target = f"!{e['mr_iid']}" if e["mr_iid"] else e["ref"]
        print(f"EVENT={e['id']}  {e['project_path']} {target}  {e['payload'].get('pipeline_url')}")
    return 0


def check_driver(api: httpx.Client, wanted: str | None) -> int | None:
    """Prints driver and model; returns an exit code if the smoke must not start."""
    status = api.get("/api/agent/status").json()
    driver, model = status["driver"], status.get("model") or "default della CLI"
    if wanted and wanted != driver:
        print(
            f"Il backend usa il driver {driver!r}, non {wanted!r}: imposta AGENT_DRIVER={wanted} "
            "nel .env e riavvia il backend."
        )
        return 2
    print(f"Driver: {driver}, modello: {model}")
    if reason := status.get("unavailable_reason"):
        print(f"Driver non disponibile: {reason}")
        return 2
    return None


def run(api: httpx.Client, event_id: int, poll: float) -> int:
    event = api.get(f"/api/events/{event_id}")
    event.raise_for_status()
    repo_id = event.json()["repo_id"]
    repos = {r["id"]: r for r in api.get("/api/repos").json()}
    autonomy = repos[repo_id]["effective_autonomy"]
    if autonomy != "propose":
        print(
            f"Il repo {repos[repo_id]['path_with_namespace']} ha autonomia {autonomy!r}: "
            "lo smoke test gira solo in 'propose'. Impostala da /repos e riprova."
        )
        return 2
    created = api.post("/api/jobs", json={"event_id": event_id})
    if created.status_code != 201:
        print(f"Job non avviato: {created.json()['error']['message']}")
        return 1
    job_id = created.json()["id"]
    print(f"Job {job_id} in coda. Ctrl-C per smettere di seguirlo (il job continua).")
    after = 0
    while True:
        for item in api.get(f"/api/jobs/{job_id}/events", params={"after": after}).json():
            after = item["id"]
            if text := _line(item):
                print(text, flush=True)
        job = api.get(f"/api/jobs/{job_id}").json()
        if job["status"] in FINAL:
            break
        time.sleep(poll)
    print(f"\nStato: {job['status']}  esito: {job['outcome']}")
    for key in ("summary", "needs_human_reason", "error"):
        if job.get(key):
            print(f"{key}: {job[key]}")
    if job["result_sha"]:
        print(f"Worktree: {job['worktree_path']}")
        print(api.get(f"/api/jobs/{job_id}/diff").json()["diff"])
    return 0 if job["status"] in ("waiting_approval", "needs_human") else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--event", type=int, help="ID dell'evento CI da far correggere")
    parser.add_argument(
        "--driver",
        choices=("pi", "claude"),
        help="Driver atteso (default: quello configurato con AGENT_DRIVER)",
    )
    parser.add_argument("--poll", type=float, default=2.0)
    args = parser.parse_args()
    base = f"http://127.0.0.1:{os.environ.get('PORT', '8002')}"
    with httpx.Client(base_url=base, timeout=30) as api:
        try:
            api.get("/health").raise_for_status()
        except httpx.HTTPError:
            print(f"Backend non raggiungibile su {base}: avvia prima `make dev`.")
            return 2
        if (code := check_driver(api, args.driver)) is not None:
            return code
        return run(api, args.event, args.poll) if args.event else list_ready(api)


if __name__ == "__main__":
    sys.exit(main())
