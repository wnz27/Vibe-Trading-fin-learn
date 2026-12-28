"""Run with the isolated v2 interpreter (--noconftest), without network access."""

import json
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

import pytest

pytest.importorskip("examples.backtest.perp_tranche")

from .experiment_market import BEGIN, market
from src.evidence import catalog, v2_catalog
from src.experiments.v2_runner import execute, installed_versions
from src.experiments.v2_template import DEFAULTS
from src.nautilus_daily.contract import Record, digest
from src.nautilus_daily.okx import HOUR

Replay = Callable[..., Record]


@pytest.fixture
def run(tmp_path: Path, request: pytest.FixtureRequest) -> Replay:
    return _trial(tmp_path, getattr(request, "param", None))


def _freeze(tmp_path, adjust=None):
    instrument, streams = market("BTC")
    if adjust:
        adjust({k: (s, v) for k, s, v in streams})
    inputs = {}
    for purpose, series, rows in streams:
        kind = purpose if purpose in {"funding", "book"} else "catalog"
        identity = dict(kind=kind, instrument=instrument, series=series, revision={}, checksum=digest({"rows": rows}))
        key = digest(identity)
        folder = tmp_path / key
        folder.mkdir()
        if kind == "catalog":
            metadata = catalog.publish(folder, instrument, series, rows, native=v2_catalog.run)
        else:
            (folder / "records.json").write_text(json.dumps(rows))
            metadata = {"records_checksum": identity["checksum"]}
        inputs[purpose] = dict(kind=kind, identity=identity, metadata=metadata, id=key)

    return inputs


def _trial(tmp_path, adjust=None):
    inputs = _freeze(tmp_path, adjust)
    frozen = installed_versions()

    def replay(arm, archive=None, binding=None, **parameters):
        return execute(str(tmp_path), inputs, DEFAULTS | parameters, arm, frozen, archive, binding)

    return replay


def test_two_arms_fill_only_after_first_complete_minute_and_balance(run: Replay, tmp_path: Path) -> None:
    for arm, completion, fee, funding, wealth in (
        ("A", 16, "0.22316", "-0.16", "50005.61684"),
        ("B", 30, "1.212", "-0.30", "49968.488"),
    ):
        binding = dict(run_id="original", path_id=f"BTC-{arm}", freeze_id="development")
        path = run(arm, tmp_path / arm, binding)
        proof = json.loads((tmp_path / arm / "receipt.json").read_text())
        assert set(proof["files"]) == {"events.jsonl", "wealth.csv.gz", "terminal.json", "metrics.json"}
        assert proof["result"] == digest(path)
        assert proof["binding"] == binding
        metrics = json.loads((tmp_path / arm / "metrics.json").read_text())["development"]
        assert metrics["unexpected_taker"] == 0
        events = path["events"]
        (signal,) = [e for e in events if e["kind"] == "signal"]
        assert signal["time"] == BEGIN + 5 * HOUR
        assert signal["signal_id"] == f"BTC-USDT-SWAP.OKX:long:{signal['time']}"
        assert [e["sequence"] for e in events] == list(range(1, len(events) + 1))
        rates = [e for e in events if e["kind"] == "rate"]
        assert [e["time"] for e in rates] == [BEGIN + i * HOUR for i in (8, 16, 24)]
        assert all("signal_id" not in e and e["available_at"] == e["time"] + 1 for e in rates)
        (plan,) = [e for e in events if e["kind"] == "plan"]
        assert (plan["unused"], plan["reason"]) == ("60" if arm == "A" else "0", "approved")
        submit = [e for e in events if e["kind"] == "submit" and e["leg"] == "entry"]
        assert len(submit) == (3 if arm == "A" else 1)
        assert submit[0]["time"] == signal["time"] + 500
        assert [(e["order_id"], e["tier"]) for e in submit] == [(f"o{i}", i) for i in range(1, len(submit) + 1)]
        assert all(e["tier"] == 0 for e in events if e.get("leg") == "exit")
        assert [e["reason"] for e in events if e["kind"] == "cancel"] == (["expired", "expired"] if arm == "A" else [])
        assert [e for e in events if e["kind"] == "arrive"][0]["time"] == signal["time"] + 700
        fills = [e for e in events if e["kind"] == "fill"]
        assert fills[0]["before"] == "0"
        assert [e["trade_id"] for e in fills] == [f"t{i}" for i in range(1, len(fills) + 1)]
        assert fills[0]["time"] == signal["time"] + (180000 if arm == "A" else 120000)
        assert [e["quantity"] for e in fills] == (["4", "6", "6"] if arm == "A" else ["12", "18"])
        assert [e["price"] for e in fills] == (["100", "100", "99"] if arm == "A" else ["101", "101"])
        assert sum(Decimal(e["quantity"]) for e in fills) == completion
        assert sum(Decimal(e["fee"]) for e in fills) == Decimal(fee)
        assert sum(Decimal(e["amount"]) for e in events if e["kind"] == "funding") == Decimal(funding)
        assert Decimal(path["closing"]["wealth"]) == Decimal(wealth)
        assert Decimal(path["closing"]["difference"]) == 0


def _other_hour(streams):
    quote = streams["book"][1][0]
    quote["time"] -= HOUR
    quote["available_at"] -= HOUR


@pytest.mark.parametrize("run", [_other_hour], indirect=True)
def test_missing_book_identifies_first_affected_signal_but_does_not_block_filtered_path(run: Replay) -> None:
    with pytest.raises(ValueError, match="BTC-USDT-SWAP.OKX:long:1767330000000"):
        run("A")
    assert not any(e["kind"] == "submit" for e in run("A", volume="21")["events"])


def _cut(streams, cut=BEGIN + 5 * HOUR + 7 * 60000):
    for purpose, (series, rows) in streams.items():
        if purpose != "warmup":
            series["end"] = cut + int(purpose in ("book", "funding"))
            rows[:] = [r for r in rows if r["time"] < series["end"]]


@pytest.mark.parametrize("run", [_cut], indirect=True)
def test_truncated_development_preserves_open_risk_and_minute_wealth(run: Replay, tmp_path: Path) -> None:
    path = run("A")
    (tmp_path / "full").mkdir()
    full = _trial(tmp_path / "full")("A")
    assert path["events"] == [e for e in full["events"] if e["time"] <= path["end"]]
    assert path["minutes"] == full["minutes"][:307]
    assert len(path["minutes"]) == 307
    assert path["minutes"][-1]["wealth"] == "50005.77684"
    assert path["closing"]["position"] == "16"
    assert not any(e["kind"] == "cancel" for e in path["events"])


def _low_during_guard_latency(streams):
    streams["trade"][1][302]["low"] = "97"


@pytest.mark.parametrize("run", [_low_during_guard_latency], indirect=True)
def test_stop_cannot_use_intrabar_low_before_its_arrival(run: Replay) -> None:
    path = run("B")
    assert path["closing"]["position"] == "30"


def _low_after_guard_latency(streams):
    streams["trade"][1][303]["low"] = "97"


@pytest.mark.parametrize("run", [_low_after_guard_latency], indirect=True)
def test_stop_executes_on_first_complete_eligible_minute(run: Replay) -> None:
    path = run("B")
    assert path["closing"]["position"] == "0"
    exit_fill = next(e for e in path["events"] if e["kind"] == "fill" and e["leg"] == "exit")
    assert exit_fill["time"] == BEGIN + 304 * 60000
    assert exit_fill["fee"] == "1.182"


def _late_funding(streams):
    rows = streams["trade"][1]
    fields = ("open", "high", "low", "close", "raw_volume")
    for i in reversed(range(len(rows))):
        rows[i].update({k: rows[max(i - 180, 0)][k] for k in fields})
    streams["book"][1][0].update(time=BEGIN + 8 * HOUR, available_at=BEGIN + 8 * HOUR + 500)
    streams["funding"][1][1]["rate"] = "0.001"


@pytest.mark.parametrize("run", [_late_funding], indirect=True)
def test_same_timestamp_settlement_cannot_filter_before_rate_publication(run: Replay) -> None:
    events = run("B")["events"]
    (signal,) = [e for e in events if e["kind"] == "signal"]
    assert signal["time"] == BEGIN + 8 * HOUR
    assert signal["filter_rate"] == "0"
    assert signal["filter_visible_at"] == BEGIN + 1


def _mirror(streams):
    for k in ("trade", "warmup"):
        for row in streams[k][1]:
            o, high, low, c = [str(200 - Decimal(row[k])) for k in ("open", "high", "low", "close")]
            row.update(open=o, high=low, low=high, close=c)
    streams["book"][1][0].update(bid="99", ask="100")


@pytest.mark.parametrize("run", [_mirror], indirect=True)
def test_short_receives_funding_for_actual_net_quantity(run: Replay) -> None:
    path = run("B")
    funding = [e for e in path["events"] if e["kind"] == "funding" and e["amount"] != "0"]
    assert [(e["position"], e["mark"], e["amount"]) for e in funding] == [("-30", "100", "0.3")]
    assert path["closing"]["difference"] == "0"


def test_ioc_consumes_only_one_close_and_never_retries_after_partial_or_zero_fill(run: Replay) -> None:
    for participation, expected in (("0.02", "18"), ("0.0001", "30")):
        events = run("B", participation=participation)["events"]
        (canceled,) = [e for e in events if e["kind"] == "cancel" and e["leg"] == "entry"]
        assert canceled["time"] == BEGIN + 302 * 60000
        assert canceled["quantity"] == expected
        assert len([e for e in events if e["kind"] == "submit" and e["leg"] == "entry"]) == 1


def test_step_downgrades_but_insufficient_margin_never_resizes(run: Replay) -> None:
    (plan,) = [e for e in run("A", budget="1500")["events"] if e["kind"] == "plan"]
    assert (plan["tiers"], plan["reason"], plan["unused"]) == (2, "contract_limits", "107")
    events = run("A", capital="100")["events"]
    assert [e["reason"] for e in events if e["kind"] == "skip"] == ["insufficient_margin"]
    assert not any(e["kind"] == "submit" for e in events)


def _several_books(streams):
    rows = streams["book"][1]
    rows[0]["time"] += 100
    rows.append(dict(time=BEGIN + 5 * HOUR + 200, available_at=BEGIN + 5 * HOUR + 250, bid="101", ask="102"))


@pytest.mark.parametrize("run", [_several_books], indirect=True)
def test_first_available_bbo_wins_over_earlier_observation_published_later(run: Replay) -> None:
    events = run("B")["events"]
    (quote,) = [e for e in events if e["kind"] == "quote"]
    assert (quote["time"], quote["ask"]) == (BEGIN + 5 * HOUR + 250, "102")


def test_changed_strategy_code_blocks_before_a_ledger_is_created(tmp_path: Path) -> None:
    versions = installed_versions()
    versions["strategy"] = "0" * 64
    with pytest.raises(ValueError, match="版本已变更"):
        execute(str(tmp_path), {}, DEFAULTS, "A", versions, tmp_path / "unapproved")
    assert not (tmp_path / "unapproved").exists()


def _all_levels(streams):
    streams["trade"][1][305].update(low="97.8", raw_volume="40000")


@pytest.mark.parametrize("run", [_all_levels], indirect=True)
def test_full_completion_still_compares_entry_fees_when_one_side_stops(run: Replay) -> None:
    from src.experiments.metrics import compare

    report = compare(run("A"), run("B"))
    assert report["verdict"] == "本批配对样本支持"
    assert report["paired"]["A"]["fee_per_10000"] == "1.4"
    assert report["paired"]["B"]["fee_per_10000"] == "4"


def _crossing_second_tier(streams):
    streams["book"][1][0].update(bid="98", ask="99")


@pytest.mark.parametrize("run", [_crossing_second_tier], indirect=True)
def test_post_only_tier_crossing_ask_is_submitted_but_rejected(run: Replay) -> None:
    events = run("A")["events"]
    (rejected,) = [e for e in events if e["kind"] == "reject"]
    assert rejected["reason"] == "post_only"
    assert (rejected["tier"], rejected["quantity"]) == (2, "10")
    assert not any(e["kind"] == "fill" and e["order_id"] == rejected["order_id"] for e in events)


def _second_signal(streams):
    rows = streams["trade"][1]
    for i in range(16 * 60, 19 * 60):
        o, h, low, c, v = [
            ("98", "103", "98", "102.8", "30000"),
            ("102.8", "103", "102", "102.6", "100"),
            ("102.6", "103", "102", "102.9", "100"),
        ][i // 60 - 16]
        rows[i].update(open=o, high=h, low=low, close=c, raw_volume=v)
    ts = BEGIN + 19 * HOUR
    streams["book"][1].append(dict(time=ts, available_at=ts + 500, bid="102.8", ask="103"))


@pytest.mark.parametrize("run", [_second_signal], indirect=True)
def test_same_later_signal_keeps_one_side_busy_while_other_can_submit(run: Replay) -> None:
    from src.experiments.metrics import compare

    a, b = run("A"), run("B")
    key = f"BTC-USDT-SWAP.OKX:long:{BEGIN + 19 * HOUR}"
    assert [e["signal_id"] for e in a["events"] if e["kind"] == "skip" and e["reason"] == "busy"] == [key]
    assert [e["signal_id"] for e in b["events"] if e["kind"] == "submit" and e["time"] >= BEGIN + 19 * HOUR] == [key]
    assert compare(a, b)["whole"]["A"]["skipped"] == 1


@pytest.mark.parametrize("offset", [0, 61000])
@pytest.mark.parametrize("arm", ["A", "B"])
def test_book_at_confirmation_or_after_minute_retains_all_candles(tmp_path: Path, offset: int, arm: str) -> None:
    at = BEGIN + 5 * HOUR + offset

    def set_book(streams: dict) -> None:
        streams["book"][1][0].update(time=at, available_at=at)

    path = _trial(tmp_path, set_book)(arm)
    assert len(path["minutes"]) == 1440
    events = path["events"]
    assert not any(e["kind"] == "reject" for e in events)
    assert next(e["time"] for e in events if e["kind"] == "submit") == at
    assert next(e["time"] for e in events if e["kind"] == "arrive") == at + 200
    minute = 302 if arm == "B" and offset == 0 else 303
    assert next(e["time"] for e in events if e["kind"] == "fill") == BEGIN + minute * 60000


def test_contract_quantity_and_margin_limits_are_inclusive(run: Replay) -> None:
    for budget, qty in (("101", "1"), ("35350", "350")):
        orders = [e for e in run("B", budget=budget)["events"] if e["kind"] == "submit" and e["leg"] == "entry"]
        assert [o["quantity"] for o in orders] == [qty]
    events = run("B", capital="500", budget="1477.5")["events"]
    assert any(e["kind"] == "submit" for e in events)


@pytest.mark.parametrize("run", [_second_signal], indirect=True)
def test_a_skipped_group_never_blocks_the_next_signal(run: Replay, tmp_path: Path) -> None:
    for options, reason in ((dict(budget="1"), "contract_limits"), (dict(capital="1000"), "insufficient_margin")):
        archive = tmp_path / reason
        path = run("B", archive, **options)
        counts = json.loads((archive / "metrics.json").read_text())["development"]["counts"]
        assert not counts.get("group_end")
        assert [e["reason"] for e in path["events"] if e["kind"] == "skip"] == [reason, reason]


@pytest.mark.parametrize("run,price", [(None, "101.2"), (_mirror, "98.9")], indirect=["run"])
def test_ioc_impact_is_adverse_and_all_liquidity_rounds_down(run: Replay, price: str) -> None:
    events = run("B", budget="1263", participation="0.019", impact="0.001")["events"]
    submit = next(e for e in events if e["kind"] == "submit")
    assert submit["quantity"] == "12"
    assert [(e["price"], e["quantity"]) for e in events if e["kind"] == "fill" and e["leg"] == "entry"] == [
        (price, "4"),
        (price, "7"),
    ]


@pytest.mark.parametrize("offset,expected", [(59800, 302), (59801, 303)])
def test_partial_minutes_do_not_count_as_passive_crosses(tmp_path: Path, offset: int, expected: int) -> None:
    def adjust(streams):
        streams["book"][1][0]["available_at"] = BEGIN + 5 * HOUR + offset
        streams["trade"][1][301]["low"] = "99.5"

    events = _trial(tmp_path, adjust)("A")["events"]
    assert next(e["time"] for e in events if e["kind"] == "fill") == BEGIN + expected * 60000


def test_last_full_minute_counts_but_a_touch_does_not(tmp_path: Path) -> None:
    def adjust(streams):
        streams["book"][1][0]["available_at"] = BEGIN + 5 * HOUR
        rows = streams["trade"][1]
        for i in (302, 303, 304):
            rows[i]["low"] = "100"
        rows[419].update(low="99.5", raw_volume="20000")

    events = _trial(tmp_path, adjust)("A")["events"]
    assert next(e["time"] for e in events if e["kind"] == "fill") == BEGIN + 7 * HOUR


@pytest.mark.parametrize("minutes", [300, 301])
def test_confirm_or_quote_at_end_is_skipped(tmp_path: Path, minutes: int) -> None:
    def adjust(streams):
        end = BEGIN + minutes * 60000
        streams["book"][1][0]["available_at"] = end
        _cut(streams, end)

    events = _trial(tmp_path, adjust)("B")["events"]
    assert not any(e["kind"] == "submit" for e in events)
    (skipped,) = [e for e in events if e["kind"] == "skip"]
    assert skipped["reason"] == "end"
    assert skipped["signal_id"] == next(e["signal_id"] for e in events if e["kind"] == "signal")
    assert any(e["kind"] == "quote" for e in events) == (minutes == 301)


def test_dual_touch_takes_nearest_extreme_first(tmp_path: Path) -> None:
    def adjust(streams):
        streams["trade"][1][305].update(high="105", low="96", raw_volume="100000")

    events = _trial(tmp_path, adjust)("B")["events"]
    exit_fill = next(e for e in events if e["kind"] == "fill" and e["leg"] == "exit")
    assert (exit_fill["action"], exit_fill["price"]) == ("take", "104.6")


def test_busy_signal_cannot_reprice_existing_protection(tmp_path: Path) -> None:
    def adjust(streams):
        _second_signal(streams)
        streams["book"][1][-1].update(bid="110", ask="111")

    path = _trial(tmp_path, adjust)("A")
    assert path["closing"]["position"] == "16"
    assert not any(e["kind"] == "fill" and e["leg"] == "exit" for e in path["events"])
