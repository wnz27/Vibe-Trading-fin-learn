"""Prepare the offline browser project and audit its independent v2 artifacts."""

import argparse
import csv
import gzip
import hashlib
import json
import os
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from evidence_acceptance import _state
from experiment_market import publish
from src.config.evidence import evidence_settings
from src.evidence.query import references
from src.evidence.store import EvidenceStore
from src.projects.shared import get_store

OBSERVATIONS = ("同额成交时，三档挂单手续费较低。", "价格未回到第二档，主动单成交更多。")


def fixed_selection(question: str, candidates: list[str]) -> list[int]:
    """Always select the same two synthetic observations, even after a prior run."""
    return [candidates.index(text) for text in OBSERVATIONS if text in candidates]


def prepare(directory: Path, pid: str, store: EvidenceStore) -> None:
    """Add only synthetic material to the isolated P2 fixture."""
    projects = get_store()
    for text in OBSERVATIONS:
        projects.save_note(project_id=pid, subject="模拟观察", source="user", content=text, data_as_of="2026-01-04")
    snapshots = {base: publish(store, pid, base) for base in ("BTC", "ETH")}
    (directory / "p3.json").write_text(json.dumps(snapshots))


def verify(directory: Path, context: dict, store: EvidenceStore) -> None:
    """Check native fills, wealth and original filing independently of the UI."""
    pid = context["project_id"]
    browser = json.loads((directory / "browser.json").read_text())
    root = store.root / "experiments" / pid / browser["experiment_id"]
    state = json.loads((root / (browser["revision"] + ".json")).read_bytes())
    original, replay = state["runs"]
    assert original["run_id"] == replay["original_run_id"] == browser["run_id"]
    assert replay["run_id"] == browser["replay_id"] and replay["difference"] is None
    assert original["status"] == replay["status"] == "complete"
    assert original["notes"][0]["path_id"] == "BTC-A" and original["notes"][0]["sequence"] == 32
    reports = []
    business = {}
    for rid in (browser["run_id"], browser["replay_id"]):
        (receipt,) = store.find(pid, kind="experiment", link={"run_id": rid})
        links = receipt["links"]
        note = get_store().get_revision(links["report_revision"])
        assert note and note.verification_status == "unverified" and "本批样本不支持" in note.content
        assert "相反案例" in note.content
        reports.append(note.revision_id)
        assert links["freeze_id"] == state["freeze_id"]
        folder = root / rid
        (publication,) = store.records(receipt)
        assert set(publication["comparisons"]) == {"BTC", "ETH"}
        for table in publication["comparisons"].values():
            assert len(table["included"]) == 1 and not table["excluded"]
        for key, payload in publication["paths"].items():
            assert key in {"BTC-A", "BTC-B", "ETH-A", "ETH-B"}
            fields = {k: v for k, v in payload.items() if k != "run_id"}
            assert fields == business.setdefault(key, fields)
        for base in ("BTC", "ETH"):
            for arm in ("A", "B"):
                path = folder / f"{base}-{arm}"
                proof = json.loads((path / "receipt.json").read_bytes())
                for name, checksum in proof["files"].items():
                    assert hashlib.sha256((path / name).read_bytes()).hexdigest() == checksum
                events = list(map(json.loads, (path / "events.jsonl").read_text().splitlines()))
                fills = [e for e in events if e["kind"] == "fill"]
                assert [Decimal(e["qty"]) for e in fills] == ([4, 6, 6] if arm == "A" else [12, 18])
                assert [Decimal(e["price"]) for e in fills] == ([100, 100, 99] if arm == "A" else [101, 101])
                assert sum(Decimal(e["fee"]) for e in fills) == Decimal("0.22316" if arm == "A" else "1.212")
                payments = [e for e in events if e["kind"] == "funding" and Decimal(e["amount"])]
                assert [Decimal(e["amount"]) for e in payments] == [Decimal("-0.16" if arm == "A" else "-0.30")]
                assert payments[0]["ts"] == 1767340800000000000
                if arm == "A":
                    canceled = next(e for e in events if e["kind"] == "OrderCanceled" and e["role"] == "entry2")
                    assert canceled["ts"] == int(browser["evidence"]["anomaly"]["time"]) * 1000000
                with gzip.open(path / "wealth.csv.gz", "rt") as rows:
                    points = list(csv.DictReader(rows))
                assert len(points) == 1440
                assert Decimal(points[-1]["wealth"]) == Decimal("50005.61684" if arm == "A" else "49968.488")
                assert Decimal(json.loads((path / "metrics.json").read_bytes())["development"]["difference"]) == 0
        for key in json.loads((directory / "p3.json").read_text()).values():
            refs = [r for r in references(store, pid, key, 0, 2**63 - 1) if r["run_id"] == rid]
            assert len([r for r in refs if r["purpose"] == "trade"]) == 2
            assert all(r["report_revision"] == note.revision_id for r in refs)
    assert browser["run_id"] != browser["replay_id"] and reports[0] != reports[1]
    assert context["baseline"] == _state(directory, context)
    assert get_store().filed_revision(context["filed_reference"])[0].content == (directory / "original.md").read_text()
    print(
        json.dumps(
            dict(
                project_id=pid,
                plan_revision=state["plan_revision"],
                strategy=state["plan"]["versions"]["runtime"]["strategy"],
                report_revisions=reports,
                freeze_id=links["freeze_id"],
                paths=8,
                minutes_per_path=1440,
                **browser,
            ),
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("action", choices=("prepare", "serve", "verify"))
    args = parser.parse_args()
    directory = args.directory.resolve()
    assert Path(os.environ["VIBE_TRADING_HOME"]).resolve() == directory / "home"
    context = json.loads((directory / "context.json").read_text())
    store = EvidenceStore(*evidence_settings())
    if args.action == "prepare":
        prepare(directory, context["project_id"], store)
    elif args.action == "serve":
        import uvicorn
        from api_server import app

        with patch("src.experiments.research.local_selection", side_effect=fixed_selection):
            uvicorn.run(app, host="127.0.0.1", port=53945, lifespan="off")
    else:
        verify(directory, context, store)
