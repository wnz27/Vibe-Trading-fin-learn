"""Offline P4 acceptance inputs. Each window owns a disjoint 90-day warmup."""

from decimal import Decimal
from typing import TYPE_CHECKING

from src.nautilus_daily.okx import DAY, HOUR

from . import experiment_market

if TYPE_CHECKING:
    from src.evidence.store import EvidenceStore


def start(window: int) -> int:
    """UTC opening in milliseconds for rolling windows 1–3 and holdout 4."""
    return experiment_market.BEGIN + 91 * window * DAY


def market(base: str, window: int) -> tuple[dict, list]:
    """Two matched signals. The final ETH mark falls before the first exit."""
    instrument, streams = experiment_market.market(base)
    offset = start(window) - experiment_market.BEGIN
    streams = [(name, series.copy(), rows) for name, series, rows in streams]
    for _, series, rows in streams:
        series["start"] += offset
        series["end"] += offset
        for row in rows:
            row["time"] += offset
            if "available_at" in row:
                row["available_at"] += offset
    data = {purpose: rows for purpose, _, rows in streams}
    # Prior daily closes imply rising, falling and flat regimes, respectively.
    previous = ("90", "100", "95", "90")[window - 1]
    data["warmup"][-25].update(close=previous, high="100")
    face = Decimal(instrument["multiplier"])

    def bar(i, o, h, low, c, volume):
        data["trade"][i].update(open=o, high=h, low=low, close=c, raw_volume=format(Decimal(volume) / face, "f"))

    for i in range(16 * 60, 19 * 60):
        bar(
            i,
            *[
                ("94", "100", "94", "99.8", 300),
                ("99.8", "100", "99", "99.6", 1),
                ("99.6", "100", "99", "100", 1),
            ][i // 60 - 16],
        )
    at = start(window) + 19 * HOUR
    data["book"].append(dict(time=at, available_at=at + 500, bid="100", ask="101"))
    for i in (5 * 60, 19 * 60):
        bar(i + 1, "101", "101", "97.9", "101", 600)
        for j in range(i + 2, i + 5):
            bar(j, "101", "101", "101", "101", 100)
        bar(i + 5, "101", "103.5", "101", "101", 1000)
        bar(i + 6, "101", "101", "97.5", "101", 1000)
        low = "90" if base == "ETH" and window == 4 and i == 300 else "98"
        data["mark"][i + 1].update(low=low, close=low)
    return instrument, streams


def publish(store: "EvidenceStore", project: str, base: str, window: int) -> str:
    """Publish only into the caller's isolated, sealed test catalog."""
    instrument, streams = market(base, window)
    for purpose, series, rows in streams:
        if purpose in {"funding", "book"}:
            store.publish_aux(project, instrument, series, purpose, rows)
        else:
            key = store.publish_market(project, instrument, series, rows)
            if purpose == "trade":
                trade = key
    return trade
