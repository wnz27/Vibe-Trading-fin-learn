"""Audit the isolated P4 browser run, using native ledgers as the source of truth."""

import csv
import gzip
import hashlib
import json
import os
import sys
from collections import Counter, defaultdict
from decimal import Decimal as D, localcontext
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.project_routes import register_project_routes
from src.config.evidence import evidence_settings
from src.evidence.store import EvidenceStore
from src.nautilus_daily.contract import digest
from src.projects.shared import get_store
from tests.evidence_acceptance import _state

MINUTE = 60_000
DAY = 1440 * MINUTE
NS = 1_000_000
SCENARIOS = ("original", "volume_low", "volume_high", "fees", "slippage", "combined")


def _read(path: Path):
    return json.loads(path.read_bytes())


def _points(folder: Path) -> list[dict]:
    with gzip.open(folder / "wealth.csv.gz", "rt") as source:
        return list(csv.DictReader(source))


def _prefix(folder: Path, cutoff: int, events: list[dict], points: list[dict]) -> None:
    partial = folder / "prefix"
    earlier = list(map(json.loads, (partial / "events.jsonl").read_text().splitlines()))
    assert earlier == [event for event in events if event["ts"] <= cutoff * NS]
    assert _points(partial) == [point for point in points if int(point["ts"]) <= cutoff * NS]
    before, after = _read(folder / "checkpoint.json"), _read(partial / "terminal.json")
    for key in ("mark", "average", "net", "cash"):
        assert D(before.pop(key)) == D(after.pop(key))
    assert before == after


def _native(folder: Path, proof: dict, start: int, marks: list, published: dict) -> dict:
    """Rebuild long-only synthetic wealth from executions, daily flows and the independent mark series."""
    events = list(map(json.loads, (folder / "events.jsonl").read_text().splitlines()))
    points = _points(folder)
    assert len(points) == len(marks) == 1440
    if proof["cutoff"] is not None:
        _prefix(folder, proof["cutoff"], events, points)
    stats = _read(folder / "metrics.json")["development"]
    terminal = _read(folder / "terminal.json")
    assert not terminal["halted"] and not terminal["pending"] and not D(terminal["net"])
    assert not D(stats["difference"])
    params = proof["parameters"]
    capital = D(params["capital"])
    cash = peak = capital
    fees = entry_fees = funding = position = worst = D(0)
    peak_time = start
    maximum_at = trough_time = longest = 0
    recovery_time = None
    closed = 0
    submits: Counter = Counter()
    timeline = defaultdict(list)
    for index, event in enumerate(events):
        assert event["sequence"] == index and start * NS <= event["ts"] <= (start + DAY) * NS
        if event["kind"] == "submit" and event["role"].startswith("entry"):
            submits[event["group"]] += 1
        if event["kind"] in ("fill", "funding") and event["ts"] > start * NS:
            assert event["ts"] % (MINUTE * NS) == 0
            timeline[event["ts"]].append(event)
    assert submits == {(start + hour * 60 * MINUTE) * NS: 3 if proof["arm"] == "A" else 1 for hour in (5, 19)}
    for i, (point, mark) in enumerate(zip(points, marks, strict=True), 1):
        ts = start + i * MINUTE
        assert int(point["ts"]) == ts * NS
        for event in timeline[ts * NS]:
            if event["kind"] == "funding":
                amount = -position * mark * D(event["rate"])
                assert D(event["amount"]) == amount and D(event["net"]) == position
                funding += amount
                cash += amount
                continue
            quantity, price = D(event["qty"]), D(event["price"])
            fee = quantity * price * D(params[event["liquidity"].lower()])
            assert D(event["fee"]) == fee
            fees += fee
            if event["role"].startswith("entry"):
                assert event["ts"] - event["group"] == 2 * MINUTE * NS
                if proof["arm"] == "B":
                    assert price == (D("101.1") if D(params["impact"]) else D("101"))
                entry_fees += fee
            else:
                quantity = -quantity
            position += quantity
            assert position == D(event["net"])
            closed += int(not position)
            cash -= quantity * price + fee
        wealth = cash + position * mark
        assert D(point["account"]) + D(point["reserve"]) + D(point["withdrawn"]) == wealth == D(point["wealth"])
        if wealth >= peak:
            if ts - peak_time > MINUTE:
                longest = max(longest, (ts - peak_time) // MINUTE)
            if trough_time and recovery_time is None:
                recovery_time = ts
            peak, peak_time = wealth, ts
        depth = (peak - wealth) * 100 / peak
        if depth > worst:
            worst, maximum_at, trough_time = depth, peak_time, ts
            recovery_time = None
    assert closed == stats["closed"] == published["closed"] == 2
    assert fees == D(stats["maker"]) + D(stats["taker"])
    assert entry_fees == D(published["fees"]) and funding == D(published["funding"])
    assert cash == D(published["closing"]) and worst == D(published["max_drawdown_pct"])
    assert (maximum_at, trough_time) == (published["deepest"]["peak_time"], published["deepest"]["trough_time"])
    assert recovery_time == published["deepest"]["recovery_time"]
    if proof["arm"] == "A":
        assert peak == cash and longest == published["slowest"]["minutes"] <= 3
    net = (cash - capital) * 100 / capital
    assert net == D(published["return_pct"])
    return dict(
        wealth=cash,
        fees=fees,
        return_pct=net,
        drawdown_pct=worst,
        peak_time=maximum_at,
        trough_time=trough_time,
        recovery_time=recovery_time,
    )


def _market(store: EvidenceStore, pid: str, run: dict, market: dict) -> tuple[dict, dict, dict]:
    """Read exact sealed snapshots, verify isolation and reverse lookup through PostgreSQL."""
    private = EvidenceStore(store.root / "sealed", store.dsn)
    inputs = {item["purpose"]: item for item in market["inputs"]}
    assert set(inputs) == {"trade", "warmup", "funding", "book", "mark"} and not market["gaps"]
    prices = {}
    for name, item in inputs.items():
        key = item["snapshot_id"]
        assert not store.find(pid, key=key)
        (publication,) = store.find(pid, kind="validation", link={"snapshots": [key]})
        assert publication["id"] == run["receipt"]
        assert all(
            publication["links"][k] == run[k]
            for k in ("validation_id", "revision", "stage", "run_id", "report_revision")
        )
        data = private.get(pid, key)
        assert data["identity"]["instrument"] == market["rules"]
        if name in ("book", "funding"):
            assert digest({"rows": private.records(data)}) == item["checksum"]
        else:
            series = private.read_market(pid, key, item["start"], item["end"], item["end"])
            assert not series["gaps"] and not series.get("engine_error")
            assert data["metadata"]["checksum"] == item["checksum"]
            prices[name] = [D(bar["close"]) for bar in series["bars"]]
    assert len(prices["trade"]) == len(prices["mark"]) == 1440 and len(prices["warmup"]) == 90 * 24
    snapshots = {k: v["snapshot_id"] for k, v in inputs.items()}
    checksums = {k: v["checksum"] for k, v in inputs.items()}
    return snapshots, checksums, prices


def _path(folder: Path, run: dict, row: dict, source: dict, market: tuple, side: str) -> dict:
    window, scenario, path_id = row["window"], row["scenario"], row["base"] + "-" + side
    relative = "/".join((window, scenario, path_id))
    path = folder / relative
    proof = _read(path / "receipt.json")
    assert digest(proof) == run["seals"][relative]
    assert proof["arm"] == side and proof["versions"] == source["runtime"]
    assert proof["binding"] == dict(
        path_id=path_id,
        run_id=run["run_id"],
        freeze_id=run["fingerprint"],
        stage=run["stage"],
        window=window,
        scenario=scenario,
        registration=run["registration"],
    )
    snapshots, checksums, prices = market
    assert proof["snapshots"] == snapshots and proof["received"] == checksums
    assert proof["cutoff"] == (
        row["start"] + 303 * MINUTE if scenario == "original" and run["stage"] == "rolling" else None
    )
    assert proof["files"] == {
        str(f.relative_to(path)): hashlib.sha256(f.read_bytes()).hexdigest()
        for f in path.rglob("*")
        if f.is_file() and f.name != "receipt.json"
    }
    token = digest({k: v for k, v in proof.items() if k != "files"})
    assert path.with_suffix(".permit").read_text() == path.with_suffix(".started").read_text() == token
    params = source["parameters"].copy()
    if scenario.startswith("volume_"):
        params["volume"] = "1.8" if scenario == "volume_low" else "2.2"
    if scenario in ("fees", "combined"):
        params.update(maker="0.00024", taker="0.0005")
    if scenario in ("slippage", "combined"):
        params.update(impact="0.0002")
    assert proof["parameters"] == params, (scenario, proof["parameters"], params)
    result = _read(path / "result.json")
    assert result["prefix"] is None
    assert list(map(D, result["observation"])) == prices["warmup"][23::24]
    return _native(path, proof, row["start"], prices["mark"], row[side])


def _stage(store: EvidenceStore, state: dict, stage: str, entry: dict) -> dict:
    run = state["runs"][stage]
    pid = state["project_id"]
    folder = store.root / "validations" / pid / state["validation_id"] / run["run_id"]
    approval = state["approval" if stage == "rolling" else "final_approval"]
    assert (
        entry["approval"] == approval
        and approval["owner"] == "user"
        and approval["fingerprint"] == state["fingerprint"]
    )
    assert run["registration"] == digest(dict(entry, access=[]))
    assert all(run[k] == v for k, v in entry.items())
    assert run["roster"] == ["BTC", "ETH"] and run["stage"] == stage
    assert run["windows"] == (state["windows"] if stage == "rolling" else [state["holdout"]])
    scenarios = SCENARIOS if stage == "rolling" else ("original",)
    expected = {
        f"{w['id']}/{s}/{b}-{arm}" for w in run["windows"] for s in scenarios for b in run["roster"] for arm in "AB"
    }
    assert expected == {str(p.with_suffix("").relative_to(folder)) for p in folder.rglob("*.started")}
    assert expected == set(run["seals"]) == {str(p.parent.relative_to(folder)) for p in folder.rglob("receipt.json")}
    assert len(expected) == (72 if stage == "rolling" else 4)
    assert len(list(folder.rglob("checkpoint.json"))) == (12 if stage == "rolling" else 0)
    assert len(state[stage]["rows"]) * 2 == len(expected)
    rows = {(r["window"], r["base"], r["scenario"]): r for r in state[stage]["rows"]}
    private = EvidenceStore(store.root / "sealed", store.dsn)
    (publication,) = store.records(store.get(pid, run["receipt"]))
    assert "p4_" + digest(publication) == run["report_revision"]
    assert publication["review"] == state[stage] and publication["seals"] == run["seals"]
    assert publication["criteria"] == state["criteria"] and not publication["difference"]
    if stage == "final":
        assert publication["screening"] == state["runs"]["rolling"]["receipt"]
    summary = []
    assert approval["approved_at"] <= run["registered_at"]
    previous = run["registered_at"]
    for index, (window, access) in enumerate(zip(run["windows"], run["access"], strict=True)):
        assert previous <= access["opened_at"] and access["window"] == window["id"]
        previous = access["opened_at"]
        assert access["warmup"] == dict(start=window["start"] - 90 * DAY, end=window["start"])
        header = private.get(pid, window["id"])["links"]
        assert digest(header) == window["fingerprint"]
        for base in run["roster"]:
            market = _market(store, pid, run, header["markets"][base])
            history = market[2]["warmup"]
            change = (history[-1] / history[-25] - 1) * 100
            regime = "up" if change >= 2 else "down" if change <= -2 else "flat"
            if stage == "rolling":
                assert regime == ("up", "down", "flat")[index]
            for scenario in scenarios:
                row = rows[window["id"], base, scenario]
                assert row["pairs"] == 2 and row["regime"] == (regime if stage == "rolling" else None)
                assert row["start"] == window["start"] and row["end"] == window["end"]
                a, b = (_path(folder, run, row, state["source"], market, arm) for arm in "AB")
                excess = a["return_pct"] - b["return_pct"]
                assert excess == D(row["excess_pp"])
                breach = a["drawdown_pct"] > D("0.4")
                assert breach == (stage == "final" and base == "ETH")
                assert row["verdict"] == ("fail" if breach else "pass")
                if scenario == "original":
                    original = a
                    assert a["return_pct"] >= 0 and excess >= D("0.5")
                    summary.append(
                        dict(window=window["id"], base=base, regime=row["regime"], A=a, B=b, excess_pp=excess)
                    )
                else:
                    assert original["return_pct"] - a["return_pct"] == D(row["drop_pp"]) <= 2
    return dict(
        run_id=run["run_id"],
        registration=run["registration"],
        approval=approval,
        registered_at=run["registered_at"],
        access=run["access"],
        receipt=run["receipt"],
        report_revision=run["report_revision"],
        paths=len(expected),
        seals=run["seals"],
        original=summary,
    )


def _admission(state: dict) -> dict:
    app = FastAPI()
    register_project_routes(app, lambda: None, lambda: None)
    client = TestClient(app)
    url = f"/api/projects/{state['project_id']}/validations/{state['validation_id']}/check"
    identities = state["identities"]
    versions = {
        "BTC-A": identities["BTC"],
        "ETH-A": identities["ETH"],
        "BTC-B": dict(identities["BTC"], path_id="BTC-B"),
        "modified": dict(identities["BTC"], parameters_hash="0" * 64),
    }
    results = {}
    for name, identity in versions.items():
        body = dict(revision=state["revision"], receipt=state["receipt"], **identity)
        response = client.post(url, json=body)
        assert response.status_code == 200, response.text[:200]
        record = results[name] = response.json()
        assert record["allowed"] == (name == "BTC-A") and record["reason"], record
        assert record["report_revision"] == state["report_revision"]
    return results


def verify(work: Path) -> dict:
    """Run after the browser workflow. Never initialize a database or execute a strategy."""
    store = EvidenceStore(*evidence_settings())
    assert store.root == work / "home" / "evidence"
    assert Path(os.environ["NAUTILUS_PATH"]).resolve() == work / "nautilus"
    assert Path(dict(arg.split("=", 1) for arg in store.dsn.split())["host"]).resolve() == work
    context, browser, plan = (_read(work / name) for name in ("context.json", "browser.json", "p4.json"))
    pid = context["project_id"]
    revisions = [_read(p) for p in (store.root / "validations" / pid).glob("val_*/[0-9]*.json")]
    (record,) = [r for r in revisions if r["state"]["status"] == "complete"]
    state = record["state"]
    assert digest(state) == record["seal"] and state["project_id"] == pid
    assert all(state[k] == v for k, v in plan.items())
    source = state["source"]
    assert source["run_id"] == browser["run_id"] and source["experiment_id"] == browser["experiment_id"]
    assert source["revision"] == int(browser["revision"]) and source["reproduced"]
    note = get_store().get_revision(source["report_revision"])
    assert note and note.verification_status == "unverified"
    assert state["rolling"]["verdicts"] == {"BTC": "pass", "ETH": "pass"}
    assert state["final"]["verdicts"] == state["verdicts"] == {"BTC": "pass", "ETH": "fail"}
    registry = work / "nautilus" / "runs" / "perp" / "validations.json"
    before = _read(registry)
    entries = before["entries"]
    assert digest(entries) == before["seal"] and set(entries) == {run["run_id"] for run in state["runs"].values()}
    assert state["runs"]["rolling"]["access"][-1]["opened_at"] <= state["final_approval"]["approved_at"]
    assert (
        state["final_approval"]["roster"] == ["BTC", "ETH"] and state["final_approval"]["lock_id"] == state["lock_id"]
    )
    with localcontext() as ctx:
        ctx.prec = 96
        stages = {
            stage: _stage(store, state, stage, entries[state["runs"][stage]["run_id"]])
            for stage in ("rolling", "final")
        }
    results = _admission(state)
    assert before == _read(registry)
    assert context["baseline"] == _state(work, context)
    assert get_store().filed_revision(context["filed_reference"])[0].content == (work / "original.md").read_text()
    return dict(
        project_id=pid,
        validation_id=state["validation_id"],
        revision=state["revision"],
        fingerprint=state["fingerprint"],
        source=source["report_revision"],
        **stages,
        verdicts=state["verdicts"],
        prefixes=12,
        minutes_per_path=1440,
        admission=results,
        original_review="unchanged",
    )


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run without -O so audit assertions are active.")
    print(json.dumps(verify(Path(sys.argv[1]).resolve()), ensure_ascii=False, default=str))
