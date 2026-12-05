"""LaunchAgent manager (step 11): plist content and launchctl calls, never really run."""

from __future__ import annotations

import plistlib
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from app import launch_agent
from app.launch_agent import LABEL, install, plist_path, render_plist, status, uninstall


class FakeLaunchctl:
    def __init__(self, loaded: bool = False) -> None:
        self.loaded = loaded
        self.calls: list[list[str]] = []

    def __call__(self, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        args = list(args)
        self.calls.append(args)
        if args[1] == "print":
            out = "\tstate = running\n\tpid = 4242\n" if self.loaded else ""
            return subprocess.CompletedProcess(args, 0 if self.loaded else 113, out, "")
        if args[1] == "bootstrap":
            self.loaded = True
        if args[1] == "bootout":
            self.loaded = False
        return subprocess.CompletedProcess(args, 0, "", "")


@pytest.fixture
def no_port(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launch_agent, "port_in_use", lambda *_: False)
    monkeypatch.setattr(launch_agent.shutil, "which", lambda _: "/opt/bin/uv")


def test_plist_never_contains_the_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITLAB_TOKEN", "glpat-secret")
    content = render_plist("/opt/bin/uv", "/usr/bin:/bin", "/Users/me")
    assert content["Label"] == LABEL
    assert content["ProgramArguments"][:4] == [
        "/opt/bin/uv",
        "run",
        "--project",
        content["WorkingDirectory"],
    ]
    assert content["ProgramArguments"][-2:] == ["-m", "app.serve"]
    assert content["KeepAlive"] == {"SuccessfulExit": False}
    assert set(content["EnvironmentVariables"]) == {"PATH", "HOME", "LANG"}
    assert b"glpat" not in plistlib.dumps(content)


def test_install_status_uninstall(
    tmp_path: Path, no_port: None, capsys: pytest.CaptureFixture[str]
) -> None:
    launchctl = FakeLaunchctl()
    assert install(launchctl, home=tmp_path) == 0
    target = plist_path(tmp_path)
    assert plistlib.loads(target.read_bytes())["Label"] == LABEL
    assert launchctl.calls[-1][:2] == ["launchctl", "bootstrap"]

    # Reinstalling replaces the loaded agent.
    assert install(launchctl, home=tmp_path) == 0
    assert [c[1] for c in launchctl.calls[-3:]] == ["print", "bootout", "bootstrap"]

    assert status(launchctl, home=tmp_path) == 0
    assert "state = running, pid = 4242" in capsys.readouterr().out

    assert uninstall(launchctl, home=tmp_path) == 0
    assert not target.exists()
    assert status(launchctl, home=tmp_path) == 1


def test_install_refuses_a_busy_port(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launch_agent, "port_in_use", lambda *_: True)
    monkeypatch.setattr(launch_agent.shutil, "which", lambda _: "/opt/bin/uv")
    launchctl = FakeLaunchctl()
    assert install(launchctl, home=tmp_path) == 2
    assert not plist_path(tmp_path).exists()
    assert install(launchctl, home=tmp_path, force=True) == 0


def test_install_needs_uv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launch_agent.shutil, "which", lambda _: None)
    assert install(FakeLaunchctl(), home=tmp_path) == 2
