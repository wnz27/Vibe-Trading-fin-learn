"""Control the scheduler clock around UTC rollover and the final read."""

from datetime import UTC, datetime, timedelta

import pytest

from src.nautilus_daily.service import enable, missed_days, preview, scheduled
from src.scheduled_research import service

from .test_nautilus_daily import daily, project, replay  # noqa: F401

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
