"""File and publish the isolated two-day P2 fixture. Use --third while the browser is open."""

import argparse
import hashlib
import json
import os
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from src.config.evidence import evidence_settings
from src.evidence.daily import publish_run
from src.evidence.store import EvidenceStore
from src.nautilus_daily import okx
from src.nautilus_daily.contract import DAY, digest, start
from src.nautilus_daily.service import enable, preview, replay_day
from src.projects.shared import get_store
from src.reports import catalog
from src.scheduled_research.store import default_store

FIRST = date(2026, 1, 2)
START = int(start(FIRST).timestamp()) * 1000
END = START + 2 * okx.DAY
SERIES = "p2-offline"


def _file_reviews(directory: Path) -> dict:
    projects = get_store()
    pid = projects.create_project("P2 offline · OKX").project_id
    # Use a paused, isolated receiver. No scheduler thread or language model.
    with patch("src.scheduled_research.service.scheduler_status", return_value={"executable": True}):
        job = enable(preview(pid, SERIES, explain=False))
    job.paused = True
    assert default_store().update_current(job)
    first, second = [replay_day(job.id, day)["project_revision"] for day in (FIRST, FIRST + DAY)]
    note, _ = projects.filed_revision(second)
    (report,) = [r for r in catalog.catalog(source="review")["items"] if r["project_revision"] == second]
    body, _, _ = catalog.export("review", report["run_id"], report["version"], "markdown")
    assert body.decode() == note.content
    (directory / "original.md").write_bytes(body)
    return dict(
        project_id=pid,
        day_one_reference=first,
        filed_reference=second,
        report_run_id=report["run_id"],
        report_version=report["version"],
        job_id=job.id,
    )


def _btc_expected(i: int) -> tuple:
    # Worked prices are independent of the exchange fixture and the catalog.
    if i == 1438:
        return 100, 103, 98, 101, "0.12"
    if i == 1439:
        return 101, 102, 99, 100, "0.05"
    if i == 1440:
        return 100, 104, 100, 103, "0.07"
    if i == 1380:
        return 112, 113, 109, 111, 10000
    if 1320 <= i < 1380:
        return 110, 113, 109, 112, 1
    if 1260 <= i < 1320:
        return 110, 111, 109, 110, 1
    if 1200 <= i < 1260:
        return 100, 111, 99, 110, 20
    return 100, 101, 99, 100, 1


def _expected(key: str, base: str, values, **kwargs) -> dict:
    bars = []
    for i in range(2880):
        o, h, low, c, v = values(i)
        bars.append(
            dict(
                time=START + i * 60000,
                close_time=START + (i + 1) * 60000,
                open=str(o),
                high=str(h),
                low=str(low),
                close=str(c),
                volume=str(v),
            )
        )
    return dict(
        snapshot_id=key,
        instrument=f"{base}-USDT-SWAP.OKX",
        interval="1m",
        price_type="trade",
        adjustment="na",
        unit=base,
        bars=bars,
        **kwargs,
    )


def _btc(store: EvidenceStore, directory: Path, context: dict) -> dict:
    pid = context["project_id"]
    for day in (FIRST, FIRST + DAY):
        receipt = publish_run(store, pid, directory / "public", directory / "private", SERIES, day)
        run = store.get(pid, receipt)["links"]
        (trade,) = [i for i in run["inputs"] if i["purpose"] == "trade"]
        assert trade["start"] == START and trade["end"] == int(start(day + DAY).timestamp()) * 1000
    note, _ = get_store().filed_revision(context["filed_reference"])
    summary = note.evidence[0]["summary"]
    return _expected(
        trade["snapshot_id"],
        "BTC",
        _btc_expected,
        fill=dict(sequence=23, time=START + 1381 * 60000),
        **{k: summary[k] for k in ("run_id", "path_id", "freeze_id", "strategy_version")},
    )


def _alternative(store: EvidenceStore, pid: str, third: bool) -> dict:
    base = "T" + uuid4().hex[:6].upper() if third else "ETH"
    # Generate trading rules only when the third instrument is registered.
    suffix = int(base[-1], 16) if third else 0
    face, tick, expected_volume = (
        [("0.25", "0.05", "1.25"), ("0.125", "0.005", "0.625")][suffix % 2] if third else ("0.1", "0.01", "0.5")
    )
    filters = dict(okx.FILTERS, instId=f"{base}-USDT-SWAP", ctValCcy=base, ctVal=face, tickSz=tick)
    instrument = okx.definition(filters)

    def feed(endpoint, **params):
        assert params["instId"] == filters["instId"] and params["bar"] == "1m"
        return [
            [str(params["after"] - i * 60000), "200", "203", "198", "201.05", "5", str(Decimal(face) * 5), "0", "1"]
            for i in range(1, params["limit"] + 1)
        ]

    with patch.object(okx, "fetch", feed):
        rows = okx.market_rows(instrument, START, END)
    series = dict(start=START, end=END, interval="1m", price_type="trade", adjustment="na", source="OKX")
    key = store.publish_market(pid, instrument, series, rows)
    return _expected(key, base, lambda i: (200, 203, 198, "201.05", expected_volume))


def _state(directory: Path, context: dict) -> str:
    job = default_store().get(context["job_id"])
    assert job.paused and job.project_id == context["project_id"]
    files = {}
    for path in (directory / "private").rglob("*"):
        if path.is_file():
            files[str(path.relative_to(directory))] = hashlib.sha256(path.read_bytes()).hexdigest()
    assert files
    return digest(dict(files=files, job=job.config, history=job.run_history))


def _verify(directory: Path, context: dict, expected: list) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.api.project_routes import register_project_routes

    app = FastAPI()
    register_project_routes(app, lambda: None, lambda: None)
    client = TestClient(app)

    def read(ref, **params):
        response = client.get(
            f"/api/projects/{context['project_id']}/evidence", params=dict(filed_reference=ref, **params)
        )
        assert response.status_code == 200, response.text[:300]
        data = response.json()
        assert data["status"] == "linked" and not data.get("engine_error"), response.text[:300]
        assert data["filed_reference"] == ref
        return data

    midnight = START + okx.DAY
    first = read(context["day_one_reference"], end=END, cutoff=END)
    assert len(first["bars"]) == len(first["engine"]) == 1440
    assert first["bars"][-1]["time"] == midnight - 60000
    ref = context["filed_reference"]
    second = read(ref)
    assert len(second["bars"]) == len(second["engine"]) == 2880
    assert second["snapshot_id"] == expected[0]["snapshot_id"]
    run = second["run"]
    for key in ("run_id", "path_id", "freeze_id", "strategy_version"):
        assert run[key] == expected[0][key]
    assert run["study_date"] == "2026-01-03" and run["revision"] == 1
    assert run["parameters"]["parts"] == 5 and run["parameters"]["capital"] == 50000
    assert any(r["filed_reference"] == ref and r["run_id"] == run["run_id"] for r in second["references"])
    inputs = {i["purpose"]: i for i in run["inputs"]}
    assert set(inputs) == {"trade", "mark", "warmup", "funding", "book"}
    assert all(len(i["checksum"]) == 64 for i in inputs.values())
    assert inputs["trade"]["start"] == START and inputs["trade"]["end"] == END
    assert inputs["warmup"]["start"] == START - 90 * okx.DAY and inputs["warmup"]["end"] == START
    assert len(run["fills"]) == 5 and all(f["time"] <= midnight for f in run["fills"])
    assert run["fills"][0] == dict(sequence=23, time=START + 1381 * 60000, price="111.1", before="0", after="443.2943")
    assert run["positions"][-1] == dict(time=END, quantity="0")
    assert {s["snapshot_id"] for s in expected} <= {c["snapshot_id"] for c in second["choices"]}

    window = dict(start=midnight - 120000, end=midnight + 60000)
    for count, cutoff in enumerate((midnight - 1000, midnight, midnight + 60000), 1):
        view = read(ref, **window, cutoff=cutoff)
        for component in ("bars", "engine"):
            bars = view[component]
            assert len(bars) == count
            assert [r["time"] for r in bars] == [midnight - 120000, midnight - 60000, midnight][:count]
            assert [Decimal(r["close"]) for r in bars] == [101, 100, 103][:count]
            if count == 2:
                assert sum(Decimal(r["volume"]) for r in bars) == Decimal("0.17")
    body, _, _ = catalog.export("review", context["report_run_id"], context["report_version"], "markdown")
    assert body == (directory / "original.md").read_bytes()
    print(
        json.dumps(
            dict(
                project_id=context["project_id"],
                run_id=run["run_id"],
                snapshot_id=second["snapshot_id"],
                days=[1440, 2880],
                visible=[1, 2, 3],
                fills=len(run["fills"]),
                positions=len(run["positions"]),
                original_export="unchanged",
            )
        )
    )


def prepare(directory: Path, *, third: bool, verify: bool) -> None:
    if not os.getenv("VIBE_TRADING_HOME"):
        raise ValueError("Set an isolated VIBE_TRADING_HOME for the offline project")
    os.environ["VIBE_NAUTILUS_ROOT"] = str(directory / "public")
    store = EvidenceStore(*evidence_settings())
    context_file, expected_file = directory / "context.json", directory / "expected.json"
    if verify:
        context = json.loads(context_file.read_bytes())
        baseline = context.get("baseline") or _state(directory, context)
        _verify(directory, context, json.loads(expected_file.read_bytes()))
        assert baseline == _state(directory, context)
        return
    if not context_file.exists():
        context = _file_reviews(directory)
        context["baseline"] = _state(directory, context)
        context_file.write_text(json.dumps(context))
    context = json.loads(context_file.read_bytes())
    if third:
        expected = json.loads(expected_file.read_bytes())
    else:
        expected = [_btc(store, directory, context)]
    expected.append(_alternative(store, context["project_id"], third))
    body, _, _ = catalog.export("review", context["report_run_id"], context["report_version"], "markdown")
    assert body == (directory / "original.md").read_bytes()
    assert default_store().get(context["job_id"]).paused
    expected_file.write_text(json.dumps(expected))
    print(json.dumps(context))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--third", action="store_true")
    options.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    prepare(args.directory.resolve(), third=args.third, verify=args.verify)
