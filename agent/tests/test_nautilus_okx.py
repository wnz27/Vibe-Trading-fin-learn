"""Offline tests for the public OKX input boundary."""

import pytest

from src.nautilus_daily import okx


def bar(at):
    return [str(at), "101", "102", "99", "100", "5", "0.05", "5", "1"]


def test_paged_candles_exclude_earlier_rows_and_use_base_volume(monkeypatch):
    pages = {180000: [bar(120000), bar(60000)], 60000: [bar(0), bar(-60000)]}
    monkeypatch.setattr(okx, "fetch", lambda _, **args: pages[args["after"]])
    assert okx.candles(0, 180000, "1m") == [[at, "101", "102", "99", "100", "0.05"] for at in (60000, 120000, 180000)]


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [bar(60000)],
        [bar(0), bar(0)],
        [bar(0)[:-1] + ["0"]],
        [bar(0)[:2] + ["100"] + bar(0)[3:]],
        [bar(0)[:6] + ["NaN", "5", "1"]],
    ],
)
def test_missing_or_unconfirmed_candle_fails(monkeypatch, tmp_path, rows):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path / ".vibe-trading"))
    monkeypatch.setattr(okx, "fetch", lambda *a, **kw: rows)
    with pytest.raises(ValueError):
        okx.candles(0, 60000, "1m")


def test_hour_and_mark_have_different_shapes(monkeypatch):
    monkeypatch.setattr(okx, "fetch", lambda *a, **kw: [bar(0)])
    assert okx.candles(0, 3600000, "1H")[0][0] == 3600000
    monkeypatch.setattr(okx, "fetch", lambda *a, **kw: [bar(0)[:5] + ["1"]])
    assert okx.candles(0, 60000, "1m", mark=True) == [[60000, "101", "102", "99", "100", "0"]]


def test_settlements_include_open_and_close_use_realized_rate(monkeypatch):
    rows = [
        dict(instId="BTC-USDT-SWAP", fundingTime=str(i * 28800000), fundingRate="0.4", realizedRate="-0.001")
        for i in reversed(range(4))
    ]
    monkeypatch.setattr(okx, "fetch", lambda *a, **kw: rows)
    assert okx.settlements(0) == [[i * 28800000, "-0.001"] for i in range(4)]
    rows[-1]["instId"] = "ETH-USDT-SWAP"
    with pytest.raises(ValueError):
        okx.settlements(0)
    rows.pop()
    with pytest.raises(ValueError):
        okx.settlements(0)


def test_book_needs_real_post_decision_timestamp_and_uncrossed_market(monkeypatch):
    book = dict(ts="3600001", bids=[["99", "10"]], asks=[["100", "20"]])
    monkeypatch.setattr(okx, "fetch", lambda *a, **kw: [book])
    assert okx.quote(3600000) == [3600001, "99", "100", "OKX"]
    book["bids"][0][0] = "0.1"
    assert okx.quote(3600000)[1] == "0.1"
    for stamp, bid in [("3600000", "99"), ("3660000", "99"), ("3600001", "100"), ("3600001", "0")]:
        book.update(ts=stamp, bids=[[bid, "10"]])
        with pytest.raises(ValueError):
            okx.quote(3600000)


def test_market_rejects_contract_unit_change_and_invalid_tick(monkeypatch):
    from datetime import date

    monkeypatch.setattr(okx, "fetch", lambda *a, **kw: [dict(okx.FILTERS, ctVal="1")])
    with pytest.raises(ValueError, match="合约"):
        okx.snapshot(date.today(), date.today())
    for index, value in [(5, "11"), (1, "101.01")]:
        row = bar(0)
        row[index] = value
        monkeypatch.setattr(okx, "fetch", lambda *a, **kw: [row])
        with pytest.raises(ValueError):
            okx.candles(0, 60000, "1m")


def test_capture_keeps_first_post_hour_book(tmp_path, monkeypatch):
    from datetime import UTC, datetime
    from src.nautilus_daily.okx_daily import capture

    moment = datetime(2026, 1, 1, 1, 0, 3, tzinfo=UTC)
    calls = []

    def book(hour):
        calls.append(hour)
        return [hour + 1, "1", "2", "OKX"]

    monkeypatch.setattr(okx, "quote", book)
    capture(tmp_path, moment.replace(minute=5))
    assert not calls
    capture(tmp_path, moment)
    capture(tmp_path, moment)
    assert calls == [1767229200000]


def test_public_fetch_checks_exchange_result(monkeypatch):
    import io

    def respond(request, timeout):
        assert request.full_url == "https://www.okx.com/api/v5/market/books?instId=BTC-USDT-SWAP&sz=1"
        return io.BytesIO(body)

    monkeypatch.setattr(okx, "urlopen", respond)
    body = b'{"code":"0","data":[42]}'
    assert okx.fetch("market/books", sz=1) == [42]
    body = b'{"code":"1","data":[]}'
    with pytest.raises(ValueError):
        okx.fetch("market/books", sz=1)


def test_waking_on_utc_boundary_captures_book_before_starting_closed_days(tmp_path, monkeypatch):
    import sys
    from datetime import UTC, date, datetime
    from src.nautilus_daily import okx_daily

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return datetime(2026, 1, 4, 0, minute, 2, tzinfo=UTC)

    days = []
    monkeypatch.setattr(okx_daily, "datetime", Clock)
    monkeypatch.setattr(okx_daily, "process", lambda *args: days.append(args[-1]))
    monkeypatch.setattr(okx, "quote", lambda hour: [hour + 2, "10", "11", "OKX"])
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "okx_daily",
            "--root",
            str(tmp_path / "pub"),
            "--registry",
            str(tmp_path / "reg"),
            "--series",
            "btc",
            "--first",
            "2026-01-02",
            "--validation",
            str(tmp_path / "proof"),
        ],
    )
    minute = 0
    okx_daily.main()
    assert len(list((tmp_path / "reg/.btc-okx/quotes").glob("*.json"))) == 1
    assert days == []
    minute = 5
    okx_daily.main()
    assert days == [date(2026, 1, 2), date(2026, 1, 3)]


def test_okx_private_state_cannot_double_as_publication(tmp_path, monkeypatch):
    import sys
    from datetime import UTC, datetime
    from src.nautilus_daily import okx_daily

    root = tmp_path / ".btc-okx"
    now = datetime(2026, 1, 4, tzinfo=UTC)
    monkeypatch.setattr(okx_daily, "datetime", type("Clock", (datetime,), {"now": staticmethod(lambda tz: now)}))
    monkeypatch.setattr(okx, "quote", lambda hour: [hour + 2, "10", "11", "OKX"])
    monkeypatch.setattr(sys, "argv", [
        "okx_daily", "--root", str(root), "--registry", str(tmp_path),
        "--series", "btc", "--first", "2026-01-02", "--validation", str(tmp_path / "proof"),
    ])
    with pytest.raises(ValueError, match="发布区"):
        okx_daily.main()
    assert not root.exists()


def test_manual_run_stops_at_selected_close_and_never_captures_a_late_book(tmp_path, monkeypatch):
    import sys
    from datetime import UTC, date, datetime
    from src.nautilus_daily import exporter, okx_daily
    from src.nautilus_daily.contract import Invalid

    calls = []
    now = datetime(2026, 1, 4, tzinfo=UTC)
    monkeypatch.setattr(okx_daily, "datetime", type("Clock", (datetime,), {"now": staticmethod(lambda tz: now)}))
    monkeypatch.setattr(okx_daily, "capture", lambda *args: pytest.fail("no live quote"))
    monkeypatch.setattr(okx_daily, "process", lambda *args: calls.append(("simulate", args[-1])))
    monkeypatch.setattr(exporter, "publish", lambda root, series, day, **kw: calls.append(("publish", day)) or True)
    monkeypatch.setattr(sys, "argv", [
        "okx_daily", "--root", str(tmp_path / "pub"), "--registry", str(tmp_path / "reg"),
        "--series", "btc", "--first", "2026-01-02", "--validation", str(tmp_path / "proof"),
        "--through", "2026-01-03",
    ])
    okx_daily.main()
    assert calls == [
        ("simulate", date(2026, 1, 2)), ("publish", date(2026, 1, 2)),
        ("simulate", date(2026, 1, 3)), ("publish", date(2026, 1, 3)),
    ]
    calls.clear()
    sys.argv[-1] = "2026-01-02"
    okx_daily.main()
    assert calls == [("simulate", date(2026, 1, 2)), ("publish", date(2026, 1, 2))]
    sys.argv[-1] = "2026-01-04"
    with pytest.raises(Invalid, match="已结束区间"):
        okx_daily.main()
