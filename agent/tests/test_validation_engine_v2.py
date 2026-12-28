"""Independent v2 acceptance at the native ledger boundary, with no online inputs."""

import json
from decimal import Decimal
from pathlib import Path

import pytest

pytest.importorskip("examples.backtest.perp_tranche")

from . import experiment_market, validation_market
from .test_validation_engine import CRITERIA
from src.evidence import catalog, v2_catalog
from src.experiments import metrics, v2_runner, v2_template
from src.nautilus_daily.contract import digest
from src.validations import engine, v2_runner as validation


def freeze(directory: Path, market: tuple) -> dict:
    instrument, streams = market
    inputs = {}
    for purpose, series, rows in streams:
        kind = purpose if purpose in {"funding", "book"} else "catalog"
        identity = dict(kind=kind, instrument=instrument, series=series, revision={}, checksum=digest({"rows": rows}))
        key = digest(identity)
        folder = directory / key
        folder.mkdir()
        if kind == "catalog":
            metadata = catalog.publish(folder, instrument, series, rows, native=v2_catalog.run)
        else:
            (folder / "records.json").write_text(json.dumps(rows))
            metadata = {"records_checksum": identity["checksum"]}
        inputs[purpose] = dict(kind=kind, identity=identity, metadata=metadata, id=key)
    return inputs


def replay(
    folder: Path,
    inputs: dict,
    arm: str,
    *,
    params: dict | None = None,
    scenario: str = "original",
    cutoff: int | None = None,
    stage: str = "rolling",
) -> dict:
    versions = v2_runner.installed_versions()
    params = params or v2_template.DEFAULTS
    base = inputs["trade"]["identity"]["instrument"]["base"]
    binding = dict(
        run_id="run",
        path_id=f"{base}-{arm}",
        freeze_id="approved",
        stage=stage,
        scenario=scenario,
        window="utc",
        registration="sealed",
    )
    approval = engine.proof(inputs, params, arm, versions, binding, cutoff)
    folder.with_name(folder.name + ".permit").write_text(digest(approval))
    receipt = validation.execute(str(folder.parent), inputs, str(folder), approval)
    return engine.verify(folder, inputs, params, versions, binding, arm=arm, cutoff=cutoff, **receipt)


@pytest.mark.parametrize("base,window", [("BTC", 1), ("ETH", 2), ("BTC", 3), ("ETH", 4)])
def test_multiwindow_sample_is_paired_and_closed(tmp_path: Path, base: str, window: int) -> None:
    inputs = freeze(tmp_path, validation_market.market(base, window))
    paths = []
    for arm in ("A", "B"):
        folder = tmp_path / arm
        path = replay(folder, inputs, arm, stage="final" if window == 4 else "rolling")
        for key in ("prefix", "observation", "seal", "halted"):
            path.pop(key)
        stats = json.loads((folder / "metrics.json").read_text())["development"]
        paths.append(path)
        assert stats["closed"] == 2
        if arm == "A":
            assert Decimal(stats["wealth"]) > 50_000
            assert (Decimal(stats["drawdown"]) > Decimal("0.004")) == (window == 4 and base == "ETH")
    report = metrics.compare(*paths)
    assert len(report["included"]) == 2
    assert Decimal(report["whole"]["delta"]["wealth_delta"]) > 0


def test_native_prefix_and_immutable_receipt(tmp_path: Path) -> None:
    folder = tmp_path / "original"
    inputs = freeze(tmp_path, validation_market.market("BTC", 1))
    versions = v2_runner.installed_versions()
    binding = dict(
        run_id="rolling",
        path_id="BTC-A",
        freeze_id="approved",
        stage="rolling",
        scenario="original",
        window="utc",
        registration="sealed",
    )
    cutoff = validation_market.start(1) + 303 * 60000
    approval = engine.proof(inputs, v2_template.DEFAULTS, "A", versions, binding, cutoff)
    (tmp_path / "original.permit").write_text(digest(approval))
    receipt = validation.execute(str(tmp_path), inputs, str(folder), approval)
    actual = engine.verify(folder, inputs, v2_template.DEFAULTS, versions, binding, arm="A", cutoff=cutoff, **receipt)
    assert actual["prefix"] is None
    assert actual["observation"][-2:] == ["90", "95"]
    assert actual["closing"]["wealth"] == "50208.3032"
    assert not actual["halted"]
    checkpoint = json.loads((folder / "prefix" / "terminal.json").read_text())
    assert Decimal(checkpoint["net"]) == 30
    assert set(checkpoint["pending"].values()) == {"stop", "take"}

    args = dict(arm="A", cutoff=cutoff, seal=actual["seal"])
    assert engine.verify(folder, inputs, v2_template.DEFAULTS, versions, binding, **args) == actual
    (folder / "prefix" / "events.jsonl").write_text("")
    with pytest.raises(ValueError, match="校验"):
        engine.verify(folder, inputs, v2_template.DEFAULTS, versions, binding, **args)


def test_prefix_locates_first_difference_when_a_quote_is_lost(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    inputs = freeze(tmp_path, validation_market.market("BTC", 1))
    start = validation_market.start(1)
    truncate = validation._truncate

    def lose_quote(tape, cutoff):
        prefix = truncate(tape, cutoff)
        prefix.quotes.clear()
        return prefix

    monkeypatch.setattr(validation, "_truncate", lose_quote)
    result = replay(tmp_path / "changed", inputs, "A", cutoff=start + 303 * 60000)
    diff = result["prefix"]
    assert diff["path_id"] == "BTC-A" and diff["event"] and diff["field"]
    assert start + 300 * 60000 <= diff["time"] <= start + 301 * 60000
    assert diff["original"] != diff["replay"]


def test_failed_execution_cannot_reopen_inputs_or_replace_authorization(tmp_path: Path) -> None:
    inputs = freeze(tmp_path, validation_market.market("BTC", 4))
    folder = tmp_path / "official"
    binding = dict(
        run_id="lock",
        path_id="BTC-A",
        freeze_id="frozen",
        stage="final",
        scenario="original",
        window="H",
        registration="sealed",
    )
    approval = engine.proof(inputs, v2_template.DEFAULTS, "A", v2_runner.installed_versions(), binding, None)
    permit = tmp_path / "official.permit"
    permit.write_text(digest(approval | {"arm": "B"}))
    with pytest.raises(ValueError, match="授权"):
        validation.execute(str(tmp_path), inputs, str(folder), approval)
    assert not (tmp_path / "official.started").exists()
    permit.write_text(digest(approval))
    with pytest.raises((OSError, ValueError)):
        validation.execute(str(tmp_path / "interrupted"), inputs, str(folder), approval)
    assert (tmp_path / "official.started").read_text() == digest(approval)
    with pytest.raises(ValueError, match="重复"):
        validation.execute(str(tmp_path), inputs, str(folder), approval)
    assert not folder.exists()


def test_fee_and_impact_stress_change_the_next_margin_decision(tmp_path: Path) -> None:
    inputs = freeze(tmp_path, validation_market.market("BTC", 1))
    # 282.60 initial margin, 77.394 first loss. Even 1 bp of extra fees
    # lowers the free balance below the next 3030 / (15 * 0.985) budget.
    variants = engine.scenarios(dict(v2_template.DEFAULTS, capital="1413"), CRITERIA)
    for name, buy, trigger, first_fee, closing in (
        ("original", "101", "98.5", "0.4848", "1258.212"),
        ("fees", "101", "98.5", "0.606", "1335.0075"),
        ("slippage", "101.1", "98.6", "0.48528", "1332.6048"),
        ("combined", "101.1", "98.6", "0.6066", "1332.006"),
    ):
        path = replay(tmp_path / name, inputs, "B", params=variants[name], scenario=name)
        fills = [e for e in path["events"] if e["kind"] == "fill"]
        assert len(fills) == (6 if name == "original" else 3)
        assert fills[0]["price"] == buy and fills[0]["fee"] == first_fee
        assert next(e["stop"] for e in path["events"] if e["kind"] == "protect") == trigger
        assert fills[2]["price"] == "98.5" and fills[2]["after"] == "0"
        skipped = [e["reason"] for e in path["events"] if e["kind"] == "skip"]
        assert skipped == ([] if name == "original" else ["insufficient_margin"])
        assert path["closing"]["wealth"] == closing


def test_unseen_book_and_changed_future_cannot_alter_the_confirmed_signal(tmp_path: Path) -> None:
    paths = []
    cutoff = validation_market.start(1) + 300 * 60000
    for name, bid in [("first", "100"), ("changed", "98")]:
        directory = tmp_path / name
        directory.mkdir()
        market = validation_market.market("BTC", 1)
        book = next(rows for key, _, rows in market[1] if key == "book")
        assert book[0]["available_at"] == cutoff + 500
        book[0].update(bid=bid, ask=str(int(bid) + 1))
        path = replay(directory / "A", freeze(directory, market), "A", cutoff=cutoff)
        assert path["prefix"] is None
        paths.append(path)
    before = [[e for e in path["events"] if e["time"] <= cutoff] for path in paths]
    assert before[0] == before[1] and before[0][-1]["kind"] == "signal"
    assert paths[0]["minutes"][:300] == paths[1]["minutes"][:300]
    assert paths[0]["closing"] != paths[1]["closing"]


def test_position_and_funding_are_retained_when_the_window_ends_open(tmp_path: Path) -> None:
    market = experiment_market.market("BTC")
    path = replay(tmp_path / "A", freeze(tmp_path, market), "A", cutoff=experiment_market.BEGIN + 480 * 60000)
    assert path["prefix"] is None
    assert path["closing"]["position"] == "16"
    assert path["closing"]["wealth"] == "50005.61684"
    funding = [(e["time"], e["amount"]) for e in path["events"] if e["kind"] == "funding"]
    assert funding == [
        (path["start"] + hour * 3600000, amount) for hour, amount in ((8, "-0.16"), (16, "0"), (24, "0"))
    ]
    assert all(e["time"] > path["start"] for e in path["events"])
    assert path["minutes"][-1]["time"] == path["end"]


def test_warmup_pulse_is_cleared_and_funding_waits_for_publication(tmp_path: Path) -> None:
    market = experiment_market.market("BTC")
    rows = {name: records for name, _, records in market[1]}
    # A qualifying pulse followed by two confirming hours straddles the start.
    # There is no book for this warmup event. Only the later pulse may trade.
    rows["warmup"][-1].update(open="85", high="95", low="84", close="95", raw_volume="100000")
    trade = rows["trade"]
    for i in reversed(range(180, len(trade))):
        trade[i].update({k: trade[i - 180][k] for k in ("open", "high", "low", "close", "raw_volume")})
    for i in range(120):
        trade[i].update(open="94", high="96", low="93", close="94" if i < 60 else "95")
    at = experiment_market.BEGIN + 8 * 3600000
    rows["book"][0].update(time=at, available_at=at + 500)
    rows["funding"][1].update(rate="0.001", available_at=at + 1)
    path = replay(tmp_path / "B", freeze(tmp_path, market), "B", cutoff=at)
    assert path["prefix"] is None
    (signal,) = [e for e in path["events"] if e["kind"] == "signal"]
    assert signal["time"] == at and signal["filter_rate"] == "0"
    assert signal["filter_visible_at"] == experiment_market.BEGIN + 1
    assert next(e["time"] for e in path["events"] if e["kind"] == "fill") == at + 120000


def test_high_neighbor_can_have_no_samples_and_does_not_replace_the_original(tmp_path: Path) -> None:
    inputs = freeze(tmp_path, validation_market.market("BTC", 1))
    variants = engine.scenarios(v2_template.DEFAULTS, dict(CRITERIA, high="1000"))
    variant = replay(tmp_path / "high", inputs, "A", scenario="volume_high", params=variants["volume_high"])
    assert not any(e["kind"] in ("signal", "submit", "fill") for e in variant["events"])
    assert variant["closing"]["wealth"] == "50000"
    original = replay(tmp_path / "unchanged", inputs, "A", params=variants["original"])
    assert len([e for e in original["events"] if e["kind"] == "signal"]) == 2
