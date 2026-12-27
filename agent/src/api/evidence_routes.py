"""Authenticated, project-scoped reads. No operator commands or model tools."""

from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Response

from src.config.evidence import evidence_settings
from src.evidence.index import Unavailable
from src.evidence.query import references, review, run_details
from src.evidence.store import EvidenceStore
from src.nautilus_daily.contract import Invalid
from src.projects.shared import get_store


def register_evidence_routes(app: FastAPI, require_auth: Any) -> None:
    """Mount only reads, using the same authentication dependency as project reports."""
    read = [Depends(require_auth)]

    @app.get("/api/projects/{project_id}/evidence", dependencies=read)
    def evidence(
        response: Response,
        project_id: str,
        filed_reference: str = Query(max_length=120),
        snapshot_id: str | None = Query(None, pattern="^[a-f0-9]{64}$"),
        start: int | None = None,
        end: int | None = None,
        cutoff: int | None = None,
    ) -> dict[str, Any]:
        """Open a verified filing without exposing evidence to project tools or models."""

        response.headers["Cache-Control"] = "private, no-store"
        projects = get_store()
        try:
            note, _ = projects.filed_revision(filed_reference)
            if note.project_id != project_id or not projects.get_project(project_id):
                raise KeyError
        except (ValueError, KeyError, OSError):
            raise HTTPException(404, "Filed review not found") from None
        try:
            return review(EvidenceStore(*evidence_settings()), note, snapshot_id, start, end, cutoff)
        except (Unavailable, Invalid) as exc:
            return dict(status="unavailable", reason=str(exc))
        except (KeyError, ValueError, OSError, TypeError):
            return dict(status="unavailable", reason="Evidence damaged or v2 Catalog unavailable")

    @app.get("/api/projects/{project_id}/evidence/{snapshot_id}/references", dependencies=read)
    def evidence_references(
        response: Response, project_id: str, snapshot_id: str, start: int = 0, end: int = 2**63 - 1
    ) -> dict[str, Any]:
        """Return references only within the requested project and affected interval."""

        response.headers["Cache-Control"] = "private, no-store"
        if start >= end:
            raise HTTPException(422, "Invalid time range")
        try:
            if not get_store().get_project(project_id):
                raise KeyError
            items = references(EvidenceStore(*evidence_settings()), project_id, snapshot_id, start, end)
            return dict(snapshot_id=snapshot_id, references=items)
        except Unavailable:
            raise HTTPException(503, "Evidence index unavailable") from None
        except (KeyError, OSError, TypeError, ValueError):
            raise HTTPException(404, "Evidence unavailable") from None

    @app.get("/api/projects/{project_id}/evidence/runs/{run_id}", dependencies=read)
    def simulation(
        response: Response, project_id: str, run_id: str, path_id: str, freeze_id: str, sequence: int | None = None
    ) -> dict[str, Any]:
        """Read only the matching simulation path, optionally at a fill event."""
        response.headers["Cache-Control"] = "private, no-store"
        try:
            if not get_store().get_project(project_id):
                raise KeyError
            return run_details(EvidenceStore(*evidence_settings()), project_id, run_id, path_id, freeze_id, sequence)
        except Unavailable:
            raise HTTPException(503, "Evidence index unavailable") from None
        except (KeyError, OSError, TypeError, ValueError):
            raise HTTPException(404, "Evidence unavailable") from None
