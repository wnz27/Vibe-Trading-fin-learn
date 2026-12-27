"""Read the exact filing through the authenticated project routes."""

from pathlib import Path
import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.project_routes import register_project_routes
from src.projects.shared import get_store
from src.projects.store import ProjectStore

ProjectAPI = tuple[ProjectStore, TestClient]


@pytest.fixture
def projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProjectAPI:
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    app = FastAPI()
    register_project_routes(app, lambda: None, lambda: None)
    return get_store(), TestClient(app)


def _file(projects, pid, **fields):
    note, _ = projects.save_note(
        project_id=pid, subject="Frozen", content="Archived", data_as_of="2026-01-04", review_links=[], **fields
    )
    return note.filed_reference


def test_exact_project_and_missing_receipt(projects: ProjectAPI) -> None:
    store, api = projects
    pid = store.create_project("Test").project_id
    other = store.create_project("Other").project_id
    ref = _file(store, pid, run_id="nautilus_legacy", evidence=[dict(kind="nautilus_daily", summary=None)])
    params = {"filed_reference": ref}
    assert api.get(f"/api/projects/{pid}/evidence", params=params).json()["status"] == "unlinked"
    assert api.get(f"/api/projects/{other}/evidence", params=params).status_code == 404
    assert api.get(f"/api/projects/{pid}/evidence", params={"filed_reference": ref + "0"}).status_code == 404


def test_index_outage_cannot_hide_the_original_filing(projects: ProjectAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    store, api = projects
    pid = store.create_project("Outage").project_id
    ref = _file(store, pid, session_id="offline-report")
    monkeypatch.setenv("VIBE_EVIDENCE_DSN", "host=/missing-vibe-test-socket dbname=postgres")
    result = api.get(f"/api/projects/{pid}/evidence", params={"filed_reference": ref}).json()
    assert result["status"] == "unavailable" and "references" not in result
    assert store.filed_revision(ref)[0].content == "Archived"


@pytest.mark.skipif(
    not (os.getenv("VIBE_EVIDENCE_DSN") and os.getenv("VIBE_EVIDENCE_V2_PYTHON")), reason="requires PostgreSQL and v2"
)
def test_reverse_lookup_respects_project_revocation_and_correction_window(projects: ProjectAPI) -> None:
    from src.config.evidence import evidence_settings
    from src.evidence.store import EvidenceStore
    from src.nautilus_daily.okx import DEFAULT

    pytest.importorskip("psycopg")
    archive, api = projects
    store = EvidenceStore(*evidence_settings())
    start = 1767398340000
    close = start + 60000
    series = dict(start=start, end=close, interval="1m", price_type="trade", adjustment="na", source="OKX")
    candle = dict(time=start, open="101", high="102", low="99", close="100", raw_volume="5", confirmed=True)
    first, second = (archive.create_project(name).project_id for name in ["Public", "Other"])

    def publish(pid):
        note = _file(archive, pid, session_id=pid)
        key = store.publish_market(pid, DEFAULT, series, [candle])
        store.register_research(pid, note, key, [], close)
        return note, key

    ref, snapshot = publish(first)
    hidden, shared = publish(second)
    assert snapshot == shared
    correction = store.publish_market(
        first,
        DEFAULT,
        series,
        [dict(candle, close="100.1", published_at=close + 30)],
        previous=snapshot,
        reason="Revised close",
    )
    endpoint = f"/api/projects/{first}/evidence"
    impact = api.get(endpoint, params=dict(filed_reference=ref, snapshot_id=correction, cutoff=close + 40))
    assert hidden not in impact.text and second not in impact.text
    assert impact.json()["bars"][0]["close"] == "100.1"
    assert [r["filed_reference"] for r in impact.json()["references"]] == [ref]
    reverse = f"{endpoint}/{snapshot}/references"
    assert api.get(reverse, params={"start": close, "end": close + 1}).json()["references"] == []
    assert api.get(reverse).json()["references"] == impact.json()["references"]
    store.revoke(first, snapshot)
    store.rebuild()
    assert api.get(reverse).status_code == 404
    assert api.get(endpoint, params=dict(filed_reference=ref)).json()["status"] == "unavailable"
    assert (
        api.get(f"/api/projects/{second}/evidence", params=dict(filed_reference=hidden)).json()["bars"][0]["close"]
        == "100.0"
    )


@pytest.mark.skipif(
    not (os.getenv("VIBE_EVIDENCE_DSN") and os.getenv("VIBE_EVIDENCE_V2_PYTHON")), reason="requires PostgreSQL and v2"
)
def test_unavailable_swap_and_incompatible_stock_keep_the_original_selection_intact(projects: ProjectAPI) -> None:
    from src.config.evidence import evidence_settings
    from src.evidence.store import EvidenceStore
    from src.nautilus_daily.okx import DEFAULT, FILTERS, definition
    from tests.evidence_equity_sample import STOCK

    pytest.importorskip("psycopg")
    archive, api = projects
    store = EvidenceStore(*evidence_settings())
    pid = archive.create_project("Switch").project_id
    ref = _file(archive, pid, session_id=pid)
    begin = 1735914600000
    end = begin + 60000
    series = dict(start=begin, end=end, interval="1m", price_type="trade", adjustment="na", source="OKX")
    row = dict(time=begin, open="101", high="102", low="99", close="100", raw_volume="5", confirmed=True)
    origin = store.publish_market(pid, DEFAULT, series, [row])
    store.register_research(pid, ref, origin, [], end)
    another = dict(DEFAULT, id="BTC-USDT-SWAP.OTHER", venue="OTHER")
    other = store.publish_market(pid, another, dict(series, source="OTHER"), [dict(row, close="101")])
    mark = store.publish_market(pid, DEFAULT, dict(series, price_type="mark"), [dict(row, raw_volume=None)])
    swap = definition(dict(FILTERS, instId="ETH-USDT-SWAP", ctValCcy="ETH", ctVal="0.1"))
    empty = store.publish_market(pid, swap, dict(series, coverage="unavailable"), [])
    equity = dict(series, source="XNYS", adjustment="none", sessions=[dict(start=begin, end=end, status="open")])
    stock = store.publish_market(pid, STOCK, equity, [row])
    endpoint = f"/api/projects/{pid}/evidence"
    for target, reason in (
        (empty, "unavailable"),
        (stock, "incompatible: adjustment"),
        (mark, "incompatible: price_type"),
    ):
        view = api.get(endpoint, params=dict(filed_reference=ref, snapshot_id=target)).json()
        assert view["snapshot_id"] == target and view["origin"] == origin and view["run"] is None
        assert not any(view[k] for k in ("bars", "engine", "events", "references"))
        assert dict(start=begin, end=end, reason=reason) in view["gaps"]
    separate = api.get(endpoint, params=dict(filed_reference=ref, snapshot_id=other)).json()
    assert separate["instrument"]["venue"] == "OTHER" and separate["engine"][0]["close"] == "101.0"
    assert not separate["references"] and not separate["run"]
    restored = api.get(endpoint, params=dict(filed_reference=ref)).json()
    assert restored["snapshot_id"] == origin and restored["engine"][0]["volume"] == "0.0500"
    assert restored["engine"][0]["close"] == "100.0"
