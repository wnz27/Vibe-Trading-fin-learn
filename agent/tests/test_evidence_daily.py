"""Offline public OKX acquisition and immutable series identity."""

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch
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
        dict(
            time=0,
            open="101",
            high="102",
            low="99.05",
            close="100",
            raw_volume="5",
            volume="1.25",
            confirmed=True,
            available_at=60000,
        )
    ]
    raw[6] = "0.05"
    with pytest.raises(ValueError, match="单位"):
        okx.market_rows(instrument, 0, 60000)


def test_late_confirmation_survives_process_exit_and_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.evidence import catalog

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path / ".vibe-trading"))
    close = 1767398400000
    begin = close - 120000
    rows = [[str(t), "101", "102", "99", "100", "5", "0.05", "5", "0"] for t in [begin + 60000, begin]]
    # Both closed minutes on the rejected page must survive a new collector process.
    child = f"""
from unittest.mock import patch
from src.nautilus_daily import okx
with patch.object(okx, 'fetch', return_value={rows!r}), patch('time.time_ns', return_value={close * 1000000}):
    try:
        okx.market_rows(okx.DEFAULT, {begin}, {close})
    except ValueError as exc:
        assert '未确认' in str(exc)
    else:
        raise AssertionError('accepted an unconfirmed candle')
"""
    subprocess.run([sys.executable, "-c", child], check=True)
    for row in rows:
        row[-1] = "1"
    rows[0][4] = "100.1"
    rows.append([str(begin - 60000), *rows[1][1:]])
    start = begin - 60000
    monkeypatch.setattr(okx, "fetch", lambda *a, **kw: rows)
    with patch("time.time_ns", return_value=close * 1000000):
        assert okx.market_rows(okx.DEFAULT, start, close)[-1]["available_at"] is None
    with patch("time.time_ns", return_value=(close + 500) * 1000000):
        retry = okx.market_rows(okx.DEFAULT, start, close)
    assert okx.market_rows(okx.DEFAULT, start, close) == retry
    # Only the Vibe host launches the separate v2 process through the Catalog bridge.
    if os.getenv("VIBE_EVIDENCE_V2_PYTHON") not in (None, "", sys.executable):
        series = dict(start=start, end=close, interval="1m", price_type="trade", adjustment="na", source="OKX")
        meta = catalog.publish(tmp_path, okx.DEFAULT, series, retry)
        before = catalog.read(tmp_path, okx.DEFAULT, series, meta, start, close, close)
        assert [r["time"] for r in before["engine"]] == [start]
        assert before["gaps"] == [dict(start=begin, end=close, reason="unavailable_at_close")]
        after = catalog.read(tmp_path, okx.DEFAULT, series, meta, start, close, close + 500)
        assert after["bars"][-1]["close"] == "100.1" and after["engine"] == before["engine"]
    assert [row["available_at"] for row in retry] == [begin, close + 500, close + 500]
    rows[0][4] = "100.2"
    with patch("time.time_ns", return_value=(close + 800) * 1000000):
        corrected = okx.market_rows(okx.DEFAULT, start, close)
    assert [row["available_at"] for row in corrected] == [begin, close + 500, close + 800]


def test_daily_handoff_retains_the_frozen_confirmation_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.evidence.daily import market_streams
    from tests import evidence_daily_sample as sample

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path / ".vibe-trading"))
    monkeypatch.setattr(okx, "fetch", sample._feed)
    data = okx.snapshot(sample.FIRST, sample.FIRST, okx.definition(sample.FILTERS))
    for purpose, _, rows in market_streams([data]):
        close = sample.BEGIN if purpose == "warmup" else sample.BEGIN + okx.DAY
        assert rows[-1]["available_at"] == close
    data["available_at"]["trades"][-1] += 500
    assert next(market_streams([data]))[2][-1]["available_at"] == sample.BEGIN + okx.DAY + 500
    del data["available_at"]
    assert next(market_streams([data]))[2][-1]["available_at"] is None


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
