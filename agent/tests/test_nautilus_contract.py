"""Only consistent v1 evidence may be read from the handoff."""

import json
from datetime import timedelta

import pytest

from src.nautilus_daily.contract import Invalid, read_binding, read_day
from src.nautilus_daily.exporter import publish
from .test_nautilus_daily import FIRST, SERIES, daily as daily, replay as replay, write


@pytest.mark.parametrize(
    "change",
    [
        {"series_id": "another"},
        {"source_task": "../other"},
        {"timezone": "Asia/Shanghai"},
        {"currency": "USD"},
        {"mode": "live"},
        {"strategy_version": "unstable"},
        {"capital": "0", "path_id": "BTCUSDT-0-adaptive"},
    ],
)
def test_series_requires_all_pinned_dimensions(replay, change):
    root, _ = replay
    binding = read_binding(root, SERIES)
    write(root / SERIES / "series.json", dict(binding, **change))
    with pytest.raises(Invalid):
        read_binding(root, SERIES)


@pytest.mark.parametrize(
    "change",
    [
        {"win_rate": "0.5"},  # The second day has exactly one closed trade.
        {"engine_version": "2..."},
        {"published_at": "2025-04-10T05:00:01+00:99"},
        {"published_at": "2025-04-10T07:59:59+08:00"},
        {"period_start": "2025-04-08T00:00:00+00:00"},
        {"period_end": "2025-04-11T00:00:00+00:00"},
        {"run_id": None, "freeze_id": None, "engine_version": None},
        {"revision": 2},
        {"reason": "更正事件"},
        {"gaps": ["事件缺失或乱序"]},
        {"event_range": [-1, 2]},
        {"event_range": [650, 2**63]},
        {"event_range": [650, 650], "submitted": 1},
        {"event_range": [650, True]},
        {"closing": {"wealth": "55140.74271234"}},
        {"withdrawn": "1"},
    ],
)
def test_inconsistent_summary_is_rejected(replay, change):
    root, run = replay
    day = FIRST + timedelta(days=1)
    path = publish(root, SERIES, day, run=run)
    write(path, dict(json.loads(path.read_bytes()), **change))
    with pytest.raises(Invalid):
        read_day(root, read_binding(root, SERIES), day)


def test_count_overflow_identifies_the_bad_counter_before_reconciling_activity(replay):
    root, run = replay
    path = publish(root, SERIES, FIRST, run=run)
    write(path, dict(json.loads(path.read_bytes()), signals=2**63))
    with pytest.raises(Invalid, match="signals"):
        read_day(root, read_binding(root, SERIES), FIRST)


def test_funding_and_transfers_each_need_their_own_event(replay):
    root, run = replay
    path = publish(root, SERIES, FIRST, run=run)
    binding = read_binding(root, SERIES)
    data = read_day(root, binding, FIRST)
    # One signal, one submission, three fills, funding and two transfers.
    data.update(topup="1", withdrawn="1", event_range=[598, 605])
    data["closing"].update(reserve="39999", withdrawn="1")
    write(path, data)
    assert read_day(root, binding, FIRST)["event_range"] == [598, 605]
    write(path, dict(data, event_range=[598, 604]))
    with pytest.raises(Invalid, match="事件范围"):
        read_day(root, binding, FIRST)


@pytest.mark.parametrize(("reserve", "withdrawn"), [("-1", "40001"), ("40001", "-1")])
def test_negative_reserves_or_cumulative_withdrawals_cannot_balance_a_report(replay, reserve, withdrawn):
    root, run = replay
    path = publish(root, SERIES, FIRST, run=run)
    binding = read_binding(root, SERIES)
    data = read_day(root, binding, FIRST)
    for state in (data["opening"], data["closing"]):
        state.update(reserve=reserve, withdrawn=withdrawn)
    write(path, data)
    with pytest.raises(Invalid, match="财富分项"):
        read_day(root, binding, FIRST)


def test_impossible_gap_date_at_month_boundary_is_rejected(replay):
    root, run = replay
    day = FIRST.replace(day=30)
    path = publish(root, SERIES, day, run=run)
    data = json.loads(path.read_bytes())
    write(path, dict(data, gap_start="2025-04-31T01:00:00+00:00"))
    with pytest.raises(Invalid, match="缺口时间"):
        read_day(root, read_binding(root, SERIES), day)


def test_only_valid_successors_can_replace_a_pinned_revision(replay):
    root, run = replay
    path = publish(root, SERIES, FIRST, run=run)
    binding = read_binding(root, SERIES)
    known = {}
    data = read_day(root, binding, FIRST, known)
    resent = dict(reversed(list(data.items())), published_at=data["period_end"])
    write(path, resent)
    assert read_day(root, binding, FIRST, known) == resent
    write(path, dict(resent, signals=2))
    with pytest.raises(Invalid, match="冲突"):
        read_day(root, binding, FIRST, known)
    write(path, resent)
    for parent, reason in ((0, "更正事件"), (1, None)):
        write(path.with_name("2.json"), dict(data, revision=2, supersedes=parent, reason=reason))
        with pytest.raises(Invalid, match="前版|原因"):
            read_day(root, binding, FIRST, known)


def test_a_single_missing_minute_is_a_gap_not_zero_activity(daily):
    root, run, _ = daily
    path = publish(root, "daily", FIRST, registry=run.parent / "missing")
    binding = read_binding(root, "daily")
    data = read_day(root, binding, FIRST)
    point = "2025-04-08T00:24:00+00:00"
    gap = dict(data, gap_start=point, gap_end=point, gaps=["分钟财富不平"])
    write(path, gap)
    assert read_day(root, binding, FIRST)["fills"] is None
    for change in ({"fills": 0}, {"gaps": ["unknown"]}, {"affected": []}, {"run_id": "missing"}):
        write(path, dict(gap, **change))
        with pytest.raises(Invalid):
            read_day(root, binding, FIRST)


def test_zero_fills_do_not_imply_zero_change_or_unbounded_activity(replay):
    root, run = replay
    day = FIRST + timedelta(days=2)
    path = publish(root, SERIES, day, run=run)
    binding = read_binding(root, SERIES)
    data = read_day(root, binding, day)
    closing = dict(data["closing"], account="15141.74271234", floating="1", wealth="55141.74271234")
    quiet = dict(data, event_range=None, closing=closing, wealth_delta="1")
    write(path, quiet)
    assert read_day(root, binding, day)["wealth_delta"] == "1"
    write(path, dict(quiet, signals=1))
    with pytest.raises(Invalid, match="事件范围"):
        read_day(root, binding, day)
    write(path, dict(quiet, signals=1, event_range=[0, 0]))
    assert read_day(root, binding, day)["signals"] == 1
    write(path, dict(data, gross="1", taker="1"))
    with pytest.raises(Invalid, match="活动记录"):
        read_day(root, binding, day)


@pytest.mark.parametrize("rate", ["0", "0.5"])
def test_realizable_win_rates_taker_costs_and_cumulative_withdrawals(replay, rate):
    root, run = replay
    day = FIRST + timedelta(days=1)
    path = publish(root, SERIES, day, run=run)
    binding = read_binding(root, SERIES)
    data = read_day(root, binding, day)
    opening = dict(data["opening"], account="12349.33331749", withdrawn="10")
    closing = dict(data["closing"], account="15128.74271234", withdrawn="12")
    data.update(opening=opening, closing=closing, withdrawn="2", maker="0", taker=data["maker"])
    write(path, dict(data, fills=2, closed=2, win_rate=rate))
    assert read_day(root, binding, day)["win_rate"] == rate


def test_reader_bounds_and_smallest_positive_whole_capital(replay):
    root, _ = replay
    binding = dict(read_binding(root, SERIES), capital="1", path_id="BTCUSDT-1-adaptive")
    path = root / SERIES / "series.json"
    path.write_bytes(json.dumps(binding).encode().ljust(65536))
    assert read_binding(root, SERIES) == binding
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(Invalid, match="大小"):
        read_binding(root, SERIES)


def test_day_must_be_a_directory(replay):
    root, _ = replay
    (root / SERIES / FIRST.isoformat()).write_text("{}")
    with pytest.raises(Invalid, match="文件类型"):
        read_day(root, read_binding(root, SERIES), FIRST)
