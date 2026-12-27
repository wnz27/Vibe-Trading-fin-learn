"""Synthetic OKX development data for the P3 worked example. No exchange credentials."""

from decimal import Decimal
from typing import TYPE_CHECKING

from src.nautilus_daily.okx import DAY, FILTERS, HOUR, definition

if TYPE_CHECKING:
    from src.evidence.store import EvidenceStore

BEGIN = 1767312000000  # 2026-01-02 00:00 UTC
END = BEGIN + DAY


def _trade(i: int) -> tuple:
    if i < 60:
        return 90, 95, "88.4", 90, 1
    if i < 120:
        return 90, "93.3", "86.7", 90, 1
    if i < 180:
        return 90, "100.4", "89.6", 100, 20
    if i < 240:
        return 100, "101.1", 97, 99, 1
    if i < 300:
        return 99, "102.3", 97, 100, 1
    return {
        300: (100, 101, 97, 101, 1000),  # Partial minute, cannot prove an entry.
        301: (101, 101, 101, 101, 600),
        302: (101, 101, "99.5", 101, 80),
        303: (101, 101, "99.5", 101, 120),
        304: (101, 101, "98.7", 101, 120),
    }.get(i, (101, 101, 101, 101, 1))


def market(base: str) -> tuple[dict, list]:
    """One 05:00 UTC pulse confirmation, one non-zero 08:00 funding rate."""
    face = "0.01" if base == "BTC" else "0.1"
    lot = str(int(1 / Decimal(face)))
    instrument = definition(dict(FILTERS, instId=f"{base}-USDT-SWAP", ctValCcy=base, ctVal=face, lotSz=lot, minSz=lot))

    def row(ts, o, h, low, c, volume=None):
        return dict(
            time=ts,
            open=str(o),
            high=str(h),
            low=str(low),
            close=str(c),
            confirmed=True,
            raw_volume=None if volume is None else format(Decimal(volume) / Decimal(face), "f"),
        )

    warmup = [
        row(ts, 92, "96.6", 90, 95, 60) if ts >= BEGIN - DAY else row(ts, 90, "93.3", "86.7", 90, 60)
        for ts in range(BEGIN - 90 * DAY, BEGIN, HOUR)
    ]
    trade = [row(BEGIN + i * 60000, *_trade(i)) for i in range(1440)]
    mark = [row(t, 100, 100, 100, 100) for t in range(BEGIN, END, 60000)]
    funding = [
        dict(time=t, available_at=t + 1, rate="0.0001" if t == BEGIN + 8 * HOUR else "0")
        for t in range(BEGIN, END + 1, 8 * HOUR)
    ]
    at = BEGIN + 5 * HOUR
    book = [dict(time=at, available_at=at + 500, bid="100", ask="101")]
    series = dict(start=BEGIN, end=END, source="OKX", interval="1m", adjustment="na", price_type="trade")
    aux = dict(start=BEGIN, end=END + 1, source="OKX")
    return instrument, [
        ("trade", series, trade),
        ("mark", dict(series, price_type="mark"), mark),
        ("warmup", dict(series, interval="1h", start=BEGIN - 90 * DAY, end=BEGIN), warmup),
        ("funding", aux, funding),
        ("book", aux, book),
    ]


def publish(store: "EvidenceStore", project: str, base: str) -> str:
    """Publish five independent P2 snapshots and return the trade snapshot id."""
    instrument, streams = market(base)
    ids = {}
    for purpose, series, rows in streams:
        if purpose in {"funding", "book"}:
            ids[purpose] = store.publish_aux(project, instrument, series, purpose, rows)
        else:
            ids[purpose] = store.publish_market(project, instrument, series, rows)
    return ids["trade"]
