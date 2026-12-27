"""Nautilus operator actions must preserve explicit date and schedule consent."""

from datetime import UTC, datetime, timedelta

import pytest

from src.nautilus_daily.service import enable, preview
from src.scheduled_research.models import ScheduledResearchJob
from src.scheduled_research.store import default_store
from src.scheduling import automation

from .test_nautilus_daily import FIRST, SERIES
from .test_nautilus_daily import daily as daily
from .test_nautilus_daily import project as project
from .test_nautilus_daily import replay as replay


def _stored_job(job_id: str) -> ScheduledResearchJob:
    job = default_store().get(job_id)
    assert job is not None
    return job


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
    assert _stored_job(job.id).next_run_at == first.next_run_at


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
    assert not _stored_job(job.id).run_history
    assert not store.list_notes(pid)


def test_recovery_requires_the_bound_task(project, client):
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


def test_reconfirming_model_preserves_filed_facts_and_diagnostic_pause(project, replay, client, monkeypatch):
    from src.nautilus_daily import report
    from src.nautilus_daily.exporter import publish

    store, pid = project
    root, run = replay
    publish(root, SERIES, FIRST, run=run)
    job = enable(preview(pid, SERIES, explain=False))
    url = f"/scheduled-runs/{job.id}/nautilus"
    day = {"research_date": str(FIRST)}
    facts = client.post(url, json=day).json()
    assert facts["outcome"] == "facts"
    calls = []
    for pin in ("first", "replacement"):
        monkeypatch.setattr(report, "authorized_model", lambda: (pin, lambda _: calls.append(pin) or '["execution"]'))
        plan = preview(pid, SERIES, explain=True)
        response = client.post("/scheduled-runs/nautilus/confirm", json=plan)
        assert response.status_code == 200 and response.json()["paused"]
    assert not calls
    upgraded = client.post(url, json=dict(day, supplement=True)).json()
    note, history = store.filed_revision(upgraded["project_revision"])
    assert note.evidence[0]["previous"] == facts["project_revision"] and len(history) == 2
    assert calls == ["replacement"]
    disabled = enable(preview(pid, SERIES, explain=False))
    assert disabled.paused and not disabled.config["model"]
    assert disabled.run_history[:2] == [upgraded, facts]


def test_stale_confirmation_cannot_restore_revoked_daily_consent(project, daily, client, monkeypatch):
    from src.scheduled_research import service

    monkeypatch.setattr(service, "scheduler_status", lambda: {"executable": True})
    _, pid = project
    job = enable(preview(pid, "daily", explain=False))
    consent = preview(pid, "daily", explain=False, daily_model=True)
    enable(consent)
    enable(preview(pid, "daily", explain=False))
    response = client.post("/scheduled-runs/nautilus/confirm", json=consent)
    assert response.status_code == 422
    assert not _stored_job(job.id).config["daily_model"]


def test_legacy_receiver_without_consent_flags_still_requires_explicit_opt_in(project, client):
    _, pid = project
    job = enable(preview(pid, SERIES, explain=False))
    del job.config["daily_model"], job.config["local_rules"]
    assert default_store().update_current(job)
    confirm = "/scheduled-runs/nautilus/confirm"
    assert client.post(confirm, json=preview(pid, SERIES, explain=False)).status_code == 409
    plan = preview(pid, SERIES, explain=False, local_rules=True)
    assert client.post(confirm, json=plan).status_code == 200
    assert _stored_job(job.id).config["local_rules"]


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
    assert client.post(url + "/run").status_code == 401
    assert not store.list_notes(pid)


def test_manual_backfill_while_paused_neither_schedules_nor_repeats_a_report(project, daily, client, monkeypatch):
    from src.nautilus_daily.exporter import publish, register
    from src.nautilus_daily.service import run_review
    from src.scheduled_research import service

    monkeypatch.setattr(service, "scheduler_status", lambda: {"executable": True})
    store, pid = project
    root, run, proof = daily
    job = enable(preview(pid, "daily", explain=False, daily_model=True))
    jobs = default_store()
    automation.change_research(jobs, job.id, "pause")
    paused = _stored_job(job.id)
    registry = run.parent / "private"
    register(root, "daily", FIRST, registry, run, proof, exit_code=0, source="perp")
    publish(root, "daily", FIRST, registry=registry)
    assert run_review(paused, FIRST, datetime.now(UTC))["outcome"] == "failed"
    assert not store.list_notes(pid)
    url = f"/scheduled-runs/{job.id}/nautilus"
    monkeypatch.setenv("VIBE_NAUTILUS_OKX_RUNNER", "/usr/bin/true")
    response = client.post(url + "/run")
    assert response.status_code == 409 and "未配置" in response.json()["detail"]
    body = {"research_date": str(FIRST)}
    first = client.post(url, json=body).json()
    assert first["outcome"] == "review"
    assert client.post(url, json=body).json()["project_revision"] == first["project_revision"]
    assert len(store.list_notes(pid)) == 1
    current = _stored_job(job.id)
    assert current.paused and current.next_run_at == paused.next_run_at
    assert current.config["pauses"] == paused.config["pauses"]


@pytest.fixture
def latest_job(project, daily, monkeypatch):
    from src.nautilus_daily import service
    from src.nautilus_daily.exporter import bind
    from src.scheduled_research import service as scheduler

    _, pid = project
    root, run, _ = daily
    bind(root, "okx", "okx-perp-v2", run, "BTCUSDT-50000-adaptive")
    monkeypatch.setattr(scheduler, "scheduler_status", lambda: {"executable": True})
    now = datetime(2025, 4, 9, 3, tzinfo=UTC)
    job = enable(preview(pid, "okx", explain=False, daily_model=True, now=now), now=now)
    automation.change_research(default_store(), job.id, "pause")
    monkeypatch.setattr(service, "datetime", type("Clock", (datetime,), {"now": staticmethod(lambda tz: now)}))
    return job


@pytest.mark.parametrize(
    ("program", "reason"),
    [
        ("", "未配置"),
        ("/usr/bin/false", "日结未完成"),
        ("/usr/bin/true", "无法读取"),
    ],
)
def test_run_latest_requires_publication_before_filing(project, latest_job, client, program, reason, monkeypatch):
    store, pid = project
    monkeypatch.setenv("VIBE_NAUTILUS_OKX_RUNNER", program)
    response = client.post(f"/scheduled-runs/{latest_job.id}/nautilus/run")
    assert response.status_code == 409
    assert reason in response.json()["detail"]
    assert not store.list_notes(pid)
    current = _stored_job(latest_job.id)
    assert current.paused and current.next_run_at == latest_job.next_run_at
    failed, = current.run_history
    assert failed["research_date"] == str(FIRST) and failed["run_now"]
    assert failed["failed_stage"] == "source"
    assert failed["outcome"] == "failed" and reason in failed["error"]
    assert "project_revision" not in failed


def test_run_latest_hidden_without_absolute_executable(latest_job, tmp_path, monkeypatch):
    from src.api.scheduled_routes import _job_to_response

    program = tmp_path / "run"
    program.write_text("#!/bin/sh\nexit 1\n")
    monkeypatch.setenv("VIBE_NAUTILUS_OKX_RUNNER", str(program))
    assert not _job_to_response(latest_job).nautilus_can_run
    program.chmod(0o700)
    assert _job_to_response(latest_job).nautilus_can_run
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VIBE_NAUTILUS_OKX_RUNNER", program.name)
    assert not _job_to_response(latest_job).nautilus_can_run


def test_manual_runner_requires_both_simulation_and_okx_source(tmp_path, monkeypatch):
    from src.nautilus_daily.manual import runner

    program = tmp_path / "run"
    program.touch(mode=0o700)
    monkeypatch.setenv("VIBE_NAUTILUS_OKX_RUNNER", str(program))
    assert runner(dict(mode="simulation", source_task="okx-perp-v2")) == program
    assert runner(dict(mode="live", source_task="okx-perp-v2")) is None
    assert runner(dict(mode="simulation", source_task="other")) is None


def test_unbinding_during_manual_production_blocks_model_and_filing(project, daily, latest_job, client, monkeypatch):
    from src.nautilus_daily import manual, report
    from src.nautilus_daily.exporter import publish, register

    store, pid = project
    root, run, proof = daily
    registry = run.parent / "private"
    register(root, "okx", FIRST, registry, run, proof, exit_code=0, source="okx-perp-v2")

    def complete_then_unbind(root, binding, day):
        publish(root, binding["series_id"], day, registry=registry)
        assert default_store().delete(latest_job.id)

    calls = []
    monkeypatch.setattr(manual, "prepare", complete_then_unbind)
    monkeypatch.setattr(report, "saved_pin", lambda: "offline")
    monkeypatch.setattr(report, "authorized_model", lambda: ("offline", lambda _: calls.append(1) or '["execution"]'))
    assert client.post(f"/scheduled-runs/{latest_job.id}/nautilus/run").status_code == 409
    assert not calls and not store.list_notes(pid)


@pytest.mark.parametrize("lost_publication", [False, True])
def test_run_latest_recovers_interrupted_scheduled_filing_after_pause(
    project, daily, latest_job, client, monkeypatch, lost_publication
):
    from src.nautilus_daily import service
    from src.nautilus_daily.exporter import publish, register

    store, pid = project
    root, run, proof = daily
    registry = run.parent / "private"
    register(root, "okx", FIRST, registry, run, proof, exit_code=0, source="okx-perp-v2")
    publication = publish(root, "okx", FIRST, registry=registry)
    assert publication is not None
    jobs = default_store()
    automation.change_research(jobs, latest_job.id, "resume")
    save = store.save_note

    def interrupted(**kwargs):
        save(**kwargs)
        raise OSError("interrupted after writing")

    with monkeypatch.context() as fault:
        fault.setattr(store, "save_note", interrupted)
        attempt = service.run_review(_stored_job(latest_job.id), FIRST, service.datetime.now(UTC))
        assert attempt["outcome"] == "failed"
    original, = store.list_notes(pid)
    automation.change_research(jobs, latest_job.id, "pause")
    if lost_publication:
        publication.unlink()
    monkeypatch.setenv("VIBE_NAUTILUS_OKX_RUNNER", "/usr/bin/false")
    result = client.post(f"/scheduled-runs/{latest_job.id}/nautilus/run").json()
    assert result.get("project_revision") == original.filed_reference
    assert len(store.list_notes(pid)) == 1 and _stored_job(latest_job.id).paused


def test_run_latest_publishes_once_and_keeps_schedule_paused(project, daily, latest_job, client, monkeypatch, tmp_path):
    from src.nautilus_daily import report
    from src.nautilus_daily.exporter import publish, register

    store, _ = project
    root, run, proof = daily
    series = "okx"
    url = f"/scheduled-runs/{latest_job.id}/nautilus/run"
    registry = tmp_path / "registry"
    register(root, series, FIRST, registry, run, proof, exit_code=0, source="okx-perp-v2")
    publication = root / series / str(FIRST) / "1.json"
    assert publish(root, series, FIRST, registry=registry) == publication
    snapshot = publication.read_bytes()
    publication.unlink()
    (tmp_path / "input").write_bytes(snapshot)
    runner = tmp_path / "local command"
    runner.write_text(
        f'#!/bin/sh\nset -eu\ntest "$1" = "{series}"\ntest "$2" = "{FIRST}"\n'
        'test -z "${OPENAI_API_KEY:-}"\n'
        f'echo started >> "{tmp_path}/starts"\n'
        f'cp "{tmp_path}/input" "{root}/{series}/{FIRST}/1.json"\n'
    )
    runner.chmod(0o700)
    monkeypatch.setenv("VIBE_NAUTILUS_OKX_RUNNER", str(runner))
    monkeypatch.setenv("OPENAI_API_KEY", "offline-test")
    calls = []
    monkeypatch.setattr(report, "saved_pin", lambda: "offline")
    monkeypatch.setattr(report, "authorized_model", lambda: ("offline", lambda facts: calls.append(1) or '["execution"]'))
    result = client.post(url).json()
    assert result["outcome"] == "review" and result["research_date"] == str(FIRST)
    assert "手动模拟" in store.filed_revision(result["project_revision"])[0].content
    assert client.post(url).json()["project_revision"] == result["project_revision"]
    assert (tmp_path / "starts").read_text() == "started\nstarted\n"
    assert calls == [1]
    assert _stored_job(latest_job.id).paused


@pytest.mark.parametrize("blocked", [False, True])
def test_run_latest_refiles_late_book_chain_once(project, daily, latest_job, client, monkeypatch, tmp_path, blocked):
    import json
    from src.nautilus_daily import report, service
    from src.nautilus_daily.exporter import publish, register

    store, pid = project
    root, run, proof = daily
    second = FIRST + timedelta(days=1)
    now = datetime(2025, 4, 10, 3, tzinfo=UTC)
    monkeypatch.setattr(service, "datetime", type("Clock", (datetime,), {"now": staticmethod(lambda tz: now)}))
    url = f"/scheduled-runs/{latest_job.id}/nautilus"
    registry = tmp_path / "registry"
    before = {}
    for day in (FIRST, second):
        register(root, "okx", day, registry, run, proof, exit_code=0, source="okx-perp-v2")
        publish(root, "okx", day, registry=registry)
        before[day] = client.post(url, json={"research_date": str(day)}).json()["project_revision"]
    runner = tmp_path / "runner"
    runner.write_text("#!/bin/sh\nexit 0\n")
    runner.chmod(0o700)
    monkeypatch.setenv("VIBE_NAUTILUS_OKX_RUNNER", str(runner))
    monkeypatch.setattr(report, "saved_pin", lambda: pytest.fail("must not request another paid review"))
    calls = []

    def produce(*args, **kwargs):
        calls.append(1)
        if len(calls) > 1:
            return
        for day in before:
            folder = root / "okx" / str(day)
            raw = json.loads((folder / "1.json").read_bytes())
            raw.update(revision=2, supersedes=1, reason="补齐 OKX 历史盘口，重算连续账本", run_id="run-" + "b" * 32)
            (folder / "2.json").write_text(json.dumps(raw))

        if blocked:
            raise OSError("latest unavailable")

    monkeypatch.setattr("src.nautilus_daily.manual.subprocess.run", produce)
    if blocked:
        assert client.post(url + "/run").status_code >= 400
        original, _ = store.filed_revision(before[FIRST])
        assert len(store.revisions(original.note_id)) == 2
        return
    with monkeypatch.context() as interrupted:
        def offline(**kwargs):
            raise OSError("project unavailable")

        interrupted.setattr(store, "save_note", offline)
        response = client.post(url + "/run")
        assert response.status_code == 409
        assert "盘口修订归档失败" in response.json()["detail"]
    result = client.post(url + "/run").json()
    assert result["input_revision"] == 2
    assert result["repaired_dates"] == [str(FIRST), str(second)]
    assert client.post(url + "/run").json()["project_revision"] == result["project_revision"]
    assert len(calls) == 3
    assert len(store.list_notes(pid)) == 2
    for ref in before.values():
        original, _ = store.filed_revision(ref)
        versions = store.revisions(original.note_id)
        assert {v.revision_number for v in versions} == {1, 2}
        assert store.filed_revision(ref)[0].content == original.content
    job = _stored_job(latest_job.id)
    assert job.paused
    assert job.next_run_at == latest_job.next_run_at
    assert sum(r.get("research_date") == str(FIRST) and r.get("input_revision") == 2 and r.get("project_filing") == "filed" for r in job.run_history) == 1
    assert [r["research_date"] for r in job.run_history[:3]] == [str(second), str(second), str(FIRST)]
    assert job.run_history[2]["repair"] is True
    assert "未调用模型" in store.filed_revision(result["project_revision"])[0].content


def test_late_book_correction_keeps_facts_only_consent(project, daily, latest_job, client, monkeypatch, tmp_path):
    from src.nautilus_daily import report, service
    from src.nautilus_daily.contract import OKX_REPAIR

    job = latest_job
    job.config.update(daily_model=False, model="", local_rules=False)
    entry = dict(summary=dict(reason=OKX_REPAIR), reason=OKX_REPAIR, outcome="facts")
    monkeypatch.setattr(report, "local_choices", lambda data: pytest.fail("facts only"))
    service._interpret(job, tmp_path, dict(pending=entry), repair=True)
    assert entry["outcome"] == "facts"


def test_previous_blocked_manual_close_is_filed_after_utc_rollover(project, daily, latest_job, client, monkeypatch, tmp_path):
    from src.nautilus_daily import report, service
    from src.nautilus_daily.exporter import publish, register

    store, pid = project
    root, run, proof = daily
    url = f"/scheduled-runs/{latest_job.id}/nautilus/run"
    monkeypatch.setenv("VIBE_NAUTILUS_OKX_RUNNER", "/usr/bin/false")
    assert client.post(url).status_code == 409
    current = _stored_job(latest_job.id)
    current.config.update(daily_model=False, model="offline")
    assert default_store().update_current(current)
    calls = []
    monkeypatch.setattr(report, "explain", lambda data, pin: (calls.append(data["research_date"]) or [], "offline"))
    now = datetime(2025, 4, 10, 3, tzinfo=UTC)
    monkeypatch.setattr(service, "datetime", type("Clock", (datetime,), {"now": staticmethod(lambda tz: now)}))
    for day in (FIRST, FIRST + timedelta(days=1)):
        register(root, "okx", day, tmp_path / "reg", run, proof, exit_code=0, source="okx-perp-v2")
        publish(root, "okx", day, registry=tmp_path / "reg")
    monkeypatch.setenv("VIBE_NAUTILUS_OKX_RUNNER", "/usr/bin/true")
    first = client.post(url).json()
    assert first["repaired_dates"] == [str(FIRST)]
    assert calls == [str(FIRST + timedelta(days=1))]
    assert "repaired_dates" not in client.post(url).json()
    assert len(store.list_notes(pid)) == 2


def test_failed_correction_does_not_turn_existing_complete_day_into_gap(daily, tmp_path):
    from src.nautilus_daily.contract import Invalid, OKX_REPAIR
    from src.nautilus_daily.exporter import bind, publish, register

    root, run, proof = daily
    registry = tmp_path / "receipts"
    bind(root, "okx", "okx-perp-v2", run, "BTCUSDT-50000-adaptive")
    register(root, "okx", FIRST, registry, run, proof, exit_code=0, source="okx-perp-v2")
    latest = publish(root, "okx", FIRST, registry=registry)
    assert latest is not None
    with pytest.raises(Invalid, match="未收到成功结束登记"):
        publish(root, "okx", FIRST, registry=tmp_path / "broken", reason=OKX_REPAIR)
    assert list(latest.parent.glob("*.json")) == [latest]


def test_late_book_scan_skips_unrelated_revisions_and_current_day_retries(daily, latest_job, tmp_path):
    import json
    from src.nautilus_daily import service
    from src.nautilus_daily.exporter import publish, register

    root, run, proof = daily
    registry = tmp_path / "reg"
    latest = FIRST + timedelta(days=1)
    for day in (FIRST, latest, latest + timedelta(days=1)):
        register(root, "okx", day, registry, run, proof, exit_code=0, source="okx-perp-v2")
        path = publish(root, "okx", day, registry=registry)
        assert path is not None
        if day != latest:
            raw = json.loads(path.read_bytes())
            reason = "修正账本" if day == FIRST else service.OKX_REPAIR
            raw.update(revision=2, supersedes=1, reason=reason, run_id="run-" + "c" * 32)
            path.with_name("2.json").write_text(json.dumps(raw))
    latest_job.run_history = [dict(failed_stage="source", research_date=str(latest))]
    assert list(service._repairs(latest_job, latest)) == []
