"""Offline project evidence, using an isolated namespace in a real PostgreSQL database."""

from pathlib import Path
import os
from concurrent.futures import ThreadPoolExecutor

import pytest

from src.evidence.store import EvidenceStore

A = "prj_000000000001"
B = "prj_000000000002"
STOCK = dict(
    id="TEST.XNYS",
    symbol="TEST",
    venue="XNYS",
    name="Test",
    product="equity",
    base="TEST",
    quote="USD",
    unit="shares",
    raw_unit="shares",
    multiplier="1",
    price_step="0.01",
    size_step="1",
    timezone="America/New_York",
    calendar="XNYS-1",
    version="1",
)
DAY = 86_400_000
T = 1735776000000
SCOPE = dict(source="wire", start=T, end=T + DAY, coverage="complete")
STORY = dict(id="wire-1", title="First edition", url="https://example.org/1", published_at=T, available_at=T + 100)


@pytest.fixture
def store(tmp_path: Path) -> EvidenceStore:
    dsn = os.getenv("VIBE_EVIDENCE_DSN")
    if not dsn:
        pytest.skip("requires a disposable PostgreSQL database")
    pytest.importorskip("psycopg")
    return EvidenceStore(tmp_path, dsn)


def test_retry_publish_rebuild_and_revoke_project_scope(store: EvidenceStore, tmp_path: Path) -> None:
    def publish(project):
        return store.publish_events(project, STOCK, SCOPE, "news", [STORY])

    with ThreadPoolExecutor(max_workers=3) as pool:
        first, retry, shared = pool.map(publish, [A, A, B])
    assert first == retry == shared
    assert store.read_events(A, first, T + 100)["records"][0]["title"] == "First edition"
    store.revoke(B, first)
    store.rebuild()
    assert store.read_events(A, first, T + 100)["records"][0]["title"] == "First edition"
    with pytest.raises(ValueError, match="permission"):
        store.read_events(B, first, T + 100)


@pytest.mark.skipif(not os.getenv("VIBE_EVIDENCE_V2_PYTHON"), reason="independent v2")
def test_correction_has_its_own_as_of_time_and_immutable_predecessor(store: EvidenceStore) -> None:
    from src.nautilus_daily.okx import DEFAULT

    series = dict(start=T - 60000, end=T, interval="1m", price_type="trade", adjustment="na", source="OKX")
    row = dict(time=T - 60000, open="101", high="102", low="99", close="100", raw_volume="5", confirmed=True)
    s1 = store.publish_market(A, DEFAULT, series, [row])
    corrected = dict(row, close="100.1", published_at=T + 100)
    s2 = store.publish_market(A, DEFAULT, series, [corrected], previous=s1, reason="exchange correction")
    assert s1 != s2
    assert store.read_market(A, s1, T - 60000, T, T + 100)["bars"][0]["close"] == "100.0"
    assert store.read_market(A, s2, T - 60000, T, T)["bars"] == []
    after = store.read_market(A, s2, T - 60000, T, T + 100)
    assert after["bars"][0]["close"] == "100.1" and not after["engine"]
    with pytest.raises(ValueError, match="availability"):
        store.publish_market(A, DEFAULT, series, [dict(row, close="100.1")], previous=s2, reason="Reimport")
    assert after["changes"]["start"] == T - 60000 and "close" in after["changes"]["fields"]
    with pytest.raises(ValueError, match="permission"):
        store.read_market(B, s2, T - 60000, T, T + 100)


def test_no_live_or_diagnostic_receipts(store: EvidenceStore) -> None:
    for mode in ("live", "diagnostic"):
        with pytest.raises(ValueError, match="simulation"):
            store.register_run(A, dict(mode=mode), {})


def test_point_in_time_disclosures_and_news(store: EvidenceStore) -> None:
    initial = dict(
        id="filing",
        issuer="ABC",
        period="2024Q3",
        metric="revenue",
        value="100",
        unit="USD",
        published_at=T + 2,
        available_at=T + 5,
    )
    revised = dict(initial, id="amendment", value="120", published_at=T + 10, available_at=T + 20)
    old = store.publish_events(A, STOCK, SCOPE, "fundamentals", [initial])
    latest = store.publish_events(
        A, STOCK, SCOPE, "fundamentals", [initial, revised], previous=old, reason="restatement"
    )
    for key, cutoff, want in [
        (old, T + 4, []),
        (old, T + 21, ["100"]),
        (latest, T + 19, ["100"]),
        (latest, T + 20, ["120"]),
    ]:
        assert [r["value"] for r in store.read_events(A, key, cutoff)["records"]] == want
    updated = dict(STORY, title="Later edition", published_at=T + 200, available_at=T + 210)
    news = store.publish_events(A, STOCK, SCOPE, "news", [STORY, STORY, updated])
    assert [r["title"] for r in store.read_events(A, news, T + 209)["records"]] == ["First edition"]
    assert [r["title"] for r in store.read_events(A, news, T + 210)["records"]] == ["Later edition"]
    assert store.read_events(A, news, T + 210)["records"][0]["first_published_at"] == T


def test_safe_date_only_and_unknown_time_and_nonempty_coverage(store: EvidenceStore) -> None:
    date_only = dict(STORY, published_date="2025-01-02", source_timezone="America/New_York")
    date_only.pop("published_at")
    date_only.pop("available_at")
    item = store.publish_events(A, STOCK, SCOPE, "news", [date_only])
    midnight_ny = T + DAY + 5 * 3600000
    assert not store.read_events(A, item, midnight_ny - 1)["records"]
    assert store.read_events(A, item, midnight_ny)["records"][0]["published_date"] == "2025-01-02"
    date_only.pop("source_timezone")
    undated = store.publish_events(A, STOCK, SCOPE, "news", [date_only])
    uncertain = store.read_events(A, undated, midnight_ny)
    assert uncertain["coverage"] == "unknown" and not uncertain["records"]
    for quality in ("complete", "partial", "unavailable"):
        key = store.publish_events(A, STOCK, dict(SCOPE, coverage=quality), "news", [])
        result = store.read_events(A, key, T + 1)
        assert result["coverage"] == quality and result["records"] == []


def test_retry_does_not_rewrite_first_observation_or_republish_changed_bytes(store: EvidenceStore) -> None:
    first = store.publish_events(A, STOCK, SCOPE, "news", [dict(STORY, collected_at=T + 500)])
    retry = store.publish_events(A, STOCK, SCOPE, "news", [dict(STORY, collected_at=T + 1000)])
    assert first == retry
    assert store.read_events(A, first, T + 1000)["records"][0]["collected_at"] == T + 500
    # Break one archived object, leaving the rest of the receipts untouched.
    damaged = next(store.root.rglob("records.json"))
    damaged.write_text("[]")
    with pytest.raises(ValueError, match="checksum"):
        store.read_events(A, first, T + 1000)
    with pytest.raises(ValueError, match="checksum"):
        store.publish_events(A, STOCK, SCOPE, "news", [dict(STORY, collected_at=T + 1500)])


def test_no_private_metadata_or_conflicting_versions(store: EvidenceStore) -> None:
    for extra in (dict(account="real"), dict(order="broker"), dict(source="/private/registry")):
        with pytest.raises(ValueError):
            store.publish_events(A, STOCK, dict(SCOPE, **extra), "news", [STORY])
    with pytest.raises(ValueError, match="Conflicting"):
        store.publish_events(A, STOCK, SCOPE, "news", [STORY, dict(STORY, title="Rewrite")])


def test_auxiliary_data_never_carries_private_account_or_order_fields(store: EvidenceStore) -> None:
    from src.nautilus_daily.okx import DEFAULT

    scope = dict(start=T, end=T + DAY, source="OKX")
    for bad in (
        dict(time=T, available_at=T + 1, bid="100", ask="101", order="private"),
        dict(time=T - 1, available_at=T, bid="100", ask="101"),
        dict(time=T, available_at=T - 1, bid="99", ask="100"),
    ):
        with pytest.raises(ValueError):
            store.publish_aux(A, DEFAULT, scope, "book", [bad])


def test_failed_publication_cannot_be_discovered_and_retry_reuses_version(store: EvidenceStore, tmp_path: Path) -> None:
    from src.evidence.index import Unavailable

    failed = EvidenceStore(tmp_path, "host=/missing-vibe-test-socket dbname=postgres")
    with pytest.raises(Unavailable):
        failed.publish_events(A, STOCK, SCOPE, "news", [STORY])
    store.rebuild()
    assert not store.find(A)
    good = store.publish_events(A, STOCK, SCOPE, "news", [STORY])
    assert [r["id"] for r in store.find(A)] == [good]
    manifest = next(tmp_path.rglob("manifest.json"))
    import json

    data = json.loads(manifest.read_text())
    manifest.write_text(json.dumps(dict(data, format=999)))
    with pytest.raises(ValueError, match="Unknown"):
        store.rebuild()
    manifest.write_text(json.dumps(dict(data, published_at=T)))
    with pytest.raises(ValueError, match="checksum"):
        store.read_events(A, good, T + 100)
    manifest.write_text(json.dumps(data))
    assert store.read_events(A, good, T + 100)["records"][0]["title"] == "First edition"


def test_disclosures_cannot_hide_missing_coverage_or_private_fields(store: EvidenceStore) -> None:
    for scope in (
        dict(SCOPE, actual_start=T + 1000, actual_end=T + DAY),
        dict(SCOPE, actual_start=T, actual_end={"account": "private"}),
        dict(SCOPE, actual_start=T - DAY, actual_end=T),
    ):
        with pytest.raises(ValueError, match="coverage"):
            store.publish_events(A, STOCK, scope, "news", [])
    for story in (
        dict(STORY, summary="/Users/example/private/ledger"),
        dict(STORY, url="https://example.org/?token=secret"),
    ):
        with pytest.raises(ValueError):
            store.publish_events(A, STOCK, SCOPE, "news", [story])


def test_revised_news_tracks_changes_and_respects_revoked_predecessor(store: EvidenceStore) -> None:
    first = store.publish_events(A, STOCK, SCOPE, "news", [STORY])
    changed = dict(STORY, title="New information", published_at=T + 300, available_at=T + 400)
    key = store.publish_events(A, STOCK, SCOPE, "news", [STORY, changed], previous=first, reason="Update")
    view = store.read_events(A, key, T + 400)
    assert view["changes"] == dict(start=T + 400, end=T + DAY, fields=["title"])
    store.revoke(A, first)
    assert "previous" not in store.read_events(A, key, T + 400)


@pytest.mark.skipif(not os.getenv("VIBE_EVIDENCE_V2_PYTHON"), reason="independent v2")
def test_backfill_needs_availability_and_never_replays_an_after_close_repair(store: EvidenceStore) -> None:
    from src.nautilus_daily.okx import DEFAULT

    series = dict(start=T - 60000, end=T, interval="1m", price_type="trade", adjustment="na", source="OKX")
    row = dict(time=T - 60000, open="101", high="102", low="99", close="100", raw_volume="5", confirmed=True)
    missing = store.publish_market(A, DEFAULT, series, [])
    with pytest.raises(ValueError, match="availability"):
        store.publish_market(A, DEFAULT, series, [row], previous=missing, reason="Backfill")
    repaired = store.publish_market(
        A, DEFAULT, series, [dict(row, available_at=T + 5)], previous=missing, reason="Backfill"
    )
    assert store.read_market(A, repaired, T - 60000, T, T)["bars"] == []
    after = store.read_market(A, repaired, T - 60000, T, T + 5)
    assert len(after["bars"]) == 1 and not after["engine"]
