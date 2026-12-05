"""Best-effort parsing of Bash tool commands for the policy engine (F6).

Not a full shell parser: it splits a command line into simple commands
(on `;`, `&&`, `||`, `|`, `&`, newlines, `$(...)`, backticks), unwraps
`bash -c '...'`-style wrappers, `env`/`sudo`/`time`/`nohup` prefixes and
`VAR=value` assignments, and collects output redirections. Anything it
cannot tokenize is reported as unparseable so the policy can block it.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field

_SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh"})
_PREFIX_COMMANDS = frozenset({"env", "time", "nohup", "nice", "command", "exec", "xargs"})
_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
MAX_DEPTH = 3


@dataclass(slots=True)
class SimpleCommand:
    argv: list[str]
    # Files written by `>`, `>>`, `2>`, `&>` redirections.
    redirects: list[str] = field(default_factory=list)
    # True when the command ran with elevated privileges (sudo/doas prefix).
    elevated: bool = False

    @property
    def name(self) -> str:
        return self.argv[0].rsplit("/", 1)[-1] if self.argv else ""


@dataclass(slots=True)
class ParsedCommand:
    commands: list[SimpleCommand]
    unparseable: str | None = None


_SEPARATORS = frozenset({";", "&", "|", "||", "&&", "|&", ";;", "\n", "(", ")"})


def _split_segments(command: str) -> tuple[list[str], list[list[str]]]:
    """(substituted sub-commands, token lists of the top-level simple commands)."""
    substitutions = [
        part for sub in re.findall(r"\$\(([^()]*)\)|`([^`]*)`", command) for part in sub if part
    ]
    flattened = re.sub(r"\$\([^()]*\)|`[^`]*`", " __SUBST__ ", command)
    lexer = shlex.shlex(flattened, posix=True, punctuation_chars=";&|\n<>()")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    segments: list[list[str]] = []
    current: list[str] = []
    for token in lexer:
        if token in _SEPARATORS or (token and set(token) <= set(";&|\n()")):
            if current:
                segments.append(current)
            current = []
        else:
            current.append(token)
    if current:
        segments.append(current)
    return substitutions, segments


def _strip_prefixes(argv: list[str]) -> tuple[list[str], bool]:
    elevated = False
    while argv:
        head = argv[0].rsplit("/", 1)[-1]
        if _ASSIGNMENT_RE.match(argv[0]):
            argv = argv[1:]
        elif head in ("sudo", "doas"):
            elevated = True
            argv = argv[1:]
            while argv and argv[0].startswith("-"):
                argv = argv[1:]
        elif head in _PREFIX_COMMANDS:
            argv = argv[1:]
            while argv and (argv[0].startswith("-") or _ASSIGNMENT_RE.match(argv[0])):
                argv = argv[1:]
        else:
            break
    return argv, elevated


def _extract_redirects(tokens: list[str]) -> tuple[list[str], list[str]]:
    """Split words from redirections; returns (argv, files written)."""
    words: list[str] = []
    written: list[str] = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token and set(token) <= set("<>&"):
            target = tokens[i + 1] if i + 1 < len(tokens) else ""
            # `>`, `>>`, `&>`, `>|` write a file; `>&1`-style duplicates a descriptor.
            if ">" in token and not (token.endswith("&") and target.isdigit()):
                written.append(target)
            i += 2
            continue
        # A file descriptor number glued before a redirection: `2>file`.
        if token.isdigit() and i + 1 < len(tokens) and tokens[i + 1][:1] in "<>":
            i += 1
            continue
        words.append(token)
        i += 1
    return words, written


def parse_command(command: str, depth: int = 0) -> ParsedCommand:
    if depth > MAX_DEPTH:
        return ParsedCommand([], unparseable="comando annidato troppo in profondità")
    try:
        substitutions, segments = _split_segments(command)
    except ValueError as exc:
        return ParsedCommand([], unparseable=f"comando non analizzabile ({exc})")
    result = ParsedCommand([])
    for sub in substitutions:
        nested = parse_command(sub, depth + 1)
        if nested.unparseable:
            return nested
        result.commands.extend(nested.commands)
    for tokens in segments:
        argv, redirects = _extract_redirects(tokens)
        argv, elevated = _strip_prefixes(argv)
        if not argv and not redirects:
            continue
        name = argv[0].rsplit("/", 1)[-1] if argv else ""
        if name in _SHELLS and "-c" in argv[1:]:
            idx = argv.index("-c")
            if idx + 1 < len(argv):
                nested = parse_command(argv[idx + 1], depth + 1)
                if nested.unparseable:
                    return nested
                for cmd in nested.commands:
                    cmd.elevated = cmd.elevated or elevated
                result.commands.extend(nested.commands)
                continue
        result.commands.append(SimpleCommand(argv, redirects, elevated))
    return result
