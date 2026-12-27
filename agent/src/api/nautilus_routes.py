"""Authenticated one-time binding, recovery and local backfill."""

from collections.abc import Callable
from datetime import date
from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, field_validator

from src.api.security import require_settings_write_auth
from src.nautilus_daily.contract import Invalid, Record
from src.nautilus_daily.service import enable, missed_days, preview, replay_day
from src.scheduled_research.store import DuplicateJobError, default_store


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project_id: str
    series: str
    explain: bool = False
    local_rules: bool = False
    daily_model: bool = False
    wait_for_source: bool = False


class Backfill(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    research_date: date
    supplement: bool = False

    @field_validator("research_date", mode="before")
    @classmethod
    def calendar_date(cls, value: object) -> date:
        """Accept only the explicit UTC calendar day shown in the preview."""
        if isinstance(value, str):
            day = date.fromisoformat(value)
            if day.isoformat() == value:
                return day
        raise ValueError("Expected YYYY-MM-DD")


def register(app: FastAPI, auth: Callable[..., Any]) -> None:
    """Mount owner-only changes beside Schedule review."""
    write = [Depends(auth), Depends(require_settings_write_auth)]

    @app.post("/scheduled-runs/nautilus/preview", dependencies=write)
    def check(selection: Selection) -> Record:
        try:
            return preview(
                selection.project_id,
                selection.series,
                explain=selection.explain,
                local_rules=selection.local_rules,
                daily_model=selection.daily_model,
                wait_for_source=selection.wait_for_source,
            )
        except Invalid as exc:
            raise HTTPException(422, str(exc)) from exc
        except (OSError, KeyError, ValueError, RuntimeError) as exc:
            raise HTTPException(
                422, "请检查项目、发布目录、研究序列和模型授权"
            ) from exc

    @app.post("/scheduled-runs/nautilus/confirm", dependencies=write)
    def confirm(plan: Record) -> Record:
        try:
            job = enable(plan)
        except DuplicateJobError as exc:
            raise HTTPException(409, "该项目已绑定此序列") from exc
        except (OSError, KeyError, TypeError, ValueError, RuntimeError) as exc:
            raise HTTPException(422, "绑定不可用或已变化，请重新预览") from exc
        return {"id": job.id, "project_id": job.project_id, "paused": job.paused}

    @app.get("/scheduled-runs/{job_id}/nautilus", dependencies=[Depends(auth)])
    def missing(job_id: str) -> list[str]:
        job = default_store().get(job_id)
        if not job or not job.is_nautilus_review:
            raise HTTPException(404)
        return missed_days(job)

    @app.post("/scheduled-runs/{job_id}/nautilus/run", dependencies=write)
    def run_latest(job_id: str) -> Record:
        try:
            return replay_day(job_id, None)
        except Invalid as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/scheduled-runs/{job_id}/nautilus", dependencies=write)
    def recover(job_id: str, request: Backfill) -> Record:
        try:
            return replay_day(
                job_id, request.research_date, supplement=request.supplement
            )
        except Invalid as exc:
            raise HTTPException(409, str(exc)) from exc
