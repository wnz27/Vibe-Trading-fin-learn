"""Project owner actions, deliberately absent from chat tools and scheduled research."""

from contextlib import contextmanager
from typing import Any, Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.evidence.index import Unavailable
from src.experiments.planning import public_text
from src.experiments.service import Experiment, create
from src.nautilus_daily.contract import Invalid


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    question: str = Field(min_length=1, max_length=1000)
    filed_reference: str | None = Field(None, max_length=120)
    snapshot_id: str | None = Field(None, pattern="^[0-9a-f]{64}$")
    snapshots: list[str] | None = Field(None, max_length=2)
    start: int | None = None
    end: int | None = None
    cutoff: int | None = None


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=1)
    fingerprint: str = Field(pattern="^[0-9a-f]{64}$")


class Revision(Selection):
    question: str = Field(min_length=1, max_length=1000)
    parameters: dict[str, str | int]
    reason: str = Field(min_length=1, max_length=200)
    snapshots: list[str] | None = Field(None, max_length=2)


class Approval(Selection):
    confirm: bool

    @field_validator("confirm")
    @classmethod
    def explicit_approval(cls, value: bool) -> bool:
        if not value:
            raise ValueError("Explicit offline approval required")
        return value


class Run(Selection):
    run_id: str = Field(pattern="^run_[a-f0-9]{32}$")


class Note(Run):
    path_id: Literal["BTC-A", "BTC-B", "ETH-A", "ETH-B"]
    sequence: int = Field(gt=0)
    text: str = Field(min_length=1, max_length=2000)


@contextmanager
def _errors():
    try:
        yield
    except KeyError:
        raise HTTPException(404, "Experiment or project not found") from None
    except Invalid as exc:
        raise HTTPException(409, str(exc)) from None
    except Unavailable:
        raise HTTPException(503, "Evidence index unavailable") from None
    except (OSError, ValueError, TypeError):
        raise HTTPException(409, "Invalid or unavailable experiment records") from None


def register_experiment_routes(app: FastAPI, require_auth: Any, require_write_auth: Any) -> None:
    """Attach project reads and explicit owner-only offline actions."""
    router = APIRouter(prefix="/api/projects/{project_id}/experiments")
    read, write = [Depends(require_auth)], [Depends(require_write_auth)]

    @router.post("", dependencies=write)
    def draft(project_id: str, body: Draft) -> dict:
        with _errors():
            return create(project_id, **body.model_dump(exclude_none=True))

    @router.get("/sources/{revision_id}", dependencies=read)
    def source(project_id: str, revision_id: str) -> dict:
        with _errors():
            projects = Experiment(project_id, "index").projects
            note = projects.get_revision(revision_id)
            if not note or note.project_id != project_id:
                raise KeyError
            public_text(note.subject + "\n" + note.content)
            return dict(
                revision_id=revision_id, identity_hash=note.identity_hash, subject=note.subject, content=note.content
            )

    @router.get("/{experiment_id}", dependencies=read)
    def detail(project_id: str, experiment_id: str, revision: int | None = None, run_id: str | None = None) -> dict:
        with _errors():
            return Experiment(project_id, experiment_id).detail(revision, run_id)

    @router.get("", dependencies=read)
    def listing(project_id: str) -> dict:
        with _errors():
            return Experiment(project_id, "index").listing()

    @router.post("/{experiment_id}/revise", dependencies=write)
    def revise(project_id: str, experiment_id: str, body: Revision) -> dict:
        with _errors():
            return Experiment(project_id, experiment_id).revise(**body.model_dump(exclude_none=True))

    @router.post("/{experiment_id}/discard", dependencies=write)
    def discard(project_id: str, experiment_id: str, body: Selection) -> dict:
        with _errors():
            return Experiment(project_id, experiment_id).discard(**body.model_dump())

    @router.post("/{experiment_id}/confirm", dependencies=write)
    def confirm(project_id: str, experiment_id: str, body: Approval) -> dict:
        with _errors():
            return Experiment(project_id, experiment_id).confirm(body.revision, body.fingerprint)

    @router.post("/{experiment_id}/notes", dependencies=write)
    def notes(project_id: str, experiment_id: str, body: Note) -> dict:
        with _errors():
            return Experiment(project_id, experiment_id).apply_run_action("notes", **body.model_dump())

    @router.post("/{experiment_id}/{action}", dependencies=write)
    def run(project_id: str, experiment_id: str, action: Literal["restore", "reproduce"], body: Run) -> dict:
        with _errors():
            return Experiment(project_id, experiment_id).apply_run_action(action, **body.model_dump())

    @router.get("/{experiment_id}/runs/{run_id}/bars", dependencies=read)
    def bars(project_id: str, experiment_id: str, run_id: str, instrument: str) -> dict:
        with _errors():
            return Experiment(project_id, experiment_id).bars(run_id, instrument)

    app.include_router(router)
