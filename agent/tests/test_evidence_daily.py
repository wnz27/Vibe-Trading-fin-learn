"""Offline public OKX acquisition and immutable series identity."""

from pathlib import Path
from uuid import uuid4

import pytest

from src.nautilus_daily import okx


def test_new_swap_requests_native_code_and_keeps_original_contract_count(monkeypatch: pytest.MonkeyPatch) -> None:
    symbol = uuid4().hex[:8].upper()
    filters = dict(okx.FILTERS, instId=f"{symbol}-USDT-SWAP", ctValCcy=symbol, ctVal="0.25", tickSz="0.05")
    instrument = okx.definition(filters)
    assert instrument["id"] == filters["instId"] + ".OKX"
    assert instrument["unit"] == symbol and instrument["size_step"] == "0.0025"
    raw = ["0", "101", "102", "99.05", "100", "5", "1.25", "125", "1"]

    def feed(endpoint, **params):
        assert endpoint == "market/history-candles"
        assert params["instId"] == filters["instId"]
        return [raw]

    monkeypatch.setattr(okx, "fetch", feed)
    assert okx.market_rows(instrument, 0, 60000) == [
        dict(time=0, open="101", high="102", low="99.05", close="100", raw_volume="5", volume="1.25", confirmed=True)
    ]
    raw[6] = "0.05"
    with pytest.raises(ValueError, match="单位"):
        okx.market_rows(instrument, 0, 60000)


def test_utc_book_capture_is_pinned_to_the_series_definition(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import UTC, datetime

    from src.nautilus_daily.okx_daily import capture, register_instrument

    spec = okx.definition(dict(okx.FILTERS, instId="ETH-USDT-SWAP", ctValCcy="ETH", tickSz="0.05"))
    now = datetime(2026, 1, 2, 1, 0, 1, tzinfo=UTC)

    def public_book(endpoint, **params):
        assert params == {"instId": "ETH-USDT-SWAP", "sz": 1}
        return [dict(ts=str(int(now.timestamp() * 1000)), bids=[["99.05"]], asks=[["100"]])]

    monkeypatch.setattr(okx, "fetch", public_book)
    register_instrument(tmp_path, spec)
    capture(tmp_path, now)
    register_instrument(tmp_path, spec)
    with pytest.raises(ValueError, match="另建序列"):
        register_instrument(tmp_path, okx.DEFAULT)


def test_new_swap_has_its_own_v2_day_and_rejects_mismatched_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json
    from datetime import date

    pytest.importorskip("examples.backtest.perp_tranche")
    from examples.backtest.perp_tranche.__main__ import version

    from src.evidence.daily import publish_run
    from src.nautilus_daily import okx_books, okx_daily
    from src.nautilus_daily.contract import read_binding, read_day, start
    from src.nautilus_daily.exporter import publish

    day = date(2026, 1, 2)
    begin = int(start(day).timestamp()) * 1000
    root, registry = tmp_path / "public", tmp_path / "registry"
    proof = tmp_path / "validation.json"
    proof.write_text(json.dumps(dict(version(), status="passed", cases=[{"passed": True}])))
    filters = dict(okx.FILTERS, instId="ETH-USDT-SWAP", ctValCcy="ETH", ctVal="0.1", tickSz="0.01")
    series = "offline-other"
    state = registry / f".{series}-okx"
    okx_daily.register_instrument(state, okx.definition(filters))

    def feed(endpoint, *, instId, **params):
        assert instId == filters["instId"]
        if endpoint == "public/instruments":
            return [filters]
        if endpoint == "public/funding-rate-history":
            return [
                dict(instId=instId, fundingTime=begin + i * 8 * okx.HOUR, realizedRate="0") for i in reversed(range(4))
            ]
        period = okx.HOUR if params["bar"] == "1H" else 60000
        volume = [] if "history-mark" in endpoint else ["5", "0.5", "100"]
        return [
            [str(params["after"] - i * period), "200", "201", "199", "200.01", *volume, "1"]
            for i in range(1, params["limit"] + 1)
        ]

    def books(day, *, instrument, opening):
        assert instrument["id"] == "ETH-USDT-SWAP.OKX"
        t = int(start(day).timestamp()) * 1000
        return {str(t): [t + 1, "200.01", "200.02", "OKX"]}

    monkeypatch.setattr(okx, "fetch", feed)
    monkeypatch.setattr(okx_books, "history", books)
    okx_daily.process(root, registry, series, proof, day, day)
    publish(root, series, day, registry=registry)
    summary = read_day(root, read_binding(root, series), day)
    assert summary["status"] == "complete"
    assert summary["symbol"] == "ETHUSDT" and summary["path_id"] == "ETHUSDT-50000-okx-default"
    # Corrupt only the private callback receipt. The existing P1 report remains valid.
    receipt = state / "runs" / summary["run_id"] / summary["path_id"] / "received.json"
    receipt.write_text('{"bars":[]}')
    with pytest.raises(ValueError, match="引擎读入凭据损坏"):
        publish_run(None, "prj_000000000001", root, registry, series, day)
    assert read_day(root, read_binding(root, series), day) == summary
