"""Owner-only scheduling for local morning briefs."""

from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from src.api.security import require_settings_write_auth
from src.scheduled_research.models import ScheduledResearchJob
from src.scheduled_research.store import DuplicateJobError


class PremarketRequest(BaseModel):
    """Source files are local to the Vibe runtime, never supplied by a request."""

    model_config = ConfigDict(extra="forbid", strict=True)
    project_id: str
    watchlist: list[str] = Field(default_factory=list, max_length=50)
    include_portfolio: bool = False


def register(
    app: FastAPI,
    auth: Callable[..., Any],
    response_model: type[BaseModel],
    job_to_response: Callable[[ScheduledResearchJob], BaseModel],
) -> None:
    """Mount morning briefs with the same job response as other scheduled runs.

    Args:
        app: FastAPI application.
        auth: Scheduled research authorization dependency.
        response_model: Public scheduled run schema.
        job_to_response: Convert a stored job to its public response.
    """

    @app.post(
        "/scheduled-runs/premarket",
        response_model=response_model,
        status_code=201,
        dependencies=[Depends(auth), Depends(require_settings_write_auth)],
    )
    def schedule_premarket(request: PremarketRequest) -> BaseModel:
        from src.premarket.schedule import enable

        try:
            job = enable(
                request.project_id,
                request.watchlist,
                include_portfolio=request.include_portfolio,
            )
        except DuplicateJobError as exc:
            raise HTTPException(409, "该项目已启用盘前简报") from exc
        except (ValueError, KeyError, OSError) as exc:
            raise HTTPException(422, "请检查项目、自选代码及定时服务状态") from exc
        return job_to_response(job)
