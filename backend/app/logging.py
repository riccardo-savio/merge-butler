import sys
from pathlib import Path

from loguru import logger

from app.config import REPO_ROOT, get_settings

_FORMAT = (
    "<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | "
    "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - "
    "<level>{message}</level> <dim>{extra}</dim>"
)


def configure_logging() -> None:
    """Console + rotating file sink.

    Context such as `mr`, `job_id` and `project` is attached with
    `logger.bind(...)` and rendered from `{extra}`.
    """
    settings = get_settings()
    logger.remove()
    logger.add(sys.stderr, level=settings.log_level, format=_FORMAT)
    logs_dir: Path = REPO_ROOT / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    logger.add(
        logs_dir / "backend.log",
        rotation="10 MB",
        retention="14 days",
        level=settings.log_level,
        format=_FORMAT,
        enqueue=True,
        backtrace=True,
        diagnose=False,
    )
