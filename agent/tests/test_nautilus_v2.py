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
    from src.nautilus_daily import upstream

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
