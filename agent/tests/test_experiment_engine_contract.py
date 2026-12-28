"""Offline v2 stream, order and receipt contracts. Run with the isolated v2 interpreter."""

import json
import sys
from copy import deepcopy
from pathlib import Path

import pytest

pytest.importorskip("examples.backtest.perp_tranche")

from .experiment_market import BEGIN, END
from .test_experiment_engine import _cut, _freeze, _trial
from src.evidence import catalog
from src.experiments import v2_runner as runner
from src.experiments.v2_template import DEFAULTS
from src.nautilus_daily.contract import digest
from src.nautilus_daily.okx import DAY, HOUR


def test_invalid_detail_row_cannot_borrow_previous_availability(tmp_path: Path) -> None:
    inputs = _freeze(tmp_path)
    trade = inputs["trade"]
    path = tmp_path / trade["id"] / "details.json"
    rows = json.loads(path.read_bytes())
    rows[1] = rows[0]
    path.write_text(json.dumps(rows, sort_keys=True, separators=(",", ":")))
    trade["metadata"]["details_checksum"] = catalog.checksum(rows)
    with pytest.raises(ValueError, match=f"trade .*{BEGIN + 60000}"):
        runner.execute(tmp_path, inputs, DEFAULTS, "A", runner.installed_versions())


def test_catalog_kind_must_match_frozen_identity(tmp_path: Path) -> None:
    inputs = _freeze(tmp_path)
    trade = inputs["trade"]
    trade["identity"]["kind"] = "mark"
    key = digest(trade["identity"])
    (tmp_path / trade["id"]).rename(tmp_path / key)
    trade["id"] = key
    with pytest.raises(ValueError, match="trade 输入身份不一致"):
        runner.execute(tmp_path, inputs, DEFAULTS, "A", runner.installed_versions())


@pytest.fixture(scope="module")
def frozen(tmp_path_factory):
    folder = tmp_path_factory.mktemp("frozen")
    return folder, _freeze(folder), runner.installed_versions()


def test_installed_interpreter_is_the_executing_python() -> None:
    assert runner.installed_versions()["runtime"] == sys.version.split()[0]


def test_wrong_trade_identity_coverage_or_known_gap_stops_before_orders(frozen) -> None:
    folder, approved, versions = frozen
    inputs = deepcopy(approved)
    inputs["trade"]["id"] = "0" * 64
    with pytest.raises(ValueError, match="trade 输入身份"):
        runner.execute(folder, inputs, DEFAULTS, "A", versions)
    inputs = deepcopy(approved)
    trade = inputs["trade"]
    trade["metadata"]["gaps"] = [{"reason": "missing"}]
    with pytest.raises(ValueError, match="trade 行情缺口"):
        runner.execute(folder, inputs, DEFAULTS, "A", versions)
    trade["identity"]["series"]["source"] = "other"
    trade["id"] = digest(trade["identity"])
    with pytest.raises(ValueError, match="trade 覆盖区间"):
        runner.execute(folder, inputs, DEFAULTS, "A", versions)
    inputs = deepcopy(approved)
    inputs["book"]["metadata"]["records_checksum"] = "0" * 64
    with pytest.raises(ValueError, match="book 记录损坏"):
        runner.execute(folder, inputs, DEFAULTS, "A", versions)


def test_only_positive_utc_development_intervals_up_to_245_days(frozen) -> None:
    folder, inputs, versions = frozen
    for length in (0, 60001, 246 * DAY, 245 * DAY):
        request = deepcopy(inputs)
        trade = request["trade"]
        trade["identity"]["series"]["end"] = BEGIN + length
        trade["id"] = digest(trade["identity"])
        # A valid length still cannot read bars bound to a different interval.
        expected = "trade 行情缺口" if length == 245 * DAY else "开发区间无效"
        with pytest.raises(ValueError, match=expected):
            runner.execute(folder, request, DEFAULTS, "A", versions)


def test_unavailable_and_missing_minutes_cannot_be_dropped(tmp_path: Path) -> None:
    inputs = _freeze(tmp_path)
    versions = runner.installed_versions()
    trade = inputs["trade"]
    path = tmp_path / trade["id"] / "details.json"
    rows = json.loads(path.read_bytes())
    rows[-1]["available_at"] += 1
    for details in [rows, rows[:-1]]:
        path.write_text(json.dumps(details, sort_keys=True, separators=(",", ":")))
        trade["metadata"]["details_checksum"] = catalog.checksum(details)
        with pytest.raises(ValueError):
            runner.execute(tmp_path, inputs, DEFAULTS, "A", versions)


def _replace_rows(folder, frozen, purpose, rows):
    inputs = deepcopy(frozen)
    data = inputs[purpose]
    data["metadata"]["records_checksum"] = data["identity"]["checksum"] = digest({"rows": rows})
    data["id"] = digest(data["identity"])
    path = folder / data["id"]
    path.mkdir(exist_ok=True)
    (path / "records.json").write_text(json.dumps(rows))
    return inputs


def test_funding_coverage_and_visibility_boundary(frozen) -> None:
    folder, inputs, versions = frozen
    rows = json.loads((folder / inputs["funding"]["id"] / "records.json").read_bytes())
    rows[0]["available_at"] = BEGIN
    path = runner.execute(folder, _replace_rows(folder, inputs, "funding", rows), DEFAULTS, "B", versions)
    signal = next(e for e in path["events"] if e["kind"] == "signal")
    assert signal["filter_visible_at"] == BEGIN
    rows[-1]["available_at"] = rows[-1]["time"] + HOUR
    for changed in [rows, rows[:-1]]:
        with pytest.raises(ValueError):
            runner.execute(folder, _replace_rows(folder, inputs, "funding", changed), DEFAULTS, "B", versions)


def test_bad_ticks_crossed_quotes_and_stale_book_never_become_orders(frozen) -> None:
    folder, inputs, versions = frozen
    ts = BEGIN + 5 * HOUR
    row = dict(time=ts, available_at=ts, bid="100", ask="101")
    for change in ({"bid": "100.01"}, {"ask": "101.01"}, {"ask": "100"}, {"bid": "0"}, {"available_at": ts - 1}):
        with pytest.raises(ValueError, match="盘口无效"):
            runner.execute(folder, _replace_rows(folder, inputs, "book", [row | change]), DEFAULTS, "A", versions)
    expired = [dict(row, available_at=ts + HOUR)]
    with pytest.raises(ValueError, match="缺少信号盘口"):
        runner.execute(folder, _replace_rows(folder, inputs, "book", expired), DEFAULTS, "A", versions)


def test_same_visibility_prefers_first_quote_even_below_one_usdt(frozen) -> None:
    folder, inputs, versions = frozen
    ts = BEGIN + 5 * HOUR
    rows = [
        dict(time=ts, available_at=ts, bid="0.5", ask="1"),
        dict(time=ts + 1, available_at=ts + 1, bid="1", ask="2"),
    ]
    # Exercise zero-lag visibility and a sub-unit price without opening a position.
    path = runner.execute(folder, _replace_rows(folder, inputs, "book", rows), DEFAULTS, "B", versions)
    quote = next(e for e in path["events"] if e["kind"] == "quote")
    assert quote["bid"] == "0.5"
    rows[0].update(available_at=ts + 1, bid="99", ask="100")
    path = runner.execute(folder, _replace_rows(folder, inputs, "book", rows), DEFAULTS, "B", versions)
    quote = next(e for e in path["events"] if e["kind"] == "quote")
    assert quote["bid"] == "99"


def test_published_funding_at_threshold_filters_long_before_submission(tmp_path: Path) -> None:
    def at_cap(streams):
        streams["funding"][1][0]["rate"] = "0.0003"

    events = _trial(tmp_path, at_cap)("B")["events"]
    (filtered,) = [e for e in events if e["kind"] == "filter"]
    assert filtered["direction"] == "long"
    assert filtered["reason"] == "funding_filter"
    assert filtered["filter_rate"] == "0.0003"
    assert filtered["filter_visible_at"] == BEGIN + 1
    assert not any(e["kind"] in ("signal", "submit") for e in events)


def test_quote_published_after_cutoff_cannot_open_a_position(tmp_path: Path) -> None:
    end = BEGIN + 5 * HOUR + 60000

    def delayed(streams):
        streams["book"][1][0]["available_at"] = end + 1
        _cut(streams, end)

    path = _trial(tmp_path, delayed)("B")
    assert [event["kind"] for event in path["events"]] == ["pulse", "signal"]
    assert path["minutes"][-1]["time"] == end
    assert path["closing"]["position"] == "0"


def test_timeout_closes_after_one_day_and_withdraws_settled_gain(tmp_path: Path) -> None:
    from decimal import Decimal

    def extend(streams):
        # Stay below the 20% take-profit until the 24h holding limit.
        end = END + 6 * HOUR
        for purpose in ("trade", "mark"):
            series, rows = streams[purpose]
            series["end"] = end
            bar = dict(rows[-1], open="119", high="119", low="119", close="119")
            if purpose == "trade":
                bar["raw_volume"] = "100000"
            rows.extend(dict(bar, time=ts) for ts in range(END, end, 60000))
        for purpose in ("book", "funding"):
            streams[purpose][0]["end"] = end + 1

    path = _trial(tmp_path, extend)("B", capital="1200", take="0.2")
    events = path["events"]
    entry = next(e for e in events if e["kind"] == "fill")
    cleanup = next(e for e in events if e["kind"] == "submit" and e["action"] == "cleanup")
    assert cleanup["reason"] == "timeout"
    assert cleanup["time"] == entry["time"] + DAY
    (transfer,) = [e for e in events if e["kind"] == "transfer"]
    assert transfer["reason"] == "withdraw"
    assert transfer["signal_id"] == cleanup["signal_id"] == entry["signal_id"]
    assert transfer["sequence"] > max(e["sequence"] for e in events if e["kind"] == "fill")
    assert Decimal(transfer["amount"]) == 1200 - Decimal(path["closing"]["wealth"]) < 0
    assert path["closing"]["position"] == path["closing"]["difference"] == "0"


def test_ioc_rounds_up_arrival_and_guards_delay_until_next_close() -> None:
    from unittest.mock import Mock

    from src.experiments.v2_strategy import Comparison, MinuteLatency, MINUTE, MS

    strategy = Mock(
        spec=Comparison,
        arm="B",
        delay=200 * MS,
        active=True,
        mark_time=0,
        limits=None,
        exiting=False,
    )
    model = MinuteLatency(strategy)
    for late in (-1, 0, 1):
        now = MINUTE - strategy.delay + late
        strategy.quote = (now, "100", "101")
        assert now + model.get_insert_latency(None, now) == (3 if late > 0 else 2) * MINUTE
    strategy.mark_time = 3 * MINUTE
    strategy.limits = ("98.5", "105")
    assert model.get_insert_latency(None, 3 * MINUTE) == MINUTE
    strategy.exiting = True
    assert model.get_insert_latency(None, 3 * MINUTE) == strategy.delay
    assert model.get_delete_latency(None, 3 * MINUTE) == strategy.delay


def test_approved_margin_and_execution_policy_reach_the_native_venue(frozen) -> None:
    from decimal import Decimal
    from unittest.mock import Mock, patch

    from src.experiments import v2_strategy

    folder, inputs, versions = frozen
    native_engine = v2_strategy.BacktestEngine
    engine = None

    def connect(config):
        nonlocal engine
        assert config.bypass_logging and not config.run_analysis
        engine = Mock(wraps=native_engine(config))
        return engine

    with patch.object(v2_strategy, "BacktestEngine", connect):
        result = runner.execute(folder, inputs, DEFAULTS, "B", versions)
    assert result["closing"]["difference"] == "0"
    assert engine is not None
    args = engine.add_venue.call_args.kwargs
    assert args["liquidation_enabled"] and args["bar_adaptive_high_low_ordering"] and args["liquidity_consumption"]
    trial = engine.add_strategy.call_args.args[0].trial
    assert not trial.diagnostic
    assert trial.tape.rules.notional == 0
    margin = Decimal(trial.tape.item.to_dict()["margin_init"])
    assert args["default_leverage"] == 15
    assert margin == (Decimal(1) / 15).quantize(Decimal("1e-28"))


@pytest.mark.parametrize("fault", ["transfer", "missing_point"])
def test_incomplete_native_accounting_prevents_publication(frozen, tmp_path: Path, fault: str) -> None:
    from unittest.mock import patch

    from src.experiments import v2_strategy

    folder, inputs, versions = frozen
    native = v2_strategy.replay

    def incomplete(tape, start, end, parameters, arm):
        result, *market = native(tape, start, end, parameters, arm)
        if fault == "transfer":
            result.events.append({"kind": "transfer_failed", "ts": end})
        else:
            result.points.pop()
        return result, *market

    archive = tmp_path / "invalid"
    with patch.object(v2_strategy, "replay", incomplete), pytest.raises(ValueError):
        runner.execute(folder, inputs, DEFAULTS, "B", versions, archive)
    assert not archive.exists()
