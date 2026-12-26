"""A local launchd tick only consumes formal, completed research days."""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from src.nautilus_daily.contract import Invalid, read_binding, read_day
from src.nautilus_daily.dispatch import dispatch
from src.nautilus_daily.exporter import register

from .test_nautilus_daily import FIRST, SERIES, write
from .test_nautilus_daily import daily as daily
from .test_nautilus_daily import replay as replay

DUE = datetime(2025, 4, 9, 0, 10, tzinfo=UTC)


def test_planned_research_date_is_pinned_when_machine_sleeps(daily):
    root, run, validation = daily
    registry = run.parent / "private"
    register(root, "daily", FIRST, registry, run, validation, source="perp", exit_code=0)
    assert dispatch(root, "daily", registry, now=DUE - timedelta(hours=8), enable=True) == []
    assert not (root / "daily" / str(FIRST)).exists()
    paths = dispatch(root, "daily", registry, now=DUE + timedelta(days=1))
    assert paths == [root / "daily" / str(FIRST) / "1.json"]
    data = read_day(root, read_binding(root, "daily"), FIRST)
    assert data["status"] == "complete" and data["wealth_delta"] == "2359.33331749"


def test_waiting_retries_stay_on_utc_slots_and_reschedule_at_next_opening(daily):
    root, run, validation = daily
    registry = run.parent / "private"
    assert dispatch(root, "daily", registry, now=DUE + timedelta(minutes=3), enable=True) == []
    register(root, "daily", FIRST, registry, run, validation, source="perp", exit_code=0)
    assert dispatch(root, "daily", registry, now=DUE + timedelta(minutes=4)) == []
    assert dispatch(root, "daily", registry, now=DUE + timedelta(minutes=5))
    register(root, "daily", FIRST + timedelta(days=1), registry, run, validation, source="perp", exit_code=0)
    assert dispatch(root, "daily", registry, now=DUE + timedelta(days=1, minutes=-1)) == []
    assert dispatch(root, "daily", registry, now=DUE + timedelta(days=1))


def test_restart_after_publication_never_replaces_a_gap_with_late_data(daily):
    from src.nautilus_daily.exporter import publish

    root, run, validation = daily
    registry = run.parent / "private"
    assert not dispatch(root, "daily", registry, now=DUE + timedelta(minutes=34), enable=True)
    cutoff = DUE + timedelta(minutes=35)
    # A worker published a gap at cutoff, then died before advancing its schedule.
    original = publish(root, "daily", FIRST, registry=registry, now=cutoff)
    register(root, "daily", FIRST, registry, run, validation, source="perp", exit_code=0)
    assert dispatch(root, "daily", registry, now=cutoff + timedelta(minutes=5)) == [original]
    assert read_day(root, read_binding(root, "daily"), FIRST)["status"] == "gap"
    assert dispatch(root, "daily", registry, now=cutoff + timedelta(hours=1), enable=True) == []


def test_enable_before_first_binding_waits_then_recovers_only_registered_era(daily):
    root, run, validation = daily
    registry = run.parent / "private"
    location = root.with_name("new-publication")
    early = DUE - timedelta(days=30)
    assert dispatch(location, "daily", registry, now=early, enable=True) == []
    assert dispatch(location, "daily", registry, now=early + timedelta(days=2)) == []
    assert not location.exists()
    root.rename(location)
    register(location, "daily", FIRST, registry, run, validation, source="perp", exit_code=0)
    assert dispatch(location, "daily", registry, now=DUE + timedelta(hours=1)) == [
        location / "daily" / str(FIRST) / "1.json"
    ]
    assert not (location / "daily" / str(FIRST - timedelta(days=1))).exists()


def test_only_a_formal_series_can_be_enabled_and_its_location_is_pinned(daily):
    root, run, _ = daily
    registry = run.parent / "private"
    early = DUE - timedelta(minutes=10)
    with pytest.raises(Invalid, match="诊断"):
        dispatch(root, SERIES, registry, now=early, enable=True)
    with pytest.raises(Invalid, match="启用"):
        dispatch(root, "daily", registry, now=early)
    assert dispatch(root, "daily", registry, now=early, enable=True) == []
    with pytest.raises(Invalid, match="发布位置"):
        dispatch(root.with_name("other"), "daily", registry, now=DUE)
    write(root / "daily" / "series.json", dict(read_binding(root, "daily"), source_task="other"))
    with pytest.raises(Invalid, match="绑定"):
        dispatch(root, "daily", registry, now=DUE)
    (root / "daily" / "series.json").unlink()
    with pytest.raises(Invalid, match="丢失"):
        dispatch(root, "daily", registry, now=DUE)


def test_publication_waits_until_the_exact_utc_cutoff_on_a_local_clock(daily):
    root, run, _ = daily
    registry = run.parent / "private"
    cutoff = DUE.astimezone(timezone(timedelta(hours=8))) + timedelta(minutes=35)
    with pytest.raises(Invalid, match="时区"):
        dispatch(root, "daily", registry, now=cutoff.replace(tzinfo=None), enable=True)
    assert not dispatch(root, "daily", registry, now=cutoff - timedelta(seconds=1), enable=True)
    assert dispatch(root, "daily", registry, now=cutoff) == [root / "daily" / str(FIRST) / "1.json"]
    assert read_day(root, read_binding(root, "daily"), FIRST)["status"] == "gap"


def test_enabling_at_cutoff_runs_the_last_check_immediately(daily):
    root, run, _ = daily
    paths = dispatch(root, "daily", run.parent / "private", now=DUE + timedelta(minutes=35), enable=True)
    assert paths == [root / "daily" / str(FIRST) / "1.json"]


def test_scheduler_state_must_stay_outside_the_publication_tree(daily):
    root, run, _ = daily
    registry = run.parent / "private"
    with pytest.raises(Invalid, match="发布区"):
        dispatch(root, "daily", root / "private", now=DUE, enable=True)
    with pytest.raises(Invalid, match="发布区"):
        dispatch(registry / ".dispatch", "daily", registry, now=DUE, enable=True)
    registry.mkdir()
    (registry / ".dispatch").symlink_to(root, target_is_directory=True)
    with pytest.raises(Invalid, match="发布区"):
        dispatch(root, "daily", registry, now=DUE, enable=True)
    assert sorted(p.name for p in root.iterdir()) == [SERIES, "daily"]


def test_simultaneous_wakeups_finish_each_enabled_day_only_once(daily):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    root, run, _ = daily
    registry = run.parent / "private"
    dispatch(root, "daily", registry, now=DUE - timedelta(minutes=2), enable=True)
    barrier = Barrier(3)

    def wake(_):
        barrier.wait(timeout=5)
        return dispatch(root, "daily", registry, now=DUE + timedelta(days=2, hours=1))

    with ThreadPoolExecutor(3) as workers:
        outputs = list(workers.map(wake, range(3)))
    assert sorted(len(batch) for batch in outputs) == [0, 0, 3]
    assert sorted((root / "daily").glob("*/*.json")) == [
        root / "daily" / str(FIRST + timedelta(days=n)) / "1.json" for n in range(3)
    ]


def test_failed_checkpoint_can_retry_without_skipping_or_republishing(daily, monkeypatch):
    import os

    root, run, validation = daily
    registry = run.parent / "private"
    register(root, "daily", FIRST, registry, run, validation, source="perp", exit_code=0)
    dispatch(root, "daily", registry, now=DUE - timedelta(hours=1), enable=True)

    def interrupted(source, destination):
        raise OSError("checkpoint unavailable")

    with monkeypatch.context() as fault:
        fault.setattr(os, "replace", interrupted)
        with pytest.raises(OSError, match="checkpoint"):
            dispatch(root, "daily", registry, now=DUE)
    first = root / "daily" / str(FIRST) / "1.json"
    assert first.exists()
    assert dispatch(root, "daily", registry, now=DUE + timedelta(hours=1)) == [first]
    assert dispatch(root, "daily", registry, now=DUE + timedelta(hours=2)) == []
    assert list(first.parent.glob("*.json")) == [first]


def test_command_requires_explicit_activation_then_runs_without_a_planned_env(daily, monkeypatch, capsys):
    from src.nautilus_daily.dispatch import main

    root, run, _ = daily
    registry = run.parent / "private"
    cmd = ["--series", "pending", "--root", str(root), "--registry", str(registry)]
    monkeypatch.delenv("PLANNED", raising=False)
    with pytest.raises(SystemExit):
        main(cmd)
    assert "启用" in capsys.readouterr().err
    main([*cmd, "--enable"])
    assert capsys.readouterr().out.strip() == "waiting"
    main(cmd)
    assert capsys.readouterr().out.strip() == "waiting"
    assert not (root / "pending").exists()


@pytest.mark.parametrize("missing", ["--series", "--root", "--registry"])
def test_command_names_the_missing_schedule_argument(tmp_path, capsys, missing):
    from src.nautilus_daily.dispatch import main

    args = {"--series": "daily", "--root": str(tmp_path / "pub"), "--registry": str(tmp_path / "state")}
    del args[missing]
    with pytest.raises(SystemExit) as rejected:
        main([part for pair in args.items() for part in pair])
    assert rejected.value.code == 2 and missing in capsys.readouterr().err.splitlines()[-1]


def test_damaged_old_revision_does_not_block_a_ready_new_day(daily):
    from src.nautilus_daily.exporter import publish

    root, run, validation = daily
    registry = run.parent / "private"
    dispatch(root, "daily", registry, now=DUE - timedelta(hours=2), enable=True)
    first = publish(root, "daily", FIRST, registry=registry, now=DUE + timedelta(hours=1))
    first.with_name("2.json").write_bytes(b"{")
    tomorrow = FIRST + timedelta(days=1)
    register(root, "daily", tomorrow, registry, run, validation, source="perp", exit_code=0)
    when = DUE + timedelta(days=1)
    with pytest.raises(Invalid, match=f"{FIRST} UTC .*JSON"):
        dispatch(root, "daily", registry, now=when)
    assert read_day(root, read_binding(root, "daily"), tomorrow)["status"] == "complete"
    assert first.with_name("2.json").read_bytes() == b"{"
    first.with_name("2.json").unlink()
    assert dispatch(root, "daily", registry, now=when)[0] == first
    assert not dispatch(root, "daily", registry, now=when)
