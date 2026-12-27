"""Run with the local Nautilus v2 interpreter and --noconftest. No network."""

import json
from datetime import date, timedelta

import pytest

from src.nautilus_daily import okx
from src.nautilus_daily.contract import read_binding, read_day, start
from src.nautilus_daily.exporter import publish

pytest.importorskip("nautilus_trader")


@pytest.fixture
def closed_days(tmp_path, monkeypatch):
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

    return root, registry, series, proof, first


def test_continuous_v2_daily_publication(closed_days):
    from src.nautilus_daily.exporter import attempt_path
    from src.nautilus_daily.okx_daily import process

    root, registry, series, proof, first = closed_days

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
    monkeypatch.setattr(okx, "snapshot", lambda *args, **kw: dict(warmup=warmup, trades=bars, funding=rates))
    monkeypatch.setattr(okx_books, "history", lambda d, **kw: {str(begin): [begin + 1, "99", "100", "OKX"]})
    with pytest.raises(Invalid, match=str(end)):
        okx_daily._prepare(tmp_path, day, day)
    assert not (tmp_path / "market" / f"{day}.json").exists()
    rates[2][1] = "0.0003"
    okx_daily._prepare(tmp_path, day, day)
    assert (tmp_path / "market" / f"{day}.json").is_file()


def test_manual_late_books_revise_continuous_days_and_resume_after_interrupt(closed_days, monkeypatch):
    import sys

    from src.nautilus_daily import exporter, okx_books, okx_daily

    root, registry, series, proof, first = closed_days
    second = first + timedelta(days=1)
    binding = read_binding(root, series)
    originals = {p: p.read_bytes() for p in root.rglob("*.json")}
    state = registry / ".test-okx-okx"
    markets = {p: p.read_bytes() for p in (state / "market").glob("*.json")}
    monkeypatch.setattr(sys, "argv", [
        "okx_daily", "--root", str(root), "--registry", str(registry), "--validation", str(proof),
        "--series", series, "--first", str(first), "--through", str(second),
    ])
    okx_daily.main()
    assert len(list(registry.rglob("run.json"))) == 2

    hour = int(start(first).timestamp() * 1000) + okx.HOUR
    midnight = int(start(second).timestamp() * 1000)
    late = {str(hour): [hour + 9, "49999", "50000", "OKX"]}
    existing = {str(midnight): [midnight + 9, "49000", "49001", "OKX"]}

    def history(day, **kwargs):
        return late if day == first else existing

    monkeypatch.setattr(okx_books, "history", history)
    publish = exporter.publish

    def interrupt(*args, **kwargs):
        if args[2] == second and read_day(root, binding, first)["revision"] == 2:
            raise OSError("lost publication")
        return publish(*args, **kwargs)

    with monkeypatch.context() as interrupted:
        interrupted.setattr(exporter, "publish", interrupt)
        with pytest.raises(OSError, match="lost publication"):
            okx_daily.main()
    okx_daily.main()
    for day in (first, second):
        summary = read_day(root, binding, day)
        assert summary["status"] == "complete" and summary["revision"] == 2 and summary["supersedes"] == 1
        assert "盘口" in summary["reason"]
        assert summary["run_id"] != json.loads(originals[root / series / str(day) / "1.json"])["run_id"]
        assert publish(root, series, day, registry=registry).name == "2.json"
    assert all(p.read_bytes() == raw for p, raw in (originals | markets).items())
    okx_daily.main()
    assert len(list(registry.rglob("run.json"))) == 4
    third = second + timedelta(days=1)
    sys.argv[-1] = str(third)
    okx_daily.main()
    assert read_day(root, binding, third)["status"] == "complete"
    assert read_day(root, binding, second)["revision"] == 2
    assert len(list(registry.rglob("run.json"))) == 5


def test_late_book_repairs_prior_day_even_when_latest_cannot_close(closed_days, monkeypatch):
    import sys

    from src.nautilus_daily import exporter, okx_books, okx_daily

    root, registry, series, proof, first = closed_days
    second, third = first + timedelta(days=1), first + timedelta(days=2)
    binding = read_binding(root, series)
    untouched = read_day(root, binding, first)
    hour = int(start(second).timestamp() * 1000) + okx.HOUR
    quote = {str(hour): [hour + 9, "49999", "50000", "OKX"]}
    monkeypatch.setattr(okx_books, "history", lambda day, **kw: quote.copy())
    monkeypatch.setattr(sys, "argv", [
        "okx_daily", "--root", str(root), "--registry", str(registry), "--validation", str(proof),
        "--series", series, "--first", str(first), "--through", str(third),
    ])
    with monkeypatch.context() as blocked:
        blocked.setattr(okx_daily, "_decisions", lambda *args: [int(start(third).timestamp() * 1000) + okx.HOUR])
        with pytest.raises(ValueError, match="入场盘口尚未发布"):
            okx_daily.main()
    assert read_day(root, binding, second)["revision"] == 2
    assert read_day(root, binding, first) == untouched
    assert exporter.publish(root, series, first, registry=registry).name == "1.json"
    assert len(list(registry.rglob("run.json"))) == 3
    fourth = third + timedelta(days=1)
    sys.argv[-1] = str(fourth)
    exporter.publish(root, series, fourth, registry=registry)
    assert read_day(root, binding, fourth)["status"] == "gap"
    okx_daily.main()
    recovered = read_day(root, binding, fourth)
    assert recovered["status"] == "complete" and recovered["revision"] == 2
    assert read_day(root, binding, third)["revision"] == 1
    assert len(list(registry.rglob("run.json"))) == 5
