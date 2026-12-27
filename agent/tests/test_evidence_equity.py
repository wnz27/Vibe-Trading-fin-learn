"""Open a real filed stock note through Vibe and query its point-in-time evidence."""

from pathlib import Path
import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.project_routes import register_project_routes
from src.projects import shared


@pytest.mark.skipif(
    not (os.getenv("VIBE_EVIDENCE_DSN") and os.getenv("VIBE_EVIDENCE_V2_PYTHON")),
    reason="requires a disposable PostgreSQL database and independent Nautilus v2",
)
def test_filed_equity_research_filters_market_and_disclosures_at_the_same_cutoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.evidence_equity_sample import FIRST, CLOSE, END, generate

    pytest.importorskip("psycopg")
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    app = FastAPI()
    register_project_routes(app, lambda: None, lambda: None)
    try:
        project, reference, expected = generate()
        with TestClient(app) as client:
            for cutoff, count, revenue, title in (
                (FIRST, 0, [], []),
                (CLOSE, 2, ["100"], ["Initial guidance"]),
                (END, 4, ["120"], ["Revised guidance"]),
            ):
                response = client.get(
                    f"/api/projects/{project}/evidence",
                    params=dict(filed_reference=reference, cutoff=cutoff),
                )
                assert response.status_code == 200
                view = response.json()
                assert view["status"] == "linked" and not view["run"] and not view["gaps"]
                assert view["snapshot_id"] == expected["snapshot_id"]
                assert reference in [r["filed_reference"] for r in view["references"]]
                for name in ("bars", "engine"):
                    assert len(view[name]) == count
                    for actual, want in zip(view[name], expected["bars"][:count], strict=True):
                        assert want.items() <= actual.items()
                events = {e["kind"]: e["records"] for e in view["events"]}
                assert [row["value"] for row in events["fundamentals"]] == revenue
                assert [row["title"] for row in events["news"]] == title
    finally:
        shared.reset()
