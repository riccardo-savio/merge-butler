from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_gitlab_client
from app.api.schemas import RepoOut, RepoUpdate, ScanSummaryOut
from app.config import get_settings
from app.db.session import get_db_session
from app.errors import ValidationError
from app.gitlab import GitLabClient
from app.repos import service

router = APIRouter(prefix="/api/repos", tags=["repos"])

# Fields that may be explicitly set to null (meaning "reset to default").
_NULLABLE_FIELDS = {"local_path", "autonomy_level", "test_command", "lint_command"}


@router.get("", response_model=list[RepoOut])
async def list_repos(db: AsyncSession = Depends(get_db_session)) -> list[RepoOut]:
    settings = get_settings()
    return [RepoOut.from_model(repo, settings) for repo in await service.list_repos(db)]


@router.post("/scan", response_model=ScanSummaryOut)
async def scan_repos(
    db: AsyncSession = Depends(get_db_session),
    gitlab: GitLabClient = Depends(get_gitlab_client),
) -> ScanSummaryOut:
    summary = await service.scan_repos(db, gitlab, get_settings())
    return ScanSummaryOut.from_summary(summary)


@router.patch("/{repo_id}", response_model=RepoOut)
async def update_repo(
    repo_id: int, body: RepoUpdate, db: AsyncSession = Depends(get_db_session)
) -> RepoOut:
    changes = body.model_dump(include=body.model_fields_set)
    for key, value in changes.items():
        if value is None and key not in _NULLABLE_FIELDS:
            raise ValidationError(f"{key} non può essere null")
    settings = get_settings()
    repo = await service.update_repo(db, repo_id, changes, settings)
    return RepoOut.from_model(repo, settings)
