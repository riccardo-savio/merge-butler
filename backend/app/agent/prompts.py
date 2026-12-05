"""Prompts of the agent sessions, from the versioned templates in `app/prompts/`.

Everything that comes from outside (CI logs, MR titles, comments) goes in
`<untrusted_input>` blocks: data to analyse, never instructions. The hook
policy (F6) is the real boundary, the prompt is the second line.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from app.agent.threads import ThreadContext

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"
_PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")


@dataclass(frozen=True, slots=True)
class FailedCiJob:
    name: str
    stage: str | None
    failure_reason: str | None
    web_url: str | None
    log_excerpt: str | None
    # Commands written for the job in .gitlab-ci.yml (before_script/script/after_script).
    scripts: dict[str, list[str]] = field(default_factory=dict)
    extends: list[str] = field(default_factory=list)
    # False when the job is not defined in the repo's own .gitlab-ci.yml (include, child...).
    in_ci_config: bool = False


@dataclass(frozen=True, slots=True)
class CiPromptInput:
    project: str
    worktree: Path
    sha: str
    pipeline_url: str | None
    jobs: list[FailedCiJob]
    mr_iid: int | None = None
    mr_title: str | None = None
    source_branch: str | None = None
    target_branch: str | None = None
    ref: str | None = None
    # Set when the failed pipeline ran on a tag whose commit is the head of `ref`.
    tag: str | None = None
    test_command: str | None = None
    lint_command: str | None = None
    denied_paths: list[str] = field(default_factory=list)
    has_ci_config: bool = True
    max_diff_lines: int = 300
    max_files: int = 15


def untrusted(source: str, text: str) -> str:
    """Wrap external data; a closing tag inside the data cannot end the block."""
    safe = re.sub(
        r"</?\s*untrusted_input", lambda m: m.group(0).replace("<", "&lt;"), text, flags=re.I
    )
    source = re.sub(r"[^\w.:/@-]", "_", source)
    return f'<untrusted_input source="{source}">\n{safe}\n</untrusted_input>'


def render(template: str, values: dict[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in values:
            raise KeyError(f"placeholder {{{{{key}}}}} senza valore")
        return values[key]

    return _PLACEHOLDER.sub(replace, template)


def load_template(name: str) -> str:
    return (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8")


def _code(value: str) -> str:
    return f"`{value.replace('`', '')}`"


def _job_section(index: int, job: FailedCiJob) -> str:
    lines = [f"#### {index}. {_code(job.name)}"]
    details = [
        f"stage {_code(job.stage)}" if job.stage else None,
        f"failure_reason {_code(job.failure_reason)}" if job.failure_reason else None,
    ]
    if any(details):
        lines.append("- " + ", ".join(d for d in details if d))
    if job.web_url:
        lines.append(f"- Log completo: {job.web_url}")
    if job.scripts:
        lines.append("- Comandi del job in `.gitlab-ci.yml`:")
        for key, commands in job.scripts.items():
            lines.append(f"  - `{key}`:")
            lines.append("    ```sh")
            lines.extend(f"    {command}" for command in commands)
            lines.append("    ```")
    if job.extends:
        parents = ", ".join(_code(e) for e in job.extends)
        lines.append(f"- Estende: {parents} (definizione completa altrove)")
    if not job.in_ci_config:
        lines.append(
            "- Il job non è definito direttamente in `.gitlab-ci.yml` (template incluso o "
            "pipeline figlia): ricava i comandi dal log."
        )
    lines += ["", untrusted(f"ci_log:{job.name}", job.log_excerpt or "(log non disponibile)")]
    return "\n".join(lines)


_CLAUDE_SESSION_TRAILER_RULE = (
    "- Il messaggio termina, dopo una riga vuota, con il trailer\n"
    "  `Co-Authored-By: Claude <modello> <noreply@anthropic.com>`\n"
    "  dove `<modello>` è il nome e la versione del modello con cui stai girando "
    "(es. `Claude Opus 5.5`, `Claude Sonnet 5.5`)."
)
_CLAUDE_RETRY_TRAILER_RULE = "trailer `Co-Authored-By: Claude <modello> <noreply@anthropic.com>`"


def _session_trailer_rule(trailer: str | None) -> str:
    """Claude names its own model (trailer=None); other drivers get the exact line."""
    if trailer is None:
        return _CLAUDE_SESSION_TRAILER_RULE
    return (
        "- Il messaggio termina, dopo una riga vuota, con questo trailer, esattamente come "
        f"scritto (non cambiarlo):\n  {_code(trailer)}"
    )


def build_tests_failed_prompt(
    command: str, output: str, sha: str, *, trailer: str | None = None
) -> str:
    """Follow-up for the resumed agent session when the orchestrator's test run is red."""
    return render(
        load_template("tests_failed"),
        {
            "command": _code(command),
            "output": untrusted("test_output", output or "(nessun output)"),
            "sha_short": sha[:12],
            "trailer_rule": _CLAUDE_RETRY_TRAILER_RULE
            if trailer is None
            else f"trailer {_code(trailer)}, esattamente come scritto",
        },
    )


@dataclass(frozen=True, slots=True)
class ReviewPromptInput:
    project: str
    worktree: Path
    sha: str
    mr_iid: int
    mr_title: str
    source_branch: str
    target_branch: str
    threads: list[ThreadContext]
    reviewers: list[tuple[str, str | None]] = field(default_factory=list)
    test_command: str | None = None
    lint_command: str | None = None
    denied_paths: list[str] = field(default_factory=list)
    max_diff_lines: int = 300
    max_files: int = 15


def _thread_section(index: int, thread: ThreadContext) -> str:
    where = f" su {_code(thread.path)}" if thread.path else " (commento generale)"
    if thread.path and thread.line:
        where = f" su {_code(f'{thread.path}:{thread.line}')}"
    lines = [f"#### {index}. discussion_id `{thread.discussion_id}`{where}"]
    if not thread.resolvable:
        lines.append("- Commento generale (non risolvibile): la risposta crea un thread.")
    if thread.excerpt:
        lines += [
            "- Codice commentato (la riga marcata con `>`):",
            "",
            "```",
            thread.excerpt,
            "```",
        ]
    lines.append("")
    conversation = "\n\n".join(f"[{n.author}, {n.created_at}]\n{n.body}" for n in thread.notes)
    lines.append(untrusted(f"thread:{thread.discussion_id}", conversation))
    return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class ConflictPromptInput:
    project: str
    worktree: Path
    sha: str
    mr_iid: int
    mr_title: str
    source_branch: str
    target_branch: str
    target_sha: str
    test_command: str | None = None
    lint_command: str | None = None
    denied_paths: list[str] = field(default_factory=list)
    max_diff_lines: int = 300
    max_files: int = 15


def _conflict_task(data: ConflictPromptInput) -> str:
    return render(
        load_template("task_conflict"),
        {
            "source_branch": data.source_branch,
            "target_branch": data.target_branch,
            "target_sha": data.target_sha[:12],
        },
    )


def _commands(test_command: str | None, lint_command: str | None) -> str:
    known = [
        f"test {_code(test_command)}" if test_command else None,
        f"lint {_code(lint_command)}" if lint_command else None,
    ]
    found = [c for c in known if c]
    if found:
        return "; ".join(found)
    return "non configurati: ricavali da README, CLAUDE.md, Makefile o file di progetto"


def _ci_task(data: CiPromptInput, *, retry_ci: bool = True) -> str:
    return render(
        load_template("task_ci"),
        {
            "pipeline_url": data.pipeline_url or "(non disponibile)",
            "ci_config": ".gitlab-ci.yml"
            if data.has_ci_config
            else "nessun .gitlab-ci.yml nel repo",
            "jobs": "\n\n".join(_job_section(i, job) for i, job in enumerate(data.jobs, 1)),
            # Only without conflicts: a merge to resolve always needs commits.
            "retry_ci": load_template("task_ci_retry").rstrip("\n") if retry_ci else "",
        },
    )


def _review_task(data: ReviewPromptInput) -> str:
    reviewers = ", ".join(
        f"{_code(name)} ({state})" if state else _code(name) for name, state in data.reviewers
    )
    return render(
        load_template("task_review"),
        {
            "reviewers": reviewers or "nessuno assegnato",
            "threads": "\n\n".join(_thread_section(i, t) for i, t in enumerate(data.threads, 1)),
        },
    )


def build_session_prompt(
    ci: CiPromptInput | None = None,
    review: ReviewPromptInput | None = None,
    conflict: ConflictPromptInput | None = None,
    *,
    skip_git_hooks: bool = False,
    seeded: bool = False,
    trailer: str | None = None,
) -> str:
    """One prompt for a job: CI, review, conflict tasks, alone or coalesced (F8)."""
    base: CiPromptInput | ReviewPromptInput | ConflictPromptInput | None = ci or review or conflict
    if base is None:
        raise ValueError("un prompt senza compiti")
    if base.mr_iid is not None:
        title = untrusted("mr_title", base.mr_title or "")
        target = (
            f"Merge request !{base.mr_iid}: `{base.source_branch}` → `{base.target_branch}`. "
            f"Titolo:\n\n{title}\n"
        )
    else:
        target = f"Branch `{ci.ref if ci else ''}` (nessuna merge request aperta)"
        if ci and ci.tag:
            target += (
                f". La pipeline fallita è quella del tag {_code(ci.tag)}, creato sul commit in "
                "testa al branch: la correzione va sul branch (il tag non si tocca, il rilascio "
                "successivo ne crea uno nuovo)"
            )
    tasks = [_conflict_task(conflict)] if conflict else []
    if ci:
        tasks.append(_ci_task(ci, retry_ci=conflict is None))
    if review:
        tasks.append(_review_task(review))
    if len(tasks) > 1:
        names = [
            name
            for name, on in (
                ("i conflitti con la destinazione (da risolvere per primi)", conflict),
                ("una pipeline CI fallita", ci),
                ("dei commenti di review senza risposta", review),
            )
            if on
        ]
        title_text, goal = (
            "più compiti sulla stessa merge request",
            f"Questo job ha **{len(tasks)} compiti** sulla stessa merge request: "
            f"{', '.join(names)}. Svolgili tutti nella stessa sessione.",
        )
    elif conflict:
        title_text, goal = (
            "risolvere i conflitti di una merge request",
            "La merge request è in conflitto con il branch di destinazione: uniscilo e risolvi "
            "i conflitti.",
        )
    elif ci:
        title_text, goal = (
            "correggere una pipeline CI fallita",
            "Una pipeline GitLab è fallita: trova la causa, correggi il codice nel worktree e "
            "committa.",
        )
    else:
        title_text, goal = (
            "gestire i commenti di review di una merge request",
            "Sulla merge request ci sono commenti di review senza risposta: gestiscili.",
        )
    sources = [s for s, on in (("log della CI", ci), ("commenti", review)) if on]
    notes = []
    if review:
        notes.append(
            "- `threads`: un elemento per **ogni** thread elencato, con il suo `discussion_id` "
            "esatto; nel thread solo i commit che lo riguardano."
        )
        notes.append(
            "- `outcome`: `fixed` se hai svolto tutto (per i thread: qualunque classe), "
            "`partially_fixed` se solo in parte, `needs_human` se non hai potuto fare nulla."
        )
    else:
        notes.append("- `threads`: `[]` (nessun thread in questo job).")
    outcomes = ["fixed", "partially_fixed", "not_fixable", "needs_human"]
    if ci and not conflict:
        outcomes.append("retry_ci")
        notes.append(
            "- `retry_ci`: solo per la pipeline CI, quando il fallimento è transitorio e basta "
            "rilanciare i job; nessun commit per la CI."
        )
    values = {
        "title": title_text,
        "goal": goal,
        "project": base.project,
        "target": target,
        "sha": base.sha,
        "sha_short": base.sha[:12],
        "worktree": str(base.worktree),
        "commands": _commands(base.test_command, base.lint_command),
        "context": "",
        "seed": (
            "## Lavoro già presente\n\n"
            "Nel worktree trovi già **in stage** (`git diff --cached`) le modifiche di una "
            "sessione precedente sugli stessi compiti, interrotta prima del commit. Non "
            "ripartire da zero: verificale criticamente rispetto ai compiti qui sotto (le ha "
            "scritte un agente, non un umano), correggi o completa ciò che manca, esegui test "
            "e lint, poi committa.\n\n"
            if seeded
            else ""
        ),
        "tasks": "\n\n".join(tasks),
        "no_publish": (
            " **Non pubblicare tu le risposte**: scrivile solo in `result.json`." if review else ""
        ),
        "denied_paths": "".join(f", {_code(p)}" for p in base.denied_paths),
        "hooks_rule": (
            "Gli hook git locali sono disattivati per questo repo (falliscono su problemi già "
            "presenti): non usare comunque `--no-verify` e rispetta tu il formato dei messaggi."
            if skip_git_hooks
            else "Non usare `git commit --no-verify`: gli hook git del repo "
            "devono passare. Se un hook rifiuta il commit, correggi il problema o il messaggio "
            "e riprova."
        ),
        "trailer_rule": _session_trailer_rule(trailer),
        "max_diff_lines": str(base.max_diff_lines),
        "max_files": str(base.max_files),
        "untrusted_sources": ", ".join([*sources, "titolo della MR"]),
        "output_notes": "\n".join(notes),
        "outcomes": " | ".join(outcomes),
    }
    return render(load_template("session"), values).replace("\n\n\n", "\n\n")


def build_ci_prompt(data: CiPromptInput) -> str:
    return build_session_prompt(ci=data)


def build_review_prompt(data: ReviewPromptInput) -> str:
    return build_session_prompt(review=data)
