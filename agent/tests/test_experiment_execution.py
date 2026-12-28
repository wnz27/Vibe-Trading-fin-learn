"""Validate the independent engine boundary and the files it leaves behind."""

import hashlib
import json
import sys
from pathlib import Path

import pytest

from src.evidence.store import EvidenceStore
from src.experiments import execution, v2_template
from src.nautilus_daily.contract import Invalid, digest

from .test_experiment_metrics import _path


def test_failed_runner_cannot_publish_versions_or_echo_private_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(execution, "HERE", tmp_path)
    monkeypatch.setenv("VIBE_EVIDENCE_V2_PYTHON", sys.executable)
    monkeypatch.setenv("VIBE_EVIDENCE_V2_ROOT", str(tmp_path))
    runner = tmp_path / "v2_runner.py"
    runner.write_text("print('{}')\nraise SystemExit(4)")
    with pytest.raises(Invalid, match="未完成"):
        execution.versions()
    runner.write_text('print(\'{"error":"/private/local"}\')')
    with pytest.raises(Invalid, match="拒绝执行"):
        execution.versions()
    runner.write_text('print(\'{"error":"行情数据缺失"}\')')
    with pytest.raises(Invalid, match="^行情数据缺失$"):
        execution.versions()
    monkeypatch.setenv("VIBE_EVIDENCE_V2_ROOT", ".")
    with pytest.raises(Invalid, match="缺少独立"):
        execution.versions()


def _runtime() -> dict:
    return dict(
        engine="2.0",
        git="abc",
        sources="v2",
        lock="locked",
        runtime="3.13",
        native="build",
        adapter="okx",
        **{
            key: hashlib.sha256((execution.HERE / f"v2_{key}.py").read_bytes()).hexdigest()
            for key in ("template", "strategy", "runner")
        },
    )


def test_frozen_versions_rules_defaults_and_sources_cannot_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _runtime()
    monkeypatch.setattr(execution, "_call", lambda _: runtime)
    for value in (dict(_runtime(), engine="1.2"), dict(_runtime(), native="/tmp/native")):
        runtime = value
        with pytest.raises(Invalid, match="非预期"):
            execution.versions()
    runtime = _runtime()
    plan = dict(
        versions=execution.versions(),
        rules=v2_template.RULES,
        defaults=v2_template.DEFAULTS,
        parameters=v2_template.DEFAULTS,
        markets=[],
    )
    store = EvidenceStore(tmp_path, "")
    execution.validate(store, "project", plan)
    for field in ("versions", "rules", "defaults"):
        with pytest.raises(Invalid, match="新修订"):
            execution.validate(store, "project", plan | {field: {}})
    frozen = tmp_path / "strategy"
    execution.strategy(frozen, plan, generate=True)
    (frozen / "v2_strategy.py").write_text("# changed")
    with pytest.raises(Invalid, match="原版 strategy"):
        execution.strategy(frozen, plan, generate=False)


def test_missing_funding_prevents_approval_and_path_execution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = EvidenceStore(tmp_path, "")
    rules = {"id": "BTC-USDT-SWAP.OKX"}
    item = dict(purpose="funding", start=0, end=1, checksum="a" * 64, snapshot_id="b" * 64)
    market = dict(instrument=rules["id"], rules=rules, inputs=[item], gaps=[])
    data = dict(
        kind="funding",
        id=item["snapshot_id"],
        identity=dict(series=dict(start=0, end=1), instrument=rules, checksum=item["checksum"]),
    )
    monkeypatch.setattr(store, "get", lambda *_: data)
    monkeypatch.setattr(store, "records", lambda _: [])
    monkeypatch.setattr(execution, "_call", lambda _: _runtime())
    plan = dict(
        versions=execution.versions(),
        rules=v2_template.RULES,
        defaults=v2_template.DEFAULTS,
        parameters=v2_template.DEFAULTS,
        markets=[market],
    )
    with pytest.raises(Invalid, match="funding"):
        execution.validate(store, "project", plan)
    with pytest.raises(Invalid, match="funding"):
        execution.run_path(
            store, "project", dict(plan=plan, freeze_id="freeze"), market, "A", tmp_path / "run" / "BTC-A"
        )


def test_ledger_receipt_binds_each_path_to_its_approved_inputs(tmp_path: Path) -> None:
    directory = tmp_path / "run" / "BTC-A"
    directory.mkdir(parents=True)
    path = _path("A")
    market = {k: path[k] for k in ("instrument", "start", "end")}
    market["inputs"] = [dict(purpose=k, checksum=v) for k, v in path["received"].items()]
    runtime = _runtime()
    plan = dict(versions={"runtime": runtime}, parameters=v2_template.DEFAULTS)
    state = dict(freeze_id="freeze", plan=plan)
    files = {}
    for name in ("events.jsonl", "wealth.csv.gz", "terminal.json", "metrics.json"):
        (directory / name).write_bytes(name.encode())
        files[name] = hashlib.sha256(name.encode()).hexdigest()
    (directory / "result.json").write_text(json.dumps(path))
    receipt = dict(
        binding=dict(run_id="run", path_id="BTC-A", freeze_id="freeze"),
        files=files,
        arm="A",
        versions=runtime,
        parameters=plan["parameters"],
        received=path["received"],
        result=digest(path),
    )
    proof = directory / "receipt.json"
    proof.write_text(json.dumps(receipt))
    assert execution.path_result(directory, state, market, "A") == (path, digest(receipt))
    with pytest.raises(Invalid, match="回执"):
        execution.path_result(directory, state, market, "A", seal="wrong")
    for field in ("binding", "arm", "versions", "parameters", "received", "result"):
        proof.write_text(json.dumps(receipt | {field: None}))
        with pytest.raises(Invalid, match="回执"):
            execution.path_result(directory, state, market, "A")
    proof.write_text(json.dumps(receipt))
    for field in ("instrument", "start", "end", "inputs"):
        with pytest.raises(Invalid, match="回执"):
            execution.path_result(directory, state, market | {field: []}, "A")


def test_relinked_native_order_reports_one_based_ordinals(tmp_path: Path) -> None:
    for folder_name, second in (("before", "second"), ("after", "first")):
        folder = tmp_path / folder_name / "BTC-A"
        folder.mkdir(parents=True)
        rows = [dict(ts=i * 1_000_000, kind="OrderSubmitted", order=key) for i, key in enumerate(("first", second), 1)]
        (folder / "events.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
        (folder / "terminal.json").write_text('{"pending":{}}')
    run = dict(paths={"BTC-A": dict(events=[], minutes=[], closing={}, start=0, end=3)}, comparisons={})
    diff = execution.compare_archives(tmp_path / "before", tmp_path / "after", run, run)
    assert diff and (diff["field"], diff["original"], diff["replay"]) == ("order", 2, 1)
