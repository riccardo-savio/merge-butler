"""macOS LaunchAgent for the backend (`make install-agent`): started at login.

    uv run python -m app.launch_agent install | uninstall | status

The plist runs `python -m app.serve` through uv from the backend folder, with
the PATH of the shell that installed it (uv, git, claude, asdf shims). The
GitLab token is never written in the plist: the backend reads it from `.env`.
Reinstall after moving the project or changing the toolchain.
"""

from __future__ import annotations

import argparse
import os
import plistlib
import shutil
import socket
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from app.config import REPO_ROOT, get_settings

LABEL = "io.github.riccardo-savio.mr-autofix"
BACKEND_DIR = REPO_ROOT / "backend"
LOGS_DIR = REPO_ROOT / "logs"

Runner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]


def _run(args: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(args), capture_output=True, text=True, check=False)


def plist_path(home: Path | None = None) -> Path:
    return (home or Path.home()) / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def render_plist(uv: str, path_env: str, home: str) -> dict[str, Any]:
    return {
        "Label": LABEL,
        "ProgramArguments": [uv, "run", "--project", str(BACKEND_DIR), "python", "-m", "app.serve"],
        "WorkingDirectory": str(BACKEND_DIR),
        "RunAtLoad": True,
        # Restarted if it crashes, not after a clean stop.
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 30,
        "ProcessType": "Background",
        "StandardOutPath": str(LOGS_DIR / "launchagent.out.log"),
        "StandardErrorPath": str(LOGS_DIR / "launchagent.err.log"),
        "EnvironmentVariables": {"PATH": path_env, "HOME": home, "LANG": "it_IT.UTF-8"},
    }


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) == 0


def _domain() -> str:
    return f"gui/{os.getuid()}"


def install(run: Runner = _run, *, home: Path | None = None, force: bool = False) -> int:
    uv = shutil.which("uv")
    if uv is None:
        print("uv non trovato nel PATH: installalo prima.")
        return 2
    port = get_settings().port
    status = run(["launchctl", "print", f"{_domain()}/{LABEL}"])
    if port_in_use(port) and status.returncode != 0 and not force:
        print(
            f"La porta {port} è già occupata (probabilmente `make dev`): fermalo e riprova, "
            "oppure usa --force."
        )
        return 2
    target = plist_path(home)
    target.parent.mkdir(parents=True, exist_ok=True)
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    content = render_plist(uv, os.environ.get("PATH", ""), str(home or Path.home()))
    target.write_bytes(plistlib.dumps(content))
    target.chmod(0o644)
    if status.returncode == 0:
        run(["launchctl", "bootout", f"{_domain()}/{LABEL}"])
    loaded = run(["launchctl", "bootstrap", _domain(), str(target)])
    if loaded.returncode != 0:
        print(f"launchctl bootstrap non riuscito: {loaded.stderr.strip()}")
        return 1
    print(f"LaunchAgent installato: {target}")
    print(f"Il backend parte ora e a ogni login, su 127.0.0.1:{port}. Log in {LOGS_DIR}.")
    return 0


def uninstall(run: Runner = _run, *, home: Path | None = None) -> int:
    run(["launchctl", "bootout", f"{_domain()}/{LABEL}"])
    target = plist_path(home)
    if target.exists():
        target.unlink()
        print(f"LaunchAgent rimosso: {target}")
    else:
        print("Nessun LaunchAgent installato.")
    return 0


def status(run: Runner = _run, *, home: Path | None = None) -> int:
    target = plist_path(home)
    printed = run(["launchctl", "print", f"{_domain()}/{LABEL}"])
    if not target.exists() and printed.returncode != 0:
        print("LaunchAgent non installato.")
        return 1
    state = next(
        (line.strip() for line in printed.stdout.splitlines() if line.strip().startswith("state")),
        "state = sconosciuto",
    )
    pid = next(
        (line.strip() for line in printed.stdout.splitlines() if line.strip().startswith("pid")),
        "pid = -",
    )
    port = get_settings().port
    print(f"plist: {target} ({'presente' if target.exists() else 'assente'})")
    print(f"{state}, {pid}")
    print(f"backend su 127.0.0.1:{port}: {'risponde' if port_in_use(port) else 'non risponde'}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LaunchAgent macOS del backend MaRa")
    parser.add_argument("action", choices=("install", "uninstall", "status"))
    parser.add_argument("--force", action="store_true", help="installa anche a porta occupata")
    args = parser.parse_args(argv)
    if sys.platform != "darwin":
        print("Il LaunchAgent esiste solo su macOS.")
        return 2
    if args.action == "install":
        return install(force=args.force)
    if args.action == "uninstall":
        return uninstall()
    return status()


if __name__ == "__main__":
    sys.exit(main())
