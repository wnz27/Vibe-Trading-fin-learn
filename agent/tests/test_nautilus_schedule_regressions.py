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


@pytest.fixture
def client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.api.nautilus_routes import register
    from src.api.security import require_settings_write_auth

    app = FastAPI()
    app.dependency_overrides[require_settings_write_auth] = lambda: None
    register(app, lambda: None)
    return TestClient(app)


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
def test_backfill_rejects_implicit_dates_or_model_requests(project, payload, client):
    store, pid = project
    job = enable(preview(pid, SERIES, explain=False))
    response = client.post(f"/scheduled-runs/{job.id}/nautilus", json=payload)
    assert response.status_code == 422
    assert not default_store().get(job.id).run_history
    assert not store.list_notes(pid)


def test_recovery_requires_the_bound_task(project, client):
    from src.scheduled_research.models import ScheduledResearchJob

    store, pid = project
    jobs = default_store()
    job = enable(preview(pid, SERIES, explain=False))
    url = f"/scheduled-runs/{job.id}/nautilus"
    assert client.get(url).json() == []
    assert jobs.delete(job.id)
    assert client.get(url).status_code == 404
    jobs.create(ScheduledResearchJob(id=job.id, prompt="Unrelated review", schedule=job.schedule))
    assert client.get(url).status_code == 404
    assert client.post(url, json={"research_date": FIRST.isoformat()}).status_code == 409
    assert not store.list_notes(pid)


def test_unavailable_sources_and_duplicate_confirmations_preserve_original(project, client):
    _, pid = project
    url = "/scheduled-runs/nautilus"
    for series in ("missing", "../other"):
        response = client.post(f"{url}/preview", json={"project_id": pid, "series": series})
        assert response.status_code == 422
    assert not default_store().load()
    plan = preview(pid, SERIES, explain=False)
    saved = client.post(f"{url}/confirm", json=plan).json()
    assert client.post(f"{url}/confirm", json=plan).status_code == 409
    assert list(default_store().load()) == [saved["id"]]


def test_read_access_cannot_bind_or_backfill(project, client, monkeypatch):
    from src.api import security

    client.app.dependency_overrides.clear()
    monkeypatch.setattr(security, "_configured_api_key", lambda: "test-only")
    store, pid = project
    plan = preview(pid, SERIES, explain=False)
    assert client.post("/scheduled-runs/nautilus/confirm", json=plan).status_code == 401
    assert not default_store().load()
    job = enable(plan)
    url = f"/scheduled-runs/{job.id}/nautilus"
    assert client.get(url).status_code == 200
    assert client.post(url, json={"research_date": FIRST.isoformat()}).status_code == 401
    assert not store.list_notes(pid)
