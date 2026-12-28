"""P4 project owner actions. The admission check is strictly read-only."""

from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, FastAPI
from pydantic import BaseModel, ConfigDict, Field

from src.api.experiment_routes import Approval, Selection, _errors
from src.validations.service import Validation


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    experiment_id: str = Field(pattern="^exp_[a-f0-9]{16}$")
    revision: int = Field(ge=1)
    run_id: str = Field(pattern="^run_[a-f0-9]{32}$")
    report_revision: str = Field(min_length=1, max_length=100)


class Revision(Selection):
    reason: str = Field(min_length=1, max_length=200)
    criteria: dict
    windows: list[str]
    holdout: str


class Final(Approval):
    roster: list[Literal["BTC", "ETH"]]
    lock_id: str = Field(pattern="^[0-9a-f]{64}$")


class Note(Selection):
    text: str = Field(min_length=1, max_length=2000)


class Change(Selection):
    base: Literal["BTC", "ETH"]
    action: Literal["suspend", "resume", "revoke"]
    reason: str = Field(min_length=1, max_length=200)


class Check(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=1)
    receipt: str
    instrument: str
    path_id: str
    source_hash: str
    parameters_hash: str
    assumptions_hash: str


def register_validation_routes(app: FastAPI, require_auth: Any, require_write_auth: Any) -> None:
    router = APIRouter(prefix="/api/projects/{project_id}/validations")
    read, write = [Depends(require_auth)], [Depends(require_write_auth)]

    @router.post("", dependencies=write)
    def start(project_id: str, body: Source) -> dict:
        with _errors():
            return Validation(project_id, "val_" + uuid4().hex[:16]).start(body.model_dump())

    @router.get("", dependencies=read)
    def listing(project_id: str, snapshot_id: str | None = None) -> dict:
        with _errors():
            return Validation(project_id, "index").listing(snapshot_id)

    @router.get("/{key}", dependencies=read)
    def detail(project_id: str, key: str, revision: int | None = None) -> dict:
        with _errors():
            return Validation(project_id, key).detail(revision)

    @router.post("/{key}/revise", dependencies=write)
    def revise(project_id: str, key: str, body: Revision) -> dict:
        with _errors():
            return Validation(project_id, key).revise(**body.model_dump())

    @router.post("/{key}/confirm", dependencies=write)
    def confirm(project_id: str, key: str, body: Approval) -> dict:
        with _errors():
            return Validation(project_id, key).confirm(body.revision, body.fingerprint)

    @router.post("/{key}/final", dependencies=write)
    def final(project_id: str, key: str, body: Final) -> dict:
        with _errors():
            return Validation(project_id, key).final(body.revision, body.fingerprint, body.roster, body.lock_id)

    @router.post("/{key}/notes", dependencies=write)
    def notes(project_id: str, key: str, body: Note) -> dict:
        with _errors():
            return Validation(project_id, key).action(body.revision, body.fingerprint, "notes", body.text)

    @router.get("/{key}/replay", dependencies=read)
    def replay(
        project_id: str, key: str, revision: int, window: str, scenario: str, base: Literal["BTC", "ETH"]
    ) -> dict:
        with _errors():
            return Validation(project_id, key).replay(revision, window, scenario, base)

    @router.post("/{key}/qualification", dependencies=write)
    def qualification(project_id: str, key: str, body: Change) -> dict:
        with _errors():
            return Validation(project_id, key).change(**body.model_dump())

    @router.post("/{key}/check", dependencies=read)
    def check(project_id: str, key: str, body: Check) -> dict:
        try:
            return Validation(project_id, key).check(**body.model_dump())
        except (KeyError, ValueError, OSError):
            return dict(allowed=False, status="unknown", reason="无法核验项目或验证回执")

    @router.post("/{key}/{action}", dependencies=write)
    def action(project_id: str, key: str, body: Selection, action: Literal["restore", "discard"]) -> dict:
        with _errors():
            return Validation(project_id, key).action(body.revision, body.fingerprint, action)

    app.include_router(router)
