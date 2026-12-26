"""A receiver can report missing days without authorizing an unknown producer."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.nautilus_routes import register
from src.api.security import require_settings_write_auth
from src.scheduled_research import service
from .test_nautilus_daily import FIRST, project as project, replay as replay


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(service, "scheduler_status", lambda: {"executable": True})
    app = FastAPI()
    app.dependency_overrides[require_settings_write_auth] = lambda: None
    register(app, lambda: None)
    return TestClient(app)


def test_missing_series_requires_explicit_local_consent(client, project, replay) -> None:
    store, pid = project
    root, _ = replay
    preview = "/scheduled-runs/nautilus/preview"
    confirm = "/scheduled-runs/nautilus/confirm"
    selection = dict(project_id=pid, series="btc-daily")
    assert client.post(preview, json=selection).status_code == 422
    for extra in [dict(wait_for_source=1), dict(wait_for_source=True, explain=True),
                  dict(wait_for_source=True, series="../..")]:
        assert client.post(preview, json={**selection, **extra}).status_code == 422
    plan = client.post(preview, json=dict(selection, wait_for_source=True)).json()
    assert plan["binding"] == dict(series_id="btc-daily", mode="simulation", pending=True)
    assert plan["model"] == ""
    assert client.post(confirm, json=dict(plan, model="unconfirmed")).status_code == 422
    result = client.post(confirm, json=plan)
    assert result.status_code == 200 and not result.json()["paused"]
    assert client.post(confirm, json=plan).status_code == 409
    job_id = result.json()["id"]
    gap = client.post(f"/scheduled-runs/{job_id}/nautilus", json={"research_date": str(FIRST)}).json()
    assert gap["outcome"] == "gap"
    note, _ = store.filed_revision(gap["project_revision"])
    assert "待接入" in note.content and "最后检查" in note.content and "补报" in note.content
    assert note.data_as_of == "未知" and not (root / "btc-daily").exists()


def test_new_descriptor_invalidates_pending_confirmation(client, project, replay) -> None:
    _, pid = project
    root, _ = replay
    selection = dict(project_id=pid, series="daily", wait_for_source=True)
    plan = client.post("/scheduled-runs/nautilus/preview", json=selection)
    assert plan.status_code == 200
    (root / "daily").mkdir()
    (root / "daily" / "series.json").write_text("{}")
    assert client.post("/scheduled-runs/nautilus/confirm", json=plan.json()).status_code == 422
    assert client.post("/scheduled-runs/nautilus/preview", json=selection).status_code == 422
