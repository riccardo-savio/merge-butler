from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from loguru import logger


class AppError(Exception):
    """Base class for application-level errors mapped to HTTP responses."""

    status_code: int = 500
    code: str = "internal_error"

    def __init__(self, message: str, *, code: str | None = None, status_code: int | None = None):
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code


class NotFoundError(AppError):
    status_code = 404
    code = "not_found"


class InvalidPathError(AppError):
    status_code = 400
    code = "invalid_path"


class ValidationError(AppError):
    status_code = 400
    code = "validation_error"


class GitLabNotConfiguredError(AppError):
    status_code = 503
    code = "gitlab_not_configured"


class GitLabRequestError(AppError):
    """GitLab answered with an error or could not be reached after retries."""

    status_code = 502
    code = "gitlab_request_failed"

    def __init__(self, message: str, *, upstream_status: int | None = None):
        super().__init__(message)
        self.upstream_status = upstream_status


class GitLabAuthError(GitLabRequestError):
    """401/403 from GitLab: token missing scopes, expired or revoked."""

    code = "gitlab_auth_failed"


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _handle_app_error(_: Request, exc: AppError) -> JSONResponse:
        logger.warning("AppError {code}: {msg}", code=exc.code, msg=exc.message)
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message}},
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_invalid_request(_: Request, exc: RequestValidationError) -> JSONResponse:
        # Same envelope as AppError, one "query.status: Input should be ..." per field.
        message = "; ".join(
            f"{'.'.join(str(part) for part in err['loc'])}: {err['msg']}" for err in exc.errors()
        )
        return JSONResponse(
            status_code=422,
            content={"error": {"code": "invalid_request", "message": message}},
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled exception: {exc}", exc=exc)
        return JSONResponse(
            status_code=500,
            content={"error": {"code": "internal_error", "message": "Internal server error"}},
        )
