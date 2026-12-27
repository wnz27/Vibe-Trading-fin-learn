"""Generate a private two-day synthetic OKX chain using the independent v2 interpreter."""

import argparse
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from src.nautilus_daily import okx, okx_books, okx_daily
from src.nautilus_daily.contract import DAY, read_binding, read_day, start
from src.nautilus_daily.exporter import publish

FIRST = date(2026, 1, 2)
BEGIN = int(start(FIRST).timestamp()) * 1000
SERIES = "p2-offline"
# Allow three fills at synthetic prices around 100 USDT with P1's 50k simulation.
FILTERS = dict(okx.FILTERS, maxMktSz="1000000")


def _candle(t: int, period: int) -> tuple:
    if period == okx.HOUR:
        return (100, 110, 90, 108, 60) if t >= BEGIN - okx.DAY else (100, 101, 99, 100, 60)
    minute = (t - BEGIN) // 60000
    if 1200 <= minute < 1380:
        return [(100, 111, 99, 110, 20), (110, 111, 109, 110, 1), (110, 113, 109, 112, 1)][minute // 60 - 20]
    return {
        1380: (112, 113, 109, 111, 10000),
        1438: (100, 103, 98, 101, "0.12"),
        1439: (101, 102, 99, 100, "0.05"),
        1440: (100, 104, 100, 103, "0.07"),
    }.get(minute, (100, 101, 99, 100, 1))


def _feed(endpoint: str, *, instId: str, **params) -> list:
    assert instId == FILTERS["instId"]
    if endpoint == "public/instruments":
        return [FILTERS]
    end = params["after"]
    if endpoint == "public/funding-rate-history":
        return [dict(instId=instId, fundingTime=str(end - 1 - i * 8 * okx.HOUR), realizedRate="0") for i in range(4)]
    period = okx.HOUR if params["bar"] == "1H" else 60000
    rows = []
    for i in range(1, params["limit"] + 1):
        t = end - i * period
        o, h, low, c, v = _candle(t, period)
        volumes = [] if "history-mark" in endpoint else [int(Decimal(v) * 100), v, Decimal(v) * c]
        rows.append(list(map(str, [t, o, h, low, c, *volumes, 1])))
    return rows


def _books(day: date, **kwargs) -> dict:
    begin = int(start(day).timestamp()) * 1000
    return {str(t): [t + 500, "111", "113", "OKX"] for t in range(begin, begin + okx.DAY, okx.HOUR)}


def generate(directory: Path, validation: Path | None = None) -> None:
    from examples.backtest.perp_tranche.__main__ import verify

    if validation is None:
        verify(directory / "validation")
        validation = directory / "validation/validation.json"
    root, registry = directory / "public", directory / "private"
    okx_daily.register_instrument(registry / f".{SERIES}-okx", okx.definition(FILTERS))
    with patch.object(okx, "fetch", _feed), patch.object(okx_books, "history", _books):
        for day in (FIRST, FIRST + DAY):
            okx_daily.process(root, registry, SERIES, validation, FIRST, day)
            publish(root, SERIES, day, registry=registry)
            summary = read_day(root, read_binding(root, SERIES), day)
            assert summary["status"] == "complete" and summary["minute_count"] == 1440
            assert (summary["fills"] > 0) == (day == FIRST)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--validation", type=Path)
    args = parser.parse_args()
    generate(args.directory.resolve(), args.validation)
