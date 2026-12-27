"""File synthetic exchange sessions, corrected revenue and updated news in a disposable project."""

import argparse
import json
from pathlib import Path

from src.config.evidence import evidence_settings
from src.evidence.store import EvidenceStore
from src.projects.shared import get_store

MINUTE = 60_000
CLOSE = 1735851600000  # 2025-01-02 16:00 America/New_York
OPEN = 1735914600000  # 2025-01-03 09:30 America/New_York
FIRST = CLOSE - 3 * MINUTE
END = OPEN + 2 * MINUTE
STOCK = dict(
    id="SYNC.XNYS",
    name="Synthetic Instruments",
    venue="XNYS",
    symbol="SYNC",
    product="equity",
    base="SYNC",
    quote="USD",
    unit="shares",
    raw_unit="shares",
    multiplier="1",
    price_step="0.01",
    size_step="1",
    timezone="America/New_York",
    calendar="XNYS-offline-2025",
    version="1",
)


def generate() -> tuple[str, str, dict]:
    projects = get_store()
    evidence = EvidenceStore(*evidence_settings())
    project = projects.create_project(name="Offline equity review").project_id
    series = dict(
        start=FIRST,
        end=END,
        interval="1m",
        price_type="trade",
        adjustment="forward",
        source="offline-exchange",
        factor=dict(version="1", base_date="2025-01-02", published_at=FIRST - MINUTE, effective_at=FIRST),
        sessions=[
            dict(start=FIRST, end=FIRST + MINUTE, status="open"),
            dict(start=FIRST + MINUTE, end=CLOSE - MINUTE, status="halt"),
            dict(start=CLOSE - MINUTE, end=CLOSE, status="open"),
            dict(start=CLOSE, end=OPEN, status="closed"),
            dict(start=OPEN, end=END, status="open"),
        ],
    )
    market = evidence.publish_market(
        project,
        STOCK,
        series,
        [
            dict(time=FIRST, open="51", high="51.2", low="50", close="50.5", raw_volume="12", confirmed=True),
            dict(
                time=CLOSE - MINUTE, open="50.5", high="50.5", low="50.5", close="50.5", raw_volume="0", confirmed=True
            ),
            dict(time=OPEN, open="52", high="54", low="51", close="53.75", raw_volume="1200", confirmed=True),
            dict(time=OPEN + MINUTE, open="53.75", high="55", low="53", close="54", raw_volume="88", confirmed=True),
        ],
    )
    scope = dict(start=FIRST, end=END, coverage="complete", source="offline-wire")
    fact = dict(
        id="release",
        issuer="SYNC",
        period="2024Q3",
        metric="revenue",
        value="100",
        unit="USD",
        published_at=FIRST + 1,
        available_at=FIRST + 10,
    )
    news = dict(
        id="guidance",
        title="Initial guidance",
        published_at=FIRST + 20,
        available_at=FIRST + 30,
        url="https://example.org/guidance",
    )
    editions = []
    for kind, initial, revision in (
        ("fundamentals", fact, dict(fact, id="amended", value="120", published_at=OPEN, available_at=OPEN + 10)),
        ("news", news, dict(news, title="Revised guidance", published_at=OPEN + 20, available_at=OPEN + 30)),
    ):
        old = evidence.publish_events(project, STOCK, scope, kind, [initial])
        editions.append(
            evidence.publish_events(
                project, STOCK, scope, kind, [initial, revision], previous=old, reason="Issuer amended revenue"
            )
        )
    note, _ = projects.save_note(
        project_id=project,
        subject="SYNC.XNYS · Revenue amendment",
        data_as_of="2025-01-03",
        content="Synthetic example. Revenue was restated from USD 100 to USD 120 after the prior close.",
        review_links=[],
        session_id="offline-equity",
    )
    assert note.filed_reference
    evidence.register_research(project, note.filed_reference, market, editions, END)

    # Hand-worked oracle, independent of the OHLCV import and the v2 conversion.
    expected = dict(
        snapshot_id=market,
        instrument="SYNC.XNYS",
        interval="1m",
        price_type="trade",
        adjustment="forward",
        unit="shares",
        bars=[
            dict(
                time=1735851420000,
                close_time=1735851480000,
                open="51.00",
                high="51.20",
                low="50.00",
                close="50.50",
                volume="12",
            ),
            dict(
                time=1735851540000,
                close_time=1735851600000,
                open="50.50",
                high="50.50",
                low="50.50",
                close="50.50",
                volume="0",
            ),
            dict(
                time=1735914600000,
                close_time=1735914660000,
                open="52.00",
                high="54.00",
                low="51.00",
                close="53.75",
                volume="1200",
            ),
            dict(
                time=1735914660000,
                close_time=1735914720000,
                open="53.75",
                high="55.00",
                low="53.00",
                close="54.00",
                volume="88",
            ),
        ],
    )
    return project, note.filed_reference, expected


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("expected", type=Path)
    args = parser.parse_args()
    project, reference, expected = generate()
    args.expected.write_text(json.dumps([expected], indent=2) + "\n")
    print(json.dumps(dict(project_id=project, filed_reference=reference)))
