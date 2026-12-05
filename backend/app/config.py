from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]

AutonomyLevel = Literal["observe", "propose", "push", "full"]


def _split_csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Server
    host: str = Field(default="127.0.0.1")
    port: int = Field(default=8002)
    log_level: str = Field(default="INFO")
    cors_origins: str = Field(
        default="http://localhost:3000,http://127.0.0.1:3000",
        description="Comma-separated list of allowed CORS origins (no wildcards).",
    )

    # DB
    database_url: str = Field(default=f"sqlite+aiosqlite:///{REPO_ROOT / 'mr_autofix.db'}")

    # GitLab. The token is a SecretStr so it never ends up in reprs or logs.
    gitlab_url: str = Field(default="https://gitlab.com")
    gitlab_token: SecretStr = Field(default=SecretStr(""))
    gitlab_max_concurrency: int = Field(default=4, description="Max in-flight GitLab requests.")
    gitlab_max_retries: int = Field(default=4, description="Retries on 429/5xx/network errors.")
    gitlab_timeout_sec: float = Field(default=30.0)

    # Repo discovery (F1)
    repo_roots: str = Field(default="~/projects", description="Comma-separated root folders.")

    # Poller (F2)
    poller_enabled: bool = Field(default=True, description="Start the poll loops at startup.")
    todos_poll_seconds: int = Field(default=60)
    reconcile_poll_seconds: int = Field(default=300)
    branch_pipelines_poll_seconds: int = Field(default=300)
    branch_pipelines_lookback_hours: int = Field(default=72)
    branch_pipelines_exclude: str = Field(
        default="",
        description=(
            "Comma-separated fnmatch patterns of branches never watched by F2c "
            "(e.g. environment branches); empty: every unprotected branch is watched."
        ),
    )
    general_notes_lookback_hours: int = Field(
        default=72,
        description=(
            "Before the first completed job on an MR, general (non-resolvable) comments "
            "count as active only if newer than this (F4)."
        ),
    )
    enable_conflict_fix: bool = Field(default=False, description="Optional F2b/step 12 flow.")

    # CI triage (F3.1-4)
    ci_triage_poll_seconds: int = Field(default=60)
    ci_gate_job_patterns: str = Field(
        default="",
        description=(
            "Comma-separated fnmatch patterns of CI jobs that fail on purpose until a "
            "human acts (e.g. MR approval): never sent to the agent nor retried."
        ),
    )

    # Hooks and policy (F6)
    hooks_base_url: str = Field(
        default="", description="Base URL the hook scripts call; default http://127.0.0.1:<port>."
    )
    hook_timeout_sec: int = Field(default=30, description="Max wait of a hook script on the API.")
    run_dir: str = Field(
        default="", description="Per-job hook scripts and tokens; default <repo>/run (gitignored)."
    )
    package_registry_hosts: str = Field(
        default=(
            "pypi.org,files.pythonhosted.org,registry.npmjs.org,registry.yarnpkg.com,"
            "proxy.golang.org,sum.golang.org,crates.io,static.crates.io,index.crates.io,"
            "repo1.maven.org,repo.maven.apache.org,plugins.gradle.org,rubygems.org,api.nuget.org"
        ),
        description="Only hosts curl/wget/WebFetch may reach from an agent session (F6).",
    )

    # Agent sessions (F5)
    max_parallel_sessions: int = Field(default=2)
    session_timeout_min: float = Field(default=20)
    max_turns: int = Field(default=60)
    agent_driver: Literal["claude", "pi"] = Field(
        default="pi",
        description="Headless coding agent CLI that runs the sessions (`claude` must be set).",
    )
    claude_bin: str = Field(default="claude", description="Claude Code CLI executable.")
    claude_model: str = Field(
        default="", description="Passed with --model (alias or full name); empty = CLI default."
    )
    pi_bin: str = Field(default="pi", description="Pi CLI executable.")
    pi_provider: str = Field(default="", description="Pi provider name (built-in or custom).")
    pi_model: str = Field(default="", description="Pi model id.")
    pi_base_url: str = Field(
        default="",
        description="If set, MaRa defines a custom Pi provider with this base URL (models.json).",
    )
    pi_api: str = Field(default="openai-completions", description="API of the custom Pi provider.")
    pi_api_key_env: str = Field(
        default="",
        description="Name of the env var holding the provider API key (never the key itself).",
    )
    pi_thinking: str = Field(default="", description="Optional Pi thinking level.")
    pi_context_window: int | None = Field(
        default=None, description="Optional context window of the custom Pi model."
    )
    pi_max_tokens: int | None = Field(
        default=None, description="Optional max output tokens of the custom Pi model."
    )
    pi_env_passthrough: str = Field(
        default="",
        description="Comma-separated env var names forwarded to Pi sessions (never GitLab ones).",
    )
    planner_poll_seconds: int = Field(default=60)

    # Verification and autonomy (F7)
    max_diff_lines: int = Field(default=300)
    max_files: int = Field(default=15)
    default_autonomy: AutonomyLevel = Field(default="push")
    protected_branch_patterns: str = Field(default="main")
    test_timeout_min: float = Field(
        default=15, description="Max duration of the orchestrator's run of the test command."
    )
    desktop_notifications: bool = Field(
        default=True, description="macOS notification for needs_human and pushes (F9)."
    )

    # Guardrails (F8)
    max_jobs_per_mr_per_day: int = Field(default=5)
    include_draft_mrs: bool = Field(default=True)
    mark_todos_done: bool = Field(default=False)
    quiet_hours: str = Field(default="", description="e.g. '22-07'; empty disables them.")
    worktree_ttl_days: int = Field(default=7)
    worktree_cleanup_poll_seconds: int = Field(default=3600)
    rerequest_review: bool = Field(
        default=True,
        description="After a push on an MR, ask again the reviewers who already reviewed.",
    )
    bot_reply_prefix: str = Field(
        default="",
        description="Visible prefix of the published replies; empty by decision 2. The "
        "invisible <!-- mr-autofix --> marker is always added.",
    )

    @property
    def gitlab_configured(self) -> bool:
        return bool(self.gitlab_url and self.gitlab_token.get_secret_value())

    @property
    def gitlab_api_url(self) -> str:
        return f"{self.gitlab_url.rstrip('/')}/api/v4"

    @property
    def cors_origins_list(self) -> list[str]:
        return _split_csv(self.cors_origins)

    @property
    def repo_roots_list(self) -> list[Path]:
        return [Path(p).expanduser().resolve() for p in _split_csv(self.repo_roots)]

    @property
    def protected_branch_patterns_list(self) -> list[str]:
        return _split_csv(self.protected_branch_patterns)

    @property
    def hooks_url(self) -> str:
        return (self.hooks_base_url or f"http://127.0.0.1:{self.port}").rstrip("/")

    @property
    def run_path(self) -> Path:
        return Path(self.run_dir).expanduser().resolve() if self.run_dir else REPO_ROOT / "run"

    @property
    def package_registry_hosts_set(self) -> frozenset[str]:
        return frozenset(h.lower() for h in _split_csv(self.package_registry_hosts))

    @property
    def branch_pipelines_exclude_list(self) -> list[str]:
        return _split_csv(self.branch_pipelines_exclude)

    @property
    def ci_gate_job_patterns_list(self) -> list[str]:
        return _split_csv(self.ci_gate_job_patterns)


@lru_cache
def get_settings() -> Settings:
    return Settings()
