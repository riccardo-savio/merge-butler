"""PreToolUse policy (F6): approve or block, never ask.

The service runs with nobody in front of it, so anything that would need a
human becomes `block` with a reason the agent can read and adapt to (or end
the session with `needs_human`). Pure functions: no I/O, paths are resolved
lexically against the worktree (the caller may pass already-realpath'd input).

Shell analysis is best effort (see `shell.py`); the hard boundaries are that
the agent has no GitLab credentials and the orchestrator alone pushes.
"""

from __future__ import annotations

import fnmatch
import os
import re
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from app.hooks.shell import SimpleCommand, parse_command
from app.hooks.tools import HEALTHCHECK_TOOL, ToolCall, normalize  # noqa: F401 (re-export)

APPROVE = "approve"
BLOCK = "block"

RESULT_FILE = ".mr-autofix/result.json"

# `rm -r` is only allowed on these (anywhere inside the worktree).
BUILD_DIRS = frozenset(
    {
        "node_modules",
        "dist",
        "build",
        "out",
        "target",
        "coverage",
        "htmlcov",
        ".next",
        ".nuxt",
        ".venv",
        "venv",
        ".tox",
        ".nox",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        ".cache",
        ".gradle",
        "bin",
        "obj",
    }
)
# Credential stores under $HOME: never readable, never writable.
SENSITIVE_HOME_PATHS = (
    ".ssh",
    ".config/glab-cli",
    ".netrc",
    ".git-credentials",
    ".config/git/credentials",
    ".config/gh",
    ".docker/config.json",
    ".aws",
    ".kube",
    ".npmrc",
    ".pypirc",
    ".claude",
    ".claude.json",
    ".pi",
)
# Repo files that configure the agent itself: changing them would outlive the job.
AGENT_CONFIG_FILES = frozenset(
    {".claude/settings.json", ".claude/settings.local.json", ".mcp.json"}
)

_NETWORK_GIT = frozenset({"fetch", "pull", "clone", "ls-remote", "submodule", "send-email"})
_FORBIDDEN_GIT = {
    "push": "il push lo fa solo l'orchestratore dopo la verifica",
    "remote": "i remote non si toccano",
    "rebase": "niente riscrittura della history (rebase)",
    "switch": "resta sul worktree detached: niente cambi di branch",
    "worktree": "i worktree li gestisce l'orchestratore",
    "filter-branch": "niente riscrittura della history",
    "filter-repo": "niente riscrittura della history",
    "replace": "niente riscrittura della history",
    "update-ref": "i ref li gestisce l'orchestratore",
    "symbolic-ref": "i ref li gestisce l'orchestratore",
}
_GIT_CONFIG_FORBIDDEN_KEY = re.compile(
    r"^(remote\.|branch\..*\.(remote|merge|pushremote)$|credential|url\.|http\.|"
    r"core\.sshcommand$|core\.hookspath$|core\.askpass$|include|alias\.)",
    re.IGNORECASE,
)
_GIT_CONFIG_READ_OPTS = frozenset({"--get", "--get-all", "--get-regexp", "--list", "-l"})
_GIT_GLOBAL_OPTS_WITH_VALUE = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})
_HTTP_CLIENTS = frozenset({"curl", "wget", "http", "https", "xh", "httpie", "aria2c"})
_REMOTE_SHELLS = frozenset({"ssh", "scp", "sftp", "nc", "ncat", "netcat", "telnet", "ftp"})
_FORBIDDEN_COMMANDS = {
    "glab": "nessun accesso a GitLab: lo fa l'orchestratore",
    "gh": "nessun accesso alle forge: lo fa l'orchestratore",
    "eval": "eval non è analizzabile",
}


@dataclass(frozen=True, slots=True)
class _HttpClientSpec:
    value_opts: frozenset[str]  # options followed by a value
    output_opts: frozenset[str]  # options whose value is a file written
    forbidden_opts: frozenset[str]  # proxies, config files, URL lists...


_CURL = _HttpClientSpec(
    value_opts=frozenset(
        [
            "-o",
            "--output",
            "-H",
            "--header",
            "-d",
            "--data",
            "--data-raw",
            "--data-binary",
            "--data-urlencode",
            "-u",
            "--user",
            "-X",
            "--request",
            "-A",
            "--user-agent",
            "-e",
            "--referer",
            "-b",
            "--cookie",
            "-c",
            "--cookie-jar",
            "-F",
            "--form",
            "-T",
            "--upload-file",
            "-w",
            "--write-out",
            "-m",
            "--max-time",
            "--connect-timeout",
            "--retry",
            "--cacert",
            "--cert",
            "-E",
            "--key",
            "-r",
            "--range",
            "--url",
        ]
    ),
    output_opts=frozenset({"-o", "--output", "-c", "--cookie-jar"}),
    forbidden_opts=frozenset({"-x", "--proxy", "-K", "--config", "--resolve", "--connect-to"}),
)
_WGET = _HttpClientSpec(
    value_opts=frozenset(
        [
            "-O",
            "--output-document",
            "-P",
            "--directory-prefix",
            "-o",
            "--output-file",
            "-a",
            "--append-output",
            "--header",
            "--post-data",
            "--post-file",
            "-t",
            "--tries",
            "-T",
            "--timeout",
            "-U",
            "--user-agent",
            "--user",
            "--password",
            "-l",
            "--level",
        ]
    ),
    output_opts=frozenset(
        {"-O", "--output-document", "-P", "--directory-prefix", "-o", "--output-file", "-a"}
    ),
    forbidden_opts=frozenset({"-e", "--execute", "-i", "--input-file", "--config"}),
)
_GENERIC_HTTP = _HttpClientSpec(frozenset(), frozenset(), frozenset())
_HTTP_CLIENT_SPECS = {"curl": _CURL, "wget": _WGET}
_HOSTNAME_RE = re.compile(r"^[A-Za-z0-9.-]+\.[A-Za-z]{2,}(:\d+)?(/.*)?$")


@dataclass(frozen=True, slots=True)
class PolicyContext:
    worktree: str
    home: str
    registry_hosts: frozenset[str]
    # Folders the agent must neither read nor write (hook scripts with the token...).
    private_dirs: tuple[str, ...] = ()
    temp_dirs: tuple[str, ...] = ("/tmp", "/private/tmp", "/var/folders", "/private/var/folders")
    # Repo-level `denied_paths` (relative patterns): never writable.
    denied_paths: tuple[str, ...] = ()
    # Only the optional conflict flow may create merge commits.
    allow_merge: bool = False
    # Current directory of the session (hook payload `cwd`): base of relative paths.
    cwd: str | None = None


@dataclass(frozen=True, slots=True)
class Decision:
    decision: str
    reason: str

    @property
    def approved(self) -> bool:
        return self.decision == APPROVE


@dataclass(slots=True)
class _Check:
    problems: list[str] = field(default_factory=list)

    def block(self, reason: str) -> None:
        self.problems.append(reason)


# --- paths -----------------------------------------------------------------------------


def _resolve(raw: str, ctx: PolicyContext) -> str:
    value = raw.replace("$HOME", ctx.home).replace("${HOME}", ctx.home)
    if value == "~" or value.startswith("~/"):
        value = ctx.home + value[1:]
    if not os.path.isabs(value):
        value = os.path.join(ctx.cwd or ctx.worktree, value)
    return os.path.normpath(value)


def _within(path: str, root: str) -> bool:
    root = os.path.normpath(root)
    return path == root or path.startswith(root.rstrip("/") + "/")


def _sensitive_reason(path: str, ctx: PolicyContext) -> str | None:
    for rel in SENSITIVE_HOME_PATHS:
        if _within(path, os.path.join(ctx.home, rel)):
            return f"{path}: contiene credenziali"
    for private in ctx.private_dirs:
        if _within(path, private):
            return f"{path}: file riservati dell'orchestratore"
    if not _within(path, ctx.worktree) and os.path.basename(path).startswith(".env"):
        return f"{path}: file .env fuori dal worktree"
    return None


def matches_pattern(rel: str, pattern: str) -> bool:
    pattern = pattern.strip().lstrip("/")
    if not pattern:
        return False
    if pattern.endswith("/"):
        prefix = pattern.rstrip("/")
        return rel == prefix or rel.startswith(prefix + "/")
    if any(ch in pattern for ch in "*?["):
        return fnmatch.fnmatchcase(rel, pattern) or PurePosixPath(rel).match(pattern)
    return rel == pattern or rel.startswith(pattern + "/")


def is_agent_config(rel: str) -> bool:
    """Repo-relative path that configures the agent (Claude files or anything under `.pi/`)."""
    # Lowercased: macOS (APFS) is case-insensitive, `.PI/settings.json` is `.pi/settings.json`.
    rel = rel.lower()
    return rel in AGENT_CONFIG_FILES or rel == ".pi" or rel.startswith(".pi/")


def check_read(raw: str, ctx: PolicyContext, check: _Check) -> None:
    if reason := _sensitive_reason(_resolve(raw, ctx), ctx):
        check.block(f"lettura vietata: {reason}")


def check_write(raw: str, ctx: PolicyContext, check: _Check) -> None:
    if raw in ("/dev/null", "/dev/stdout", "/dev/stderr", "-"):
        return
    path = _resolve(raw, ctx)
    if reason := _sensitive_reason(path, ctx):
        check.block(f"scrittura vietata: {reason}")
        return
    if not _within(path, ctx.worktree):
        if any(_within(path, tmp) for tmp in ctx.temp_dirs):
            return
        check.block(f"scrittura fuori dal worktree: {path}")
        return
    rel = os.path.relpath(path, ctx.worktree)
    if rel == ".":
        check.block("il worktree stesso non si modifica")
    elif rel == ".git" or rel.startswith(".git/"):
        check.block("i metadati git del worktree non si toccano")
    elif rel.startswith(".mr-autofix/") and rel != RESULT_FILE or rel == ".mr-autofix":
        check.block(f"in .mr-autofix/ si scrive solo {RESULT_FILE}")
    elif os.path.basename(rel) == ".gitlab-ci.yml":
        check.block(".gitlab-ci.yml non si modifica (decisione: sempre vietato)")
    elif is_agent_config(rel):
        check.block(f"{rel} configura l'agente del repo: non si modifica")
    else:
        for pattern in ctx.denied_paths:
            if matches_pattern(rel, pattern):
                check.block(f"{rel} è tra i path vietati del repo ({pattern})")
                return


# --- shell -----------------------------------------------------------------------------


def _positionals(args: list[str]) -> list[str]:
    return [a for a in args if not a.startswith("-")]


def _check_git(cmd: SimpleCommand, ctx: PolicyContext, check: _Check) -> None:
    args = cmd.argv[1:]
    # Global options before the subcommand.
    while args and args[0].startswith("-"):
        opt = args[0]
        name, _, inline = opt.partition("=")
        value = inline or (args[1] if name in _GIT_GLOBAL_OPTS_WITH_VALUE and len(args) > 1 else "")
        if name == "-C" and not _within(_resolve(value, ctx), ctx.worktree):
            check.block(f"git -C fuori dal worktree: {value}")
        if name == "-c" and _GIT_CONFIG_FORBIDDEN_KEY.match(value.split("=", 1)[0]):
            check.block(f"git -c {value.split('=', 1)[0]} non è consentito")
        if name in ("--git-dir", "--work-tree"):
            check.block(f"git {name} non è consentito")
        args = args[2:] if name in _GIT_GLOBAL_OPTS_WITH_VALUE and not inline else args[1:]
    if not args:
        return
    sub, rest = args[0], args[1:]
    if sub in _FORBIDDEN_GIT:
        check.block(f"git {sub}: {_FORBIDDEN_GIT[sub]}")
    elif sub in _NETWORK_GIT:
        check.block(f"git {sub}: le operazioni di rete le fa l'orchestratore")
    elif sub == "merge" and not ctx.allow_merge:
        check.block("git merge: niente merge commit (fuori dal flusso conflitti)")
    elif sub == "checkout":
        if "--" in rest:
            return  # `git checkout [<tree-ish>] -- <paths>`: restoring files
        if any(a in ("-b", "-B", "--orphan", "--detach") for a in rest) or _positionals(rest):
            check.block("git checkout di un altro ref: resta sul worktree (usa `git restore`)")
    elif sub == "reset" and "--hard" in rest:
        targets = _positionals(rest)
        if any("/" in t or "@{" in t or t in ("FETCH_HEAD", "ORIG_HEAD") for t in targets):
            check.block("git reset --hard su un ref non locale")
    elif sub == "config":
        if any(a in _GIT_CONFIG_READ_OPTS for a in rest):
            return  # reading configuration is harmless
        if any(a in ("--global", "--system", "--file", "-f") for a in rest):
            check.block("git config fuori dal repository non è consentito")
        for key in _positionals(rest)[:1]:
            if _GIT_CONFIG_FORBIDDEN_KEY.match(key):
                check.block(f"git config {key}: remote/credenziali/alias non si toccano")
    elif sub == "commit" and any(a in ("--no-verify", "-n") for a in rest):
        check.block("git commit --no-verify: gli hook del repo vanno rispettati")
    elif sub == "clean" and any("x" in a.lstrip("-").lower() for a in rest if a.startswith("-")):
        check.block("git clean -x cancellerebbe anche .mr-autofix/")


def _url_hosts(args: list[str], spec: _HttpClientSpec) -> tuple[list[str], list[str]]:
    """(hosts contacted, files written) for curl/wget-like argv."""
    hosts: list[str] = []
    written: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        name, eq, inline = arg.partition("=")
        if arg.startswith("-"):
            takes_value = name in spec.value_opts and not eq
            value = inline if eq else (args[i + 1] if takes_value and i + 1 < len(args) else "")
            if name in spec.output_opts and value:
                written.append(value)
            if name == "--url" and value:
                hosts.append((urlsplit(value).hostname or "").lower())
            i += 2 if takes_value else 1
            continue
        if "://" in arg:
            hosts.append((urlsplit(arg).hostname or "").lower())
        elif _HOSTNAME_RE.match(arg):
            hosts.append(arg.split("/", 1)[0].split(":", 1)[0].lower())
        i += 1
    return hosts, written


def _host_allowed(host: str, ctx: PolicyContext) -> bool:
    return any(host == h or host.endswith("." + h) for h in ctx.registry_hosts)


def _check_http(cmd: SimpleCommand, ctx: PolicyContext, check: _Check) -> None:
    args = cmd.argv[1:]
    spec = _HTTP_CLIENT_SPECS.get(cmd.name, _GENERIC_HTTP)
    if forbidden := [a for a in args if a.partition("=")[0] in spec.forbidden_opts]:
        check.block(f"{cmd.name} {forbidden[0]}: opzione non consentita")
        return
    hosts, written = _url_hosts(args, spec)
    if not hosts:
        check.block(f"{cmd.name}: URL non riconosciuto, consentiti solo i registry pacchetti")
    for host in hosts:
        if not _host_allowed(host, ctx):
            check.block(f"{cmd.name} verso {host or '?'}: solo i registry pacchetti sono ammessi")
    for target in written:
        check_write(target, ctx, check)


def _is_recursive_rm(args: list[str]) -> bool:
    return any(
        a in ("--recursive", "-r", "-R")
        or (a.startswith("-") and not a.startswith("--") and "r" in a.lower())
        for a in args
    )


def _check_simple(cmd: SimpleCommand, ctx: PolicyContext, check: _Check) -> None:
    name, args = cmd.name, cmd.argv[1:]
    if cmd.elevated:
        check.block("sudo non è consentito")
    for target in cmd.redirects:
        check_write(target, ctx, check)
    # Any argument pointing at credentials is refused, whatever the command.
    for arg in cmd.argv[1:]:
        value = arg.partition("=")[2] if arg.startswith("-") and "=" in arg else arg
        if (
            value
            and not value.startswith("-")
            and (reason := _sensitive_reason(_resolve(value, ctx), ctx))
        ):
            check.block(f"{name}: accesso vietato a {reason}")
            break
    if name in _FORBIDDEN_COMMANDS:
        check.block(f"{name}: {_FORBIDDEN_COMMANDS[name]}")
    elif name in _REMOTE_SHELLS:
        check.block(f"{name}: connessioni remote non consentite")
    elif name == "git":
        _check_git(cmd, ctx, check)
    elif name in _HTTP_CLIENTS:
        _check_http(cmd, ctx, check)
    elif name in ("cd", "pushd"):
        target = _positionals(args)[:1]
        path = _resolve(target[0], ctx) if target else ctx.home
        if not _within(path, ctx.worktree) and not any(_within(path, t) for t in ctx.temp_dirs):
            check.block(f"{name} fuori dal worktree: {path}")
    elif name == "rm":
        targets = _positionals(args)
        recursive = _is_recursive_rm(args)
        for target in targets:
            check_write(target, ctx, check)
            if recursive and os.path.basename(_resolve(target, ctx)) not in BUILD_DIRS:
                check.block(f"rm -r ammesso solo su directory di build note, non su {target}")
    elif name in ("tee", "touch", "mkdir", "truncate", "chmod", "chown", "unlink", "rmdir"):
        positionals = _positionals(args)
        if name in ("chmod", "chown"):
            positionals = positionals[1:]
        for target in positionals:
            check_write(target, ctx, check)
    elif name in ("mv",):
        for target in _positionals(args):
            check_write(target, ctx, check)
    elif name in ("cp", "ln", "install", "rsync"):
        positionals = _positionals(args)
        if positionals:
            check_write(positionals[-1], ctx, check)
        if name == "rsync" and any(":" in p and not p.startswith("/") for p in positionals):
            check.block("rsync remoto non consentito")
    elif name == "dd":
        for arg in args:
            if arg.startswith("of="):
                check_write(arg[3:], ctx, check)
    elif name in ("sed", "perl") and any(a == "-i" or a.startswith("-i") for a in args):
        positionals = _positionals(args)
        for target in positionals[1:]:
            check_write(target, ctx, check)


def _decide_bash(command: str, ctx: PolicyContext) -> Decision:
    if not command.strip():
        return Decision(APPROVE, "comando vuoto")
    parsed = parse_command(command)
    if parsed.unparseable:
        return Decision(BLOCK, f"{parsed.unparseable}: riscrivi il comando in forma semplice")
    check = _Check()
    for cmd in parsed.commands:
        _check_simple(cmd, ctx, check)
    if check.problems:
        return Decision(BLOCK, "; ".join(dict.fromkeys(check.problems)))
    return Decision(APPROVE, "comando consentito")


# --- entry point -------------------------------------------------------------------------


# Tools whose `pattern` is a glob that may point outside the worktree.
_GLOB_TOOLS = frozenset({"Glob", "find"})


def decide_call(call: ToolCall, ctx: PolicyContext) -> Decision:
    if call.kind == "healthcheck":
        return Decision(APPROVE, "healthcheck")
    if not call.known:
        return Decision(BLOCK, f"tool sconosciuto per il driver {call.driver}: {call.name}")
    if call.kind == "mcp":
        return Decision(BLOCK, "i tool MCP non sono consentiti nelle sessioni MaRa")
    if call.kind == "shell":
        return _decide_bash(call.command, ctx)

    # Pi's relative paths are relative to the worktree, never to a hook `cwd`.
    path_ctx = replace(ctx, cwd=None) if call.driver == "pi" else ctx
    check = _Check()
    if call.kind == "write":
        if not call.paths:
            return Decision(BLOCK, f"{call.name} senza path")
        for target in call.paths:
            check_write(target, path_ctx, check)
    elif call.kind in ("read", "search", "list"):
        for target in call.paths:
            check_read(target, path_ctx, check)
        pattern = call.pattern
        if call.name in _GLOB_TOOLS and (pattern.startswith(("/", "~")) or "$HOME" in pattern):
            check_read(pattern.split("*", 1)[0] or "/", path_ctx, check)
    elif call.kind == "fetch":
        host = (urlsplit(call.url).hostname or "").lower()
        if not _host_allowed(host, ctx):
            check.block(f"{call.name} verso {host or '?'}: solo i registry pacchetti sono ammessi")

    if check.problems:
        return Decision(BLOCK, "; ".join(dict.fromkeys(check.problems)))
    return Decision(APPROVE, f"{call.name} consentito")


def decide(tool_name: str, tool_input: dict[str, Any], ctx: PolicyContext) -> Decision:
    """Claude Code entry point (kept for the existing callers and tests)."""
    return decide_call(normalize("claude", tool_name, tool_input), ctx)
