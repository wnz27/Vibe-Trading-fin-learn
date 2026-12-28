"""Exercise approval, interrupted publication and exact-run reads independently of the UI."""

import json
from copy import deepcopy
from pathlib import Path

import pytest

from src.config.evidence import evidence_settings, v2_paths
from src.evidence.store import EvidenceStore
from src.experiments import execution, service
from src.nautilus_daily.contract import Invalid, digest
from src.projects.shared import get_store

from . import experiment_market
from .test_experiment_api import QUESTION


def test_archived_project_cannot_be_reopened_or_read_from_cached_handle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.delenv("VIBE_EVIDENCE_DSN", raising=False)
    projects = get_store()
    project = projects.create_project("Draft").project_id
    draft = service.create(project, question=QUESTION)
    experiment = service.Experiment(project, draft["experiment_id"])
    with pytest.raises(KeyError):
        experiment.detail(run_id="missing")
    with pytest.raises(Invalid):
        experiment.discard(1, "0" * 64)
    assert experiment.detail()["status"] == "draft"
    projects.update_project(project, status="archived", source="user")
    with pytest.raises(Invalid):
        experiment.detail()
    with pytest.raises(KeyError):
        service.Experiment(project, draft["experiment_id"])


@pytest.fixture
def prepared(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[service.Experiment, dict]:
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    if not (evidence_settings()[1] and v2_paths()[0]):
        pytest.skip("requires PostgreSQL and independent v2")
    pid = get_store().create_project("Offline").project_id
    store = EvidenceStore(*evidence_settings())
    ids = [experiment_market.publish(store, pid, base) for base in ("BTC", "ETH")]
    draft = service.create(pid, question=QUESTION, snapshots=ids)
    return service.Experiment(pid, draft["experiment_id"]), dict(revision=1, fingerprint=draft["fingerprint"])


def test_plan_and_approval_must_identify_the_exact_revision(prepared: tuple[service.Experiment, dict]) -> None:
    experiment, choice = prepared
    file = experiment.root / "1.json"
    draft = json.loads(file.read_bytes())
    for key in ("revision", "experiment_id", "fingerprint"):
        file.write_text(json.dumps(draft | {key: "other"}))
        with pytest.raises(Invalid):
            experiment.detail()
    file.write_text(json.dumps(draft | {"plan_revision": "stale"}))
    with pytest.raises(Invalid):
        experiment.confirm(**choice)
    file.write_text(json.dumps(draft))
    experiment.confirm(**choice)
    state = json.loads(file.read_bytes())
    for key in ("project_id", "experiment_id", "revision", "owner", "scope", "fingerprint"):
        approval = state["approval"] | {key: "other"}
        file.write_text(json.dumps(state | {"approval": approval, "freeze_id": digest(approval)}))
        with pytest.raises(Invalid, match="批准凭据"):
            experiment.detail()


def _change_link(experiment: service.Experiment, patch: pytest.MonkeyPatch, key: str, field: str) -> None:
    wrong = deepcopy(experiment.store.get(experiment.project, key))
    wrong["links"][field] = "failed" if field == "status" else "changed"
    original = experiment.store.find

    def find(pid, **options):
        if options.get("key") == key or options.get("kind") == "experiment":
            return [wrong]
        return original(pid, **options)

    patch.setattr(experiment.store, "find", find)


def test_restoring_a_mismatched_receipt_never_saves_it(
    prepared: tuple[service.Experiment, dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    experiment, choice = prepared
    run = experiment.confirm(**choice)
    file = experiment.root / "1.json"
    interrupted = json.loads(file.read_bytes())
    key = interrupted["runs"][0].pop("receipt")
    interrupted["status"] = interrupted["runs"][0]["status"] = "incomplete"
    file.write_text(json.dumps(interrupted))
    for field in ("status", "revision", "version", "report_hash", "original_run_id"):
        with monkeypatch.context() as patch:
            _change_link(experiment, patch, key, field)
            with pytest.raises(Invalid):
                experiment.apply_run_action("restore", **choice, run_id=run["run_id"])
        assert json.loads(file.read_bytes()) == interrupted
    assert experiment.apply_run_action("restore", **choice, run_id=run["run_id"])["status"] == "complete"


def test_report_cannot_be_replaced_with_another_valid_project_revision(
    prepared: tuple[service.Experiment, dict],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    experiment, choice = prepared
    run = experiment.confirm(**choice)
    other, _ = get_store().save_note(
        project_id=experiment.project,
        source="user",
        subject="Review",
        content="Different report",
        data_as_of="2026-01-01",
    )
    original = experiment.store.get

    def replace_note(project, key):
        data = original(project, key)
        if data["kind"] == "experiment":
            data = deepcopy(data)
            data["links"].update(report_revision=other.revision_id, report_hash=other.identity_hash)
        return data

    monkeypatch.setattr(experiment.store, "get", replace_note)
    with pytest.raises(Invalid):
        experiment.detail(run_id=run["run_id"])


def test_latest_run_first_and_last_events_and_exact_bars(
    prepared: tuple[service.Experiment, dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    experiment, choice = prepared
    first = experiment.confirm(**choice)
    selected = dict(choice, run_id=first["run_id"])
    assert experiment.detail()["run_id"] == first["run_id"]
    instrument = first["paths"]["BTC-A"]["instrument"]
    assert experiment.bars(first["run_id"], instrument)["bars"]
    with pytest.raises(Invalid):
        experiment.bars(first["run_id"], "unknown")
    with pytest.raises(Invalid):
        experiment.apply_run_action("restore", revision=1, fingerprint="0" * 64, run_id=first["run_id"])
    repeated = experiment.apply_run_action("reproduce", **selected)
    assert repeated["status"] == "complete" and repeated["run_id"] != first["run_id"]
    assert experiment.detail()["run_id"] == repeated["run_id"]
    assert experiment.confirm(**choice)["run_id"] == first["run_id"]
    assert [r["run_id"] for r in experiment.listing()["experiments"]] == [repeated["run_id"], first["run_id"]]
    path = first["paths"]["BTC-A"]
    for seq in (1, len(path["events"])):
        updated = experiment.apply_run_action("notes", **selected, path_id="BTC-A", sequence=seq, text="Review")
        assert updated["notes"][-1]["sequence"] == seq
    with pytest.raises(KeyError):
        experiment.bars("unknown", path["instrument"])
    (experiment.root / first["run_id"] / "BTC-A" / "receipt.json").unlink()
    with pytest.raises(Invalid, match=f"BTC-A · {first['run_id']} 原始账本或结束凭据损坏"):
        experiment.apply_run_action("reproduce", **selected)
    assert experiment.detail()["run_id"] == repeated["run_id"]
    for failure in (dict(gaps=["missing"]), dict(gaps=[], engine_error="mismatch")):
        monkeypatch.setattr(experiment.store, "read_market", lambda *args: failure)
        with pytest.raises(Invalid):
            experiment.bars(first["run_id"], path["instrument"])


def test_failed_arm_retains_only_verified_paths_and_never_reproduces(
    prepared: tuple[service.Experiment, dict],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    experiment, choice = prepared
    execute = execution.run_path

    def partial(store, project, state, market, arm, directory):
        if directory.name == "ETH-B":
            raise OSError("private path")
        if arm == "B":
            raise Invalid("missing book")
        return execute(store, project, state, market, arm, directory)

    monkeypatch.setattr(execution, "run_path", partial)
    report = experiment.confirm(**choice)
    assert report["status"] == "incomplete" and not report["comparisons"]
    assert set(report["paths"]) == {"BTC-A", "ETH-A"}
    assert report["progress"]["BTC-B"] == "missing book"
    assert report["progress"]["ETH-B"] == "独立回放或回执校验失败"
    with pytest.raises(Invalid, match="完整归档"):
        experiment.apply_run_action("reproduce", **choice, run_id=report["run_id"])

    # A verified path without events has no first or last event to annotate.
    empty = {**report["paths"], "BTC-A": dict(report["paths"]["BTC-A"], events=[])}
    no_events = {"paths": empty, "comparisons": {}, "strategy": report["strategy"]}
    monkeypatch.setattr(experiment.store, "records", lambda _: [no_events])
    with pytest.raises(Invalid, match="原始事件"):
        experiment.apply_run_action(
            "notes", **choice, run_id=report["run_id"], path_id="BTC-A", sequence=0, text="Review"
        )


def test_interrupted_run_restores_only_intact_paths_and_reports_comparison_failure(
    prepared: tuple[service.Experiment, dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    experiment, choice = prepared
    execute = execution.run_path

    def interrupt(store, project, state, market, arm, directory):
        if directory.name == "ETH-B":
            raise KeyboardInterrupt
        return execute(store, project, state, market, arm, directory)

    def mismatch(a, b):
        raise Invalid("两组候选信号不同")

    monkeypatch.setattr(execution, "run_path", interrupt)
    with pytest.raises(KeyboardInterrupt):
        experiment.confirm(**choice)
    run_id = experiment.detail()["run_id"]
    (experiment.root / run_id / "ETH-A" / "receipt.json").unlink()
    monkeypatch.setattr(service.metrics, "compare", mismatch)
    restored = experiment.apply_run_action("restore", **choice, run_id=run_id)
    assert restored["status"] == "incomplete" and not restored["comparisons"]
    assert set(restored["paths"]) == {"BTC-A", "BTC-B"}
    assert restored["progress"]["BTC"] == "两组候选信号不同"
    assert restored["progress"]["ETH-A"] == "路径结束凭据或账本损坏"
    assert restored["progress"]["ETH-B"] == "执行中断，缺少已核验回执"


def test_publication_must_be_bound_to_the_selected_run_before_read_or_restore(
    prepared: tuple[service.Experiment, dict],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    experiment, choice = prepared
    run = experiment.confirm(**choice)
    file = experiment.root / "1.json"
    state = json.loads(file.read_bytes())
    key = state["runs"][0].pop("receipt")
    for field in ("version", "status", "run_id", "experiment_id", "fingerprint", "report_hash", "report_revision"):
        with monkeypatch.context() as patch:
            _change_link(experiment, patch, key, field)
            with pytest.raises(Invalid):
                experiment.detail()
    state["runs"][0]["status"] = state["status"] = "incomplete"
    file.write_text(json.dumps(state))
    with pytest.raises(Invalid, match="完整归档"):
        experiment.apply_run_action("reproduce", **choice, run_id=run["run_id"])
    for field in ("freeze_id", "experiment_id", "fingerprint"):
        with monkeypatch.context() as patch:
            _change_link(experiment, patch, key, field)
            with pytest.raises(Invalid):
                experiment.apply_run_action("restore", **choice, run_id=run["run_id"])
        assert json.loads(file.read_bytes()) == state


def test_authorized_market_with_gaps_remains_readable_as_a_draft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.delenv("VIBE_EVIDENCE_DSN", raising=False)
    pid = get_store().create_project("Gap").project_id
    rules = {"id": "BTC-USDT-SWAP.OKX"}
    start, end = experiment_market.BEGIN, experiment_market.END
    item = dict(purpose="funding", start=start, end=end + 1, checksum="0" * 64, snapshot_id="a" * 64)
    market = dict(instrument=rules["id"], rules=rules, start=start, end=end, inputs=[item], gaps=["funding missing"])
    data = dict(
        kind="funding",
        id=item["snapshot_id"],
        identity=dict(series=dict(start=start, end=end + 1), instrument=rules, checksum=item["checksum"]),
    )
    monkeypatch.setattr(service.inputs, "select", lambda *_: [market])
    monkeypatch.setattr(EvidenceStore, "get", lambda *_: data)
    monkeypatch.setattr(EvidenceStore, "records", lambda *_: [])
    draft = service.create(pid, question=QUESTION)
    assert draft["status"] == "draft" and draft["plan"]["markets"][0]["gaps"] == ["funding missing"]
