"""Exercise morning research through the scheduler, project and Reports boundaries."""

import asyncio
import json
from datetime import datetime

import pytest

from src.projects import shared
from src.reports import catalog
from src.scheduled_research.store import default_store

FRIDAY = "2026-12-25T15:00:00+08:00"
MONDAY = "2026-12-28T08:30:00+08:00"


def millis(value):
    return int(datetime.fromisoformat(value).timestamp() * 1000)


@pytest.fixture
def project(monkeypatch, tmp_path):
    from src.premarket import schedule

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(schedule, "scheduler_status", lambda: {"executable": True})
    store = shared.get_store()
    yield store, store.create_project("Morning research").project_id
    shared.reset()


def test_weekday_schedule_uses_local_cutoff_and_distinct_project(project):
    from src.premarket.schedule import enable

    _, pid = project
    job = enable(pid, ["600519.SH"], include_portfolio=False, now_ms=millis(FRIDAY))
    persisted = default_store().get(job.id)
    assert persisted.next_run_at == millis(MONDAY)
    assert persisted.project_id == pid
    assert persisted.executor_kind == "internal" and not persisted.delivery_channel


async def fire(job_id, when):
    from src.scheduled_research.executor import ScheduledResearchExecutor
    from src.scheduled_research.internal_dispatch import resolve_scheduled_internal_callable

    store = default_store()
    worker = ScheduledResearchExecutor(
        store,
        lambda _: pytest.fail("no chat dispatch"),
        now_fn=lambda: millis(when),
        internal_dispatcher=resolve_scheduled_internal_callable,
    )
    await worker.tick()
    for _ in range(120):
        job = store.get(job_id)
        if job.status.value != "running":
            return job
        await asyncio.sleep(0.01)
    pytest.fail("missing premarket receipt")


def test_scheduled_brief_is_readable_from_exact_report_revision(project, tmp_path):
    from src.premarket.schedule import enable

    store, pid = project
    source = tmp_path / "premarket" / "snapshot.json"
    source.parent.mkdir()
    source.write_text(json.dumps({"quotes": [
        {"symbol": "600519.SH", "close": "123.45", "currency": "CNY", "source": "SSE", "as_of": FRIDAY},
    ]}))
    job = enable(pid, ["600519.SH"], include_portfolio=False, now_ms=millis(FRIDAY))
    result = asyncio.run(fire(job.id, MONDAY))
    assert result.status.value == "completed"
    receipt = result.run_history[0]
    assert receipt["research_date"] == "2026-12-28" and receipt["outcome"] == "gap"
    note, _ = store.filed_revision(receipt["project_revision"])
    assert note.project_id == pid and note.verification_status == "unverified"
    assert "123.45" in note.content and "公告" in note.content
    (row,) = catalog.catalog(source="review")["items"]
    exported, _, _ = catalog.export("review", row["run_id"], row["version"], "markdown")
    assert exported.decode() == note.content
    assert result.next_run_at == millis("2026-12-29T08:30:00+08:00")


def test_paused_brief_and_restarted_worker_keep_the_first_edition(project, tmp_path):
    from src.premarket.schedule import enable
    from src.scheduling.automation import change_research

    store, pid = project
    job = enable(pid, [], include_portfolio=False, now_ms=millis(FRIDAY))
    jobs = default_store()
    change_research(jobs, job.id, "pause")
    assert asyncio.run(fire(job.id, MONDAY)).paused
    assert not store.list_notes(pid)
    change_research(jobs, job.id, "resume")
    current = jobs.get(job.id)
    current.next_run_at = millis(MONDAY)
    assert jobs.update_current(current)
    first = asyncio.run(fire(job.id, MONDAY))
    assert first.run_history[0]["outcome"] == "gap"
    original, _ = store.filed_revision(first.run_history[0]["project_revision"])
    store.save_note(
        note_id=original.note_id, project_id=pid, content="Owner annotation",
        data_as_of=original.data_as_of, evidence=[], source="user",
    )
    recovered = jobs.get(job.id)
    recovered.next_run_at = millis(MONDAY)
    recovered.run_history = []
    assert jobs.update_current(recovered)
    restarted = asyncio.run(fire(job.id, MONDAY))
    assert restarted.run_history[0]["project_revision"] == first.run_history[0]["project_revision"]
    assert len(store.list_notes(pid)) == 1


def test_only_owner_can_schedule_local_source_without_arbitrary_paths(project, monkeypatch):
    from fastapi.testclient import TestClient
    import api_server
    from src.config.accessor import reset_env_config

    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    monkeypatch.delenv("VIBE_TRADING_API_KEY", raising=False)
    reset_env_config()
    _, pid = project
    client = TestClient(api_server.app, client=("127.0.0.1", 50000))
    endpoint = "/scheduled-runs/premarket"
    payload = {"project_id": pid, "watchlist": ["btcUSDT"]}
    for bad in [{"source": "/any/path"}, {"include_portfolio": "false"}, {"watchlist": ["not a code"]}]:
        assert client.post(endpoint, json={**payload, **bad}).status_code == 422
    assert client.post(endpoint, json=payload, headers={"Origin": "https://example.org"}).status_code == 403
    response = client.post(endpoint, json=payload)
    assert response.status_code == 201
    row = response.json()
    assert row["premarket"] and row["config"] == {"watchlist": ["BTCUSDT"], "include_portfolio": False}
    assert client.post(endpoint, json=payload).status_code == 409
    assert client.patch("/scheduled-runs/" + row["id"], json={"prompt": "changed"}).status_code == 409


def test_restart_after_two_mornings_uses_latest_closed_cutoff(project, tmp_path):
    from src.premarket.schedule import enable

    _, pid = project
    job = enable(pid, [], include_portfolio=False, now_ms=millis(FRIDAY))
    restarted = asyncio.run(fire(job.id, "2026-12-29T08:30:00+08:00"))
    assert restarted.run_history[0]["research_date"] == "2026-12-29"
    assert restarted.next_run_at == millis("2026-12-30T08:30:00+08:00")


def test_require_live_scheduler_and_active_project(project, monkeypatch):
    from src.premarket import schedule

    store, pid = project
    monkeypatch.setattr(schedule, "scheduler_status", lambda: {"executable": False})
    with pytest.raises(ValueError, match="定时研究"):
        schedule.enable(pid, [], include_portfolio=False)
    monkeypatch.setattr(schedule, "scheduler_status", lambda: {"executable": True})
    store.update_project(pid, status="archived")
    with pytest.raises(ValueError, match="有效的研究项目"):
        schedule.enable(pid, [], include_portfolio=False)
    assert not default_store().get("premarket_" + pid)


@pytest.mark.parametrize("action", ["delete", "pause", "global_pause", "replace", "changed_project", "different_kind", "archive"])
def test_stale_worker_cannot_file_after_binding_change(project, action):
    from src.premarket.schedule import enable, scheduled

    store, pid = project
    job = enable(pid, [], include_portfolio=False, now_ms=millis(FRIDAY))
    jobs = default_store()
    if action == "delete":
        jobs.delete(job.id)
    elif action == "global_pause":
        jobs.set_research_paused(True)
    elif action == "archive":
        store.update_project(pid, status="archived")
    elif action == "changed_project":
        job.project_id = store.create_project("Separate research").project_id
    else:
        current = jobs.get(job.id)
        if action == "pause":
            current.paused = True
        elif action == "different_kind":
            current.internal_callable = "nautilus.daily"
        else:
            current.config["watchlist"] = ["BTCUSDT"]
        assert jobs.update_current(current)
    scheduled(job, millis(MONDAY))
    assert job.run_history[0]["result"] == "failed"
    assert not store.list_notes(pid)


def test_two_mornings_keep_newest_receipt_first(project, monkeypatch):
    from src.premarket import schedule

    store, pid = project
    monkeypatch.setattr(schedule.time, "time", lambda: millis(FRIDAY) / 1000)
    job = schedule.enable(pid, [], include_portfolio=False)
    assert job.created_at == millis(FRIDAY)
    schedule.scheduled(job, millis(MONDAY))
    schedule.scheduled(job, millis("2026-12-29T08:30:00+08:00"))
    assert [row["research_date"] for row in job.run_history] == ["2026-12-29", "2026-12-28"]
    assert len(store.list_notes(pid)) == 2


def test_unrelated_session_with_same_run_id_is_not_a_brief(project):
    from src.premarket.schedule import enable, scheduled

    store, pid = project
    job = enable(pid, [], include_portfolio=False, now_ms=millis(FRIDAY))
    other, _ = store.save_note(
        project_id=pid, subject="Independent review", content="session note", data_as_of="2026-12-28",
        session_id="prior_session", run_id=job.id + "_2026-12-28", review_links=[],
    )
    assert other.filed_reference
    scheduled(job, millis(MONDAY))
    receipt = job.run_history[0]
    assert receipt["project_revision"] != other.filed_reference
    assert store.filed_revision(receipt["project_revision"])[0].evidence[0]["kind"] == "premarket"


def test_next_brief_covers_notices_after_previous_sync_before_cutoff(project, tmp_path) -> None:
    from src.premarket.schedule import enable

    store, pid = project
    source = tmp_path / "premarket" / "snapshot.json"
    source.parent.mkdir()
    job = enable(pid, ["AAPL.US"], include_portfolio=False, now_ms=millis(FRIDAY))
    feed = dict(source="SEC", as_of="2026-12-28T08:15:00+08:00", items=[])
    source.write_text(json.dumps({"announcements": feed}))
    first = asyncio.run(fire(job.id, MONDAY))
    assert first.run_history[0]["project_filing"] == "filed"
    feed.update(as_of="2026-12-29T08:15:00+08:00", items=[
        dict(symbol="AAPL.US", title="已同步公告", published_at="2026-12-28T08:15:00+08:00"),
        dict(symbol="AAPL.US", title="间隔内公告", published_at="2026-12-28T08:20:00+08:00"),
    ])
    source.write_text(json.dumps({"announcements": feed}))
    second = asyncio.run(fire(job.id, "2026-12-29T08:30:00+08:00"))
    note = store.filed_revision(second.run_history[0]["project_revision"])[0]
    assert "间隔内公告" in note.content and "已同步公告" not in note.content
