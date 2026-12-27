"""Run with the local Nautilus v2 interpreter and --noconftest. No network."""

import json
from datetime import date, timedelta

import pytest

from src.nautilus_daily import okx
from src.nautilus_daily.contract import read_binding, read_day, start
from src.nautilus_daily.exporter import publish

pytest.importorskip("nautilus_trader")


def test_continuous_v2_daily_publication(tmp_path, monkeypatch):
    from examples.backtest.perp_tranche.__main__ import version

    from src.nautilus_daily.okx_daily import capture, process

    first = date(2026, 1, 2)
    root, registry = tmp_path / "public", tmp_path / "private"
    proof = tmp_path / "validation.json"
    proof.write_text(json.dumps(dict(version(), status="passed", cases=[{"passed": True}])))

    def feed(endpoint, **params):
        if endpoint == "public/instruments":
            return [okx.FILTERS]
        after = params["after"]
        if endpoint == "public/funding-rate-history":
            return [
                dict(instId=okx.INSTRUMENT, fundingTime=str(after - 1 - i * 8 * okx.HOUR), realizedRate="0.00001")
                for i in range(4)
            ]
        period = okx.HOUR if params["bar"] == "1H" else 60000
        volume = [] if "history-mark" in endpoint else ["100", "1", "50000"]
        return [
            [str(after - period * i), "50000", "50002", "49999", "50001", *volume, "1"]
            for i in range(1, params["limit"] + 1)
        ]

    monkeypatch.setattr(okx, "fetch", feed)
    series = "test-okx"
    from src.nautilus_daily import okx_books, upstream

    def unpublished(day, **kw):
        from urllib.error import HTTPError

        raise HTTPError("archive", 404, "pending", {}, None)

    monkeypatch.setattr(okx_books, "history", unpublished)
    monkeypatch.setattr(okx, "quote", lambda hour: [hour + 2, "50000", "50001", "OKX"])
    capture(registry / ".test-okx-okx", start(first + timedelta(days=1)))
    with monkeypatch.context() as interrupted:
        interrupted.setattr(upstream, "main", lambda args: 1)
        with pytest.raises(ValueError, match="模拟失败"):
            process(root, registry, series, proof, first, first)
    for offset in range(2):
        day = first + timedelta(days=offset)
        process(root, registry, series, proof, first, day)
        process(root, registry, series, proof, first, day)
        assert len(list((registry / series / str(day)).glob("*.json"))) == 1
        publish(root, series, day, registry=registry)
        summary = read_day(root, read_binding(root, series), day)
        assert summary["status"] == "complete"
        assert summary["minute_count"] == 1440 and summary["fills"] == 0
        assert summary["closing"]["wealth"] == "50000"
        assert summary["data_as_of"] == start(day + timedelta(days=1)).isoformat()

    from src.nautilus_daily.exporter import attempt_path

    third = first + timedelta(days=2)
    snapshot = registry / ".test-okx-okx" / "market" / f"{first}.json"
    snapshot.write_bytes(snapshot.read_bytes() + b" ")
    with pytest.raises(ValueError, match="历史行情"):
        process(root, registry, series, proof, first, third)
    assert not attempt_path(registry, series, third).exists()


def test_missing_midnight_quote_waits_only_for_unfiltered_signal(tmp_path, monkeypatch):
    from src.nautilus_daily import okx_books, okx_daily
    from src.nautilus_daily.contract import Invalid

    day = date(2026, 1, 1)
    begin = int(start(day).timestamp() * 1000)
    end = begin + okx.DAY
    warmup = [
        [begin - i * okx.HOUR, "100", "101", "99", "100", "60"]
        for i in reversed(range(24 * 21))
    ]
    bars = [[begin + (i + 1) * 60000, "100", "101", "99", "100", "1"] for i in range(1440)]
    for i, prices in enumerate([
        ["100", "111", "99", "110", "20"], ["110", "111", "109", "110", "1"],
        ["110", "113", "110", "112", "1"],
    ]):
        for bar in bars[1260 + 60 * i:1320 + 60 * i]:
            bar[1:] = prices
    rates = [[begin + i * 8 * okx.HOUR, "0"] for i in range(4)]
    monkeypatch.setattr(okx, "snapshot", lambda *args: dict(warmup=warmup, trades=bars, funding=rates))
    monkeypatch.setattr(okx_books, "history", lambda d, **kw: {str(begin): [begin + 1, "99", "100", "OKX"]})
    with pytest.raises(Invalid, match=str(end)):
        okx_daily._prepare(tmp_path, day, day)
    assert not (tmp_path / "market" / f"{day}.json").exists()
    rates[2][1] = "0.0003"
    okx_daily._prepare(tmp_path, day, day)
    assert (tmp_path / "market" / f"{day}.json").is_file()
