"""Nautilus operator actions must preserve explicit date and schedule consent."""

from datetime import UTC, datetime, timedelta

import pytest

from src.nautilus_daily.service import enable, preview
from src.scheduled_research.store import default_store
from src.scheduling import automation

from .test_nautilus_daily import FIRST, SERIES
from .test_nautilus_daily import daily as daily
from .test_nautilus_daily import project as project
from .test_nautilus_daily import replay as replay


def test_repeated_resume_preserves_due_research_day(project, daily, monkeypatch):
    from src.scheduled_research import service

    monkeypatch.setattr(service, "scheduler_status", lambda: {"executable": True})
    now = datetime(2025, 4, 9, 0, 10, tzinfo=UTC)
    monkeypatch.setattr(automation, "_now", lambda: now.timestamp())
    _, pid = project
    job = enable(preview(pid, "daily", explain=False, now=now), now=now)
    jobs = default_store()
    automation.change_research(jobs, job.id, "pause")
    first = automation.change_research(jobs, job.id, "resume")
    now += timedelta(minutes=6)
    automation.change_research(jobs, job.id, "resume")
    assert jobs.get(job.id).next_run_at == first.next_run_at


@pytest.mark.parametrize(
    "payload",
    [
        {"research_date": 1744070400},
        {"research_date": "2025-04-08T00:00:00Z"},
        {"research_date": FIRST.isoformat(), "supplement": "true"},
    ],
)
def test_backfill_rejects_implicit_dates_or_model_requests(project, payload):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.api.nautilus_routes import register
    from src.api.security import require_settings_write_auth

    store, pid = project
    job = enable(preview(pid, SERIES, explain=False))
    app = FastAPI()
    app.dependency_overrides[require_settings_write_auth] = lambda: None
    register(app, lambda: None)
    client = TestClient(app)
    response = client.post(f"/scheduled-runs/{job.id}/nautilus", json=payload)
    assert response.status_code == 422
    assert not default_store().get(job.id).run_history
    assert not store.list_notes(pid)
