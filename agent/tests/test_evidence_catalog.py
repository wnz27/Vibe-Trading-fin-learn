"""Round trips through independent Nautilus v2, including the actual on_bar callback."""

from pathlib import Path
import os

import pytest

from src.evidence import catalog

V2 = pytest.mark.skipif(not os.getenv("VIBE_EVIDENCE_V2_PYTHON"), reason="requires independent Nautilus v2")
MIDNIGHT = 1735776000000  # 2025-01-02 UTC
MINUTE = 60_000
BTC = dict(
    id="BTC-USDT-SWAP.OKX",
    name="BTC",
    symbol="BTC-USDT-SWAP",
    venue="OKX",
    product="perpetual",
    base="BTC",
    quote="USDT",
    unit="BTC",
    raw_unit="contracts",
    multiplier="0.01",
    price_step="0.1",
    size_step="0.0001",
    timezone="UTC",
    calendar="UTC-24x7",
    version="1",
)
TRADE: dict = dict(
    start=MIDNIGHT - MINUTE, end=MIDNIGHT, interval="1m", price_type="trade", adjustment="na", source="OKX"
)
LAST = dict(time=MIDNIGHT - MINUTE, open="101", high="102", low="99", close="100", raw_volume="5", confirmed=True)


@V2
def test_exchange_day_uses_open_time_and_only_delivers_on_close(tmp_path: Path) -> None:
    series: dict = dict(TRADE, start=MIDNIGHT - 2 * MINUTE, end=MIDNIGHT + MINUTE)
    rows = [
        dict(LAST, time=series["start"], open="100", high="103", low="98", close="101", raw_volume="12"),
        LAST,
        dict(LAST, time=MIDNIGHT, open="100", high="104", low="100", close="103", raw_volume="7"),
    ]
    meta = catalog.publish(tmp_path, BTC, series, rows)
    assert meta["gaps"] == [] and meta["actual"] == meta["expected"] == 3
    expected = [
        ("2025-01-01", MIDNIGHT - 120000, MIDNIGHT - 60000, "100.0", "103.0", "98.0", "101.0", "0.1200"),
        ("2025-01-01", MIDNIGHT - 60000, MIDNIGHT, "101.0", "102.0", "99.0", "100.0", "0.0500"),
        ("2025-01-02", MIDNIGHT, MIDNIGHT + 60000, "100.0", "104.0", "100.0", "103.0", "0.0700"),
    ]
    for count, cutoff in enumerate((MIDNIGHT - 1000, MIDNIGHT, MIDNIGHT + MINUTE), 1):
        view = catalog.read(tmp_path, BTC, series, meta, series["start"], series["end"], cutoff)
        assert not view.get("engine_error")
        for endpoint in ("bars", "engine"):
            keys = "trade_date time close_time open high low close volume".split()
            assert [tuple(row[key] for key in keys) for row in view[endpoint]] == expected[:count]
    before = catalog.read(tmp_path, BTC, series, meta, series["start"], MIDNIGHT, series["end"])
    after = catalog.read(tmp_path, BTC, series, meta, MIDNIGHT, series["end"], series["end"])
    for endpoint in ("bars", "engine"):
        assert before[endpoint] + after[endpoint] == view[endpoint]


@V2
def test_mark_price_has_no_trade_volume_and_uses_its_own_precision(tmp_path: Path) -> None:
    series: dict = dict(TRADE, price_type="mark")
    row = dict(LAST, raw_volume=None, close="100.00000001")
    meta = catalog.publish(tmp_path, BTC, series, [row])
    view = catalog.read(tmp_path, BTC, series, meta, series["start"], series["end"], MIDNIGHT)
    for endpoint in ("bars", "engine"):
        (bar,) = view[endpoint]
        assert bar["volume"] is bar["raw_volume"] is None and bar["close"] == "100.00000001"


@pytest.mark.parametrize(
    "changed",
    [
        {"volume": "5"},
        {"volume": "0.051"},
        {"raw_volume": "0.001"},
        {"raw_volume": "4.9999999999999999999999999999999"},
        {"close": "100.01"},
        {"high": "100"},
        {"low": "NaN"},
        {"instrument_id": "BTC-USDT-SWAP.OTHER"},
        {"instrument_id": "BTC-USDT.OKX"},
        {"price_type": "mark"},
        {"close_time": MIDNIGHT + 1},
    ],
)
def test_conflicting_identity_or_lossy_candle_rejected(tmp_path: Path, changed: dict) -> None:
    with pytest.raises(ValueError):
        catalog.publish(tmp_path, BTC, TRADE, [dict(LAST, **changed)])


def test_two_different_closes_for_same_open_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="conflict"):
        catalog.publish(tmp_path, BTC, TRADE, [LAST, dict(LAST, close="100.1")])


@V2
def test_valid_minutes_survive_gaps_without_filling_or_crossing_query_bounds(tmp_path: Path) -> None:
    series: dict = dict(TRADE, end=MIDNIGHT + 3 * MINUTE)
    rows = [
        LAST,
        LAST,
        dict(LAST, time=MIDNIGHT + MINUTE, confirmed=False),
        dict(LAST, time=MIDNIGHT + 2 * MINUTE, raw_volume=None),
    ]
    meta = catalog.publish(tmp_path, BTC, series, rows)
    assert (meta["expected"], meta["actual"], meta["duplicates"]) == (4, 1, 1)
    assert [g["reason"] for g in meta["gaps"]] == ["missing", "unconfirmed", "missing_volume"]
    view = catalog.read(tmp_path, BTC, series, meta, TRADE["start"], MIDNIGHT + MINUTE, series["end"])
    assert view["gaps"] == [dict(start=MIDNIGHT, end=MIDNIGHT + MINUTE, reason="missing")]
    assert [b["time"] for b in view["engine"]] == [MIDNIGHT - MINUTE]


@V2
def test_empty_catalog_can_explain_an_outage(tmp_path: Path) -> None:
    meta = catalog.publish(tmp_path, BTC, TRADE, [])
    view = catalog.read(tmp_path, BTC, TRADE, meta, TRADE["start"], MIDNIGHT, MIDNIGHT)
    assert not view["bars"] and not view["engine"]
    assert view["gaps"] == [dict(start=TRADE["start"], end=MIDNIGHT, reason="missing")]


@V2
def test_only_retrospective_read_sees_late_correction(tmp_path: Path) -> None:
    correction = dict(LAST, close="100.1", published_at=MIDNIGHT + 20, available_at=MIDNIGHT + 40)
    meta = catalog.publish(tmp_path, BTC, TRADE, [correction])
    for delay in (0, 20, 40):
        view = catalog.read(tmp_path, BTC, TRADE, meta, TRADE["start"], MIDNIGHT, MIDNIGHT + delay)
        assert [b["close"] for b in view["bars"]] == (["100.1"] if delay == 40 else [])
        assert not view["engine"] and view["gaps"][0]["reason"] == "unavailable_at_close"


STOCK = dict(
    id="XYZ.XNYS",
    name="XYZ",
    venue="XNYS",
    symbol="XYZ",
    product="equity",
    base="XYZ",
    quote="USD",
    unit="shares",
    raw_unit="shares",
    multiplier="1",
    price_step="0.01",
    size_step="1",
    timezone="America/New_York",
    calendar="XNYS-2025",
    version="1",
)
DAY = 86_400_000
OPEN = MIDNIGHT + 870 * MINUTE  # 09:30 New York
CLOSE = OPEN + 390 * MINUTE


@V2
def test_stock_sessions_distinguish_zero_halts_closures_and_missing_minutes(tmp_path: Path) -> None:
    sessions = [
        dict(start=OPEN - DAY, end=CLOSE - DAY, status="closed", trade_date="2025-01-01"),
        dict(start=OPEN, end=OPEN + MINUTE, status="open", trade_date="2025-01-02"),
        dict(start=OPEN + MINUTE, end=OPEN + 2 * MINUTE, status="halt", trade_date="2025-01-02"),
        dict(start=OPEN + 2 * MINUTE, end=OPEN + 3 * MINUTE, status="open", trade_date="2025-01-02"),
        dict(start=OPEN + DAY, end=OPEN + DAY + MINUTE, status="open", trade_date="2025-01-03"),
    ]
    series: dict = dict(
        TRADE, source="exchange", start=OPEN - DAY, end=OPEN + DAY + MINUTE, sessions=sessions, adjustment="none"
    )
    rows = [dict(LAST, time=OPEN, raw_volume="0"), dict(LAST, time=OPEN + DAY)]
    meta = catalog.publish(tmp_path, STOCK, series, rows)
    assert meta["expected"] == 3 and meta["actual"] == 2
    assert [s["status"] for s in meta["closures"]] == ["closed", "halt"]
    view = catalog.read(tmp_path, STOCK, series, meta, series["start"], series["end"], series["end"])
    assert view["gaps"] == [dict(start=OPEN + 2 * MINUTE, end=OPEN + 3 * MINUTE, reason="missing")]
    for endpoint in ("bars", "engine"):
        assert [(r["trade_date"], r["volume"]) for r in view[endpoint]] == [("2025-01-02", "0"), ("2025-01-03", "5")]


@V2
def test_adjusted_daily_bars_follow_session_close_and_factor_publication(tmp_path: Path) -> None:
    sessions = [dict(start=OPEN, end=CLOSE, status="open", trade_date="2025-01-02")]
    factor = dict(base_date="2025-01-02", version="2", published_at=CLOSE + 1, effective_at=CLOSE + 10)
    series: dict = dict(
        TRADE,
        source="exchange",
        interval="1d",
        start=OPEN,
        end=CLOSE,
        sessions=sessions,
        adjustment="forward",
        factor=factor,
    )
    rows = [dict(LAST, time=OPEN)]
    meta = catalog.publish(tmp_path, STOCK, series, rows)
    assert not catalog.read(tmp_path, STOCK, series, meta, OPEN, CLOSE, CLOSE + 1)["bars"]
    result = catalog.read(tmp_path, STOCK, series, meta, OPEN, CLOSE, CLOSE + 10)
    assert result["bars"][0]["close_time"] == CLOSE and not result["engine"]
    with pytest.raises(ValueError, match="identity"):
        catalog.read(tmp_path, STOCK, dict(series, adjustment="none"), meta, OPEN, CLOSE, CLOSE + 10)


@V2
def test_dynamic_swap_switch_preserves_tick_size_and_units(tmp_path: Path) -> None:
    from uuid import uuid4

    symbol = uuid4().hex[:8].upper()
    swap = dict(
        BTC,
        id=symbol + "-USDT-SWAP.OKX",
        symbol=symbol + "-USDT-SWAP",
        base=symbol,
        unit=symbol,
        price_step="0.05",
        size_step="0.0025",
        multiplier="0.25",
    )
    meta = catalog.publish(tmp_path, swap, TRADE, [dict(LAST, close="100.05")])
    view = catalog.read(tmp_path, swap, TRADE, meta, TRADE["start"], MIDNIGHT, MIDNIGHT)
    assert view["coverage"] == dict(expected=1, actual=1, duplicates=0, closures=[])
    assert view["engine"][0]["volume"] == "1.2500" and view["engine"][0]["close"] == "100.05"
    assert view["bars"] == view["engine"]


@V2
def test_damaged_catalog_refuses_read_and_never_replaces_original(tmp_path: Path) -> None:
    meta = catalog.publish(tmp_path, BTC, TRADE, [LAST])
    next(tmp_path.rglob("*.parquet")).write_bytes(b"truncated")
    with pytest.raises(ValueError, match="checksum"):
        catalog.read(tmp_path, BTC, TRADE, meta, TRADE["start"], MIDNIGHT, MIDNIGHT)


@pytest.mark.parametrize(
    "instrument, series",
    [
        (dict(BTC, account_id="owner"), TRADE),
        (dict(BTC, name="/private/ledger"), TRADE),
        (dict(BTC, name="sk-" + "X" * 48), TRADE),
        (
            STOCK,
            dict(
                TRADE,
                adjustment="none",
                sessions=[
                    dict(start=MIDNIGHT - MINUTE, end=MIDNIGHT, status="closed", trade_date={"account": "owner"})
                ],
            ),
        ),
        (BTC, dict(TRADE, source="/tmp/private-feed")),
        (BTC, dict(TRADE, orders=[{"user": "owner"}])),
        (
            STOCK,
            dict(
                TRADE,
                adjustment="forward",
                sessions=[dict(start=MIDNIGHT - MINUTE, end=MIDNIGHT, status="open")],
                factor=dict(version="1", base_date="2025-01-01", published_at=1, effective_at=1, api_key="secret"),
            ),
        ),
    ],
)
def test_market_identity_cannot_smuggle_private_fields_to_the_browser(
    tmp_path: Path, instrument: dict, series: dict
) -> None:
    with pytest.raises(ValueError, match="private"):
        catalog.publish(tmp_path, instrument, series, [LAST])


@V2
def test_sampled_source_never_claims_complete_coverage(tmp_path: Path) -> None:
    series = dict(TRADE, coverage="partial")
    meta = catalog.publish(tmp_path, BTC, series, [LAST])
    assert meta["gaps"] == [dict(start=MIDNIGHT - MINUTE, end=MIDNIGHT, reason="partial")]


@V2
def test_engine_close_time_checked_before_adding_catalog_metadata(tmp_path, monkeypatch):
    meta = catalog.publish(tmp_path, BTC, TRADE, [LAST])
    native = catalog._native

    def early_close(*args, **kwargs):
        result = native(*args, **kwargs)
        result["engine"][0]["close_time"] -= MINUTE
        return result

    monkeypatch.setattr(catalog, "_native", early_close)
    result = catalog.read(tmp_path, BTC, TRADE, meta, TRADE["start"], MIDNIGHT, MIDNIGHT)
    assert result["engine_error"]
    assert result["engine"][0]["close_time"] == MIDNIGHT - MINUTE
    assert result["bars"][0]["close_time"] == MIDNIGHT


@V2
def test_unknown_timing_is_a_gap_and_local_observation_is_not_source_publication(tmp_path):
    series = dict(TRADE, end=MIDNIGHT + 2 * MINUTE)
    rows = [
        dict(LAST, published_at=None),
        dict(LAST, time=MIDNIGHT, available_at=None),
        dict(LAST, time=MIDNIGHT + MINUTE, available_at=series["end"] + 1),
    ]
    meta = catalog.publish(tmp_path, BTC, series, rows)
    result = catalog.read(tmp_path, BTC, series, meta, series["start"], series["end"], series["end"] + 1)
    assert result["gaps"][0] == dict(start=TRADE["start"], end=MIDNIGHT + MINUTE, reason="unknown_availability")
    assert result["engine"] == []
    (bar,) = result["bars"]
    assert bar["available_at"] == series["end"] + 1 and bar["published_at"] is None


@pytest.mark.parametrize(
    "instrument, message",
    [
        (dict(BTC, venue="Other"), "instrument identity"),
        (dict(BTC, multiplier="0"), "invalid multiplier"),
        (dict(STOCK, unit="contracts"), "equity volume"),
    ],
)
def test_reject_inconsistent_venue_or_contract_units_before_replay(tmp_path, instrument, message):
    with pytest.raises(ValueError, match=message):
        catalog.publish(tmp_path, instrument, TRADE, [LAST])
