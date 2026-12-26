"""Explicit waiting for a formal series grants neither access to its data nor model consent."""

from datetime import UTC, datetime, timedelta

import pytest

from src.nautilus_daily import report
from src.nautilus_daily.contract import Invalid
from src.nautilus_daily.exporter import publish, register
from src.nautilus_daily.service import enable, preview, replay_day, scheduled
from src.scheduled_research import service
from src.scheduled_research.store import default_store

from .test_nautilus_daily import FIRST, PATH, SERIES
from .test_nautilus_daily import daily as daily
from .test_nautilus_daily import project as project
from .test_nautilus_daily import replay as replay

START = datetime(2025, 4, 9, 0, 10, tzinfo=UTC)
CUTOFF = START.replace(minute=46)


@pytest.fixture
def missing(project, daily, monkeypatch, tmp_path):
    root, _, _ = daily
    (root / "daily").rename(tmp_path / "unreleased")
    monkeypatch.setattr(service, "scheduler_status", lambda: {"executable": True})
    monkeypatch.setattr(report, "authorized_model", lambda: pytest.fail("no model consent"))
    return project


def pending(pid):
    return preview(pid, "daily", explain=False, wait_for_source=True, now=START)


def test_waiting_requires_explicit_consent_and_never_authorizes_a_model(missing):
    _, pid = missing
    with pytest.raises((Invalid, FileNotFoundError)):
        preview(pid, "daily", explain=False, now=START)
    with pytest.raises(Invalid):
        preview(pid, "daily", explain=True, wait_for_source=True, now=START)
    plan = pending(pid)
    assert plan["binding"] == {"series_id": "daily", "mode": "simulation", "pending": True}
    assert not plan["model"] and plan["research_date"] == str(FIRST)
    assert plan["next_run"] == "2025-04-09T00:15:00+00:00"


def test_waiting_files_one_gap_without_inventing_metrics(missing):
    store, pid = missing
    job = enable(pending(pid), now=START)
    scheduled(job, job.next_run_at)
    assert job.run_history[0]["outcome"] == "waiting" and not store.list_notes(pid)
    scheduled(job, int(CUTOFF.timestamp() * 1000))
    assert default_store().update_current(job)
    result = job.run_history[0]
    assert result["outcome"] == "gap" and result["research_date"] == str(FIRST)
    note, _ = store.filed_revision(result["project_revision"])
    assert note.completeness == "partial" and note.verification_status == "unverified"
    assert note.data_as_of == "未知" and not note.evidence[0]["summary"]
    assert str(FIRST) in note.content and "缺口" in note.content
    for text in ("USDT", "净变动", "无样本", "零成交", "2359.33331749"):
        assert text not in note.content
    assert replay_day(job.id, FIRST)["project_revision"] == note.filed_reference
    assert len(store.revisions(note.note_id)) == 1


def test_new_publication_needs_confirmation_before_filling_the_original_gap(missing, daily):
    store, pid = missing
    job = enable(pending(pid), now=START)
    root, run, proof = daily
    registry = run.parent / "registry"
    register(root, "daily", FIRST, registry, run, proof, exit_code=0, source="perp", bind_path=PATH)
    publish(root, "daily", FIRST, registry=registry, now=START)
    scheduled(job, int(CUTOFF.timestamp() * 1000))
    assert default_store().update_current(job)
    gap = job.run_history[0]
    assert gap["outcome"] == "gap"
    original, _ = store.filed_revision(gap["project_revision"])
    assert not original.evidence[0]["summary"] and "2359.33331749" not in original.content

    now = CUTOFF + timedelta(minutes=1)
    plan = preview(pid, "daily", explain=False, now=now)
    assert plan["binding"]["path_id"] == PATH
    confirmed = enable(plan, now=now)
    assert confirmed.id == job.id
    result = replay_day(confirmed.id, FIRST)
    assert result["outcome"] == "facts" and result["research_date"] == str(FIRST)
    revised, history = store.filed_revision(result["project_revision"])
    assert revised.note_id == original.note_id and len(history) == 2
    assert history[0].filed_reference == original.filed_reference
    assert "2359.33331749" in revised.content and original.filed_reference in revised.content


def test_diagnostic_project_cannot_reserve_a_pending_formal_series(missing):
    _, pid = missing
    job = enable(preview(pid, SERIES, explain=False, now=START), now=START)
    with pytest.raises(Invalid):
        pending(pid)
    assert replay_day(job.id, FIRST)["outcome"] == "gap"
    assert default_store().delete(job.id)
    with pytest.raises(Invalid):
        pending(pid)


def test_pending_formal_project_cannot_start_a_diagnostic(missing):
    _, pid = missing
    enable(pending(pid), now=START)
    with pytest.raises(Invalid):
        preview(pid, SERIES, explain=False, now=START)


def test_confirmed_source_does_not_resume_a_paused_receiver_or_drop_checks(missing, daily) -> None:
    from src.scheduling.automation import change_research

    _, pid = missing
    root, run, proof = daily
    job = enable(pending(pid), now=START)
    original = replay_day(job.id, FIRST)
    change_research(default_store(), job.id, "pause")
    register(root, "daily", FIRST, run.parent / "registry", run, proof,
             exit_code=0, source="perp", bind_path=PATH)
    plan = preview(pid, "daily", explain=False, now=START)
    assert plan["next_run"] is plan["research_date"] is None
    current = enable(plan, now=START)
    assert current.paused
    assert current.run_history[0] == original
    assert current.config["pauses"][-1][1] is None
    assert current.config["binding"]["path_id"] == PATH


def test_confirmation_tracks_the_waiting_receivers_actual_retry(missing, daily):
    _, pid = missing
    root, run, proof = daily
    job = enable(pending(pid), now=START)
    scheduled(job, job.next_run_at)
    assert default_store().update_current(job)
    register(root, "daily", FIRST, run.parent / "registry", run, proof,
             exit_code=0, source="perp", bind_path=PATH)
    now = START + timedelta(minutes=6)
    plan = preview(pid, "daily", explain=False, now=now)
    assert plan["next_run"] == "2025-04-09T00:20:00+00:00" and plan["research_date"] == str(FIRST)
    scheduled(job, job.next_run_at)
    assert default_store().update_current(job)
    now += timedelta(minutes=5)
    with pytest.raises(Invalid, match="预览已变化"):
        enable(plan, now=now)
    updated = preview(pid, "daily", explain=False, now=now)
    confirmed = enable(updated, now=now)
    assert updated["next_run"] == "2025-04-09T00:25:00+00:00"
    assert confirmed.next_run_at == job.next_run_at


def test_receiver_declines_a_different_publication_root(missing, daily, monkeypatch) -> None:
    _, pid = missing
    root, run, proof = daily
    job = enable(pending(pid), now=START)
    other = root.parent / "new-publication"
    register(other, "daily", FIRST, run.parent / "registry", run, proof,
             exit_code=0, source="perp", bind_path=PATH)
    monkeypatch.setenv("VIBE_NAUTILUS_ROOT", str(other))
    with pytest.raises(Invalid, match="已变化"):
        enable(preview(pid, "daily", explain=False, now=START), now=START)
    assert default_store().get(job.id).config == job.config
