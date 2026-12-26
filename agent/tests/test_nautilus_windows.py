"""Control the scheduler clock around UTC rollover and the final read."""

from datetime import UTC, datetime, timedelta

import pytest

from src.nautilus_daily.service import enable, missed_days, preview, scheduled
from src.scheduled_research import service

from .test_nautilus_daily import daily as daily
from .test_nautilus_daily import project as project
from .test_nautilus_daily import replay as replay

START = datetime(2025, 4, 9, 0, 10, tzinfo=UTC)


@pytest.fixture
def job(project, daily, monkeypatch):
    monkeypatch.setattr(service, "scheduler_status", lambda: {"executable": True})
    _, pid = project
    return enable(preview(pid, "daily", explain=False, now=START), now=START)


def test_active_wait_does_not_offer_premature_backfill(job):
    now = START + timedelta(minutes=5)
    scheduled(job, int(now.timestamp() * 1000))
    assert job.run_history[0]["outcome"] == "waiting"
    assert missed_days(job, now) == []
    assert missed_days(job, now + timedelta(hours=1)) == ["2025-04-08"]


def test_delayed_worker_keeps_original_date_and_checks_current_window(job):
    now = START + timedelta(days=2, minutes=10)
    clock = int(now.timestamp() * 1000)
    scheduled(job, clock)
    assert job.run_history[0]["research_date"] == "2025-04-08"
    assert job.next_run_at <= clock
    scheduled(job, clock)
    assert job.run_history[0]["research_date"] == "2025-04-10"
    assert job.run_history[0]["outcome"] == "waiting"
    assert missed_days(job, now) == ["2025-04-09"]


def test_retry_waits_five_minutes_then_files_gap_on_last_check(job):
    first = START + timedelta(minutes=5)
    cutoff = START + timedelta(minutes=36)
    scheduled(job, int(first.timestamp() * 1000))
    assert job.next_run_at == int((first + timedelta(minutes=5)).timestamp() * 1000)
    assert missed_days(job, cutoff) == []
    scheduled(job, int(cutoff.timestamp() * 1000))
    assert [row["outcome"] for row in job.run_history] == ["gap"]
    assert missed_days(job, cutoff) == []


def test_exact_pause_and_resume_boundaries(job):
    due = START + timedelta(minutes=5)
    resumed = due + timedelta(days=1)
    job.config["pauses"] = [[int(due.timestamp() * 1000), int(resumed.timestamp() * 1000)]]
    assert missed_days(job, resumed) == ["2025-04-09"]


def test_overdue_on_last_check_preserves_today_and_does_not_loop(job):
    now = START + timedelta(days=1, minutes=36)
    clock = int(now.timestamp() * 1000)
    scheduled(job, clock)
    assert job.next_run_at <= clock
    scheduled(job, clock)
    assert job.next_run_at > clock
    assert [r["research_date"] for r in job.run_history] == ["2025-04-09", "2025-04-08"]


def test_enabling_at_due_instant_starts_on_next_day(project, job):
    store, _ = project
    pid = store.create_project("Second daily").project_id
    plan = preview(pid, "daily", explain=False, now=START + timedelta(minutes=5))
    assert plan["next_run"] == "2025-04-10T00:15:00+00:00"
