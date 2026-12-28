"""Owner decisions at the project boundary, with real P3 and sealed P2 archives."""

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.project_routes import register_project_routes
from src.config.evidence import evidence_settings, v2_paths
from src.evidence.store import EvidenceStore
from src.projects.shared import get_store
from src.validations.vault import Vault
from . import experiment_market, validation_market
from .validation_acceptance import CRITERIA

Study = tuple[TestClient, str, dict, Vault]


@pytest.fixture
def study(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Study:
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setenv("NAUTILUS_PATH", str(tmp_path / "executor"))
    if not (evidence_settings()[1] and v2_paths()[0]):
        pytest.skip("requires PostgreSQL and independent v2")
    app = FastAPI()
    register_project_routes(app, lambda: None, lambda: None)
    client = TestClient(app)
    pid = get_store().create_project("P4").project_id
    url = f"/api/projects/{pid}"
    store = EvidenceStore(*evidence_settings())
    snapshots = [experiment_market.publish(store, pid, base) for base in ("BTC", "ETH")]
    draft = client.post(url + "/experiments", json=dict(question="三档挂单手续费更低？", snapshots=snapshots)).json()
    path = url + "/experiments/" + draft["experiment_id"]
    result = client.post(
        path + "/confirm", json=dict(revision=1, fingerprint=draft["fingerprint"], confirm=True)
    ).json()
    assert result["status"] == "complete", result.get("progress")
    source = {k: result[k] for k in ("experiment_id", "revision", "run_id", "report_revision")}
    return client, url + "/validations", source, Vault(store, pid)


def test_only_exact_intact_unverified_p3_can_initiate_and_owner_approves(study: Study) -> None:
    client, url, source, vault = study
    assert client.post(url, json=dict(source, report_revision="wrong")).status_code == 409
    draft = client.post(url, json=source).json()
    assert draft["source"]["results"]["BTC"]["pairs"] == 1
    assert draft["status"] == "draft" and draft["issues"] and not draft["qualifications"]
    assert get_store().get_revision(source["report_revision"]).verification_status == "unverified"
    path = url + "/" + draft["validation_id"]
    selection = dict(revision=1, fingerprint=draft["fingerprint"])
    approval = dict(selection, confirm=True)
    assert client.post(path + "/confirm", json=dict(approval, source="model")).status_code == 422
    assert client.post(path + "/confirm", json=dict(approval, confirm=1)).status_code == 422
    assert client.post(path + "/confirm", json=approval).status_code == 409
    ledger = (
        vault.public.root
        / "experiments"
        / vault.project
        / source["experiment_id"]
        / source["run_id"]
        / "ETH-A"
        / "events.jsonl"
    )
    ledger.write_text("[]")
    blocked = client.post(url, json=source)
    assert blocked.status_code == 409 and "账本" in blocked.text


def prepare(study: Study) -> tuple[str, dict]:
    client, url, source, vault = study
    draft = client.post(url, json=source).json()
    path = url + "/" + draft["validation_id"]
    choices = []
    for window in range(1, 5):
        keys = [validation_market.publish(vault.store, vault.project, b, window) for b in ("BTC", "ETH")]
        choices.append(vault.seal(keys, origin="隔离合成")["id"])
    edit = dict(
        revision=1,
        fingerprint=draft["fingerprint"],
        reason="固定规则",
        criteria=CRITERIA,
        windows=choices[:3],
        holdout=choices[-1],
    )
    return path, edit


def test_scoring_starts_only_after_the_last_tuning_day() -> None:
    from datetime import date

    from src.experiments.v2_template import DEFAULTS
    from src.nautilus_daily.okx import DAY
    from src.validations.planning import issues

    def window(day: str) -> dict:
        start = (date.fromisoformat(day) - date(1970, 1, 1)).days * DAY
        return dict(start=start, end=start + DAY)

    source = dict(development_end="2026-05-31", parameters=DEFAULTS)
    rules = dict(CRITERIA, development_end="2026-06-30", basis="六月底调参")
    for day in ("2026-04-01", "2026-06-30", "2026-07-01"):
        windows = [window(day), window("2026-07-02"), window("2026-07-03")]
        gaps = issues(rules, windows, window("2026-07-04"), source, source["development_end"])
        if day == "2026-07-01":
            assert not gaps
        else:
            assert len(gaps) == 1 and "第 1 窗" in gaps[0]


def test_cutoff_conflicts_and_revisions_are_rejected_before_access(study: Study) -> None:
    client, _, _, vault = study
    path, edit = prepare(study)
    bad = dict(CRITERIA, development_end="2026-04-03")
    bad.pop("maker_bps")
    missing = client.post(path + "/revise", json=dict(edit, criteria=bad)).json()
    assert "maker_bps" in str(missing["issues"])
    assert client.post(path + "/revise", json=edit).status_code == 409
    bad["maker_bps"] = "1"
    early = client.post(
        path + "/revise", json=dict(edit, revision=2, fingerprint=missing["fingerprint"], criteria=bad)
    ).json()
    assert "第 1 窗" in str(early["issues"])
    assert (
        client.post(
            path + "/confirm", json=dict(revision=3, fingerprint=early["fingerprint"], confirm=True)
        ).status_code
        == 409
    )
    ok = client.post(
        path + "/revise",
        json=dict(edit, revision=3, fingerprint=early["fingerprint"], criteria=dict(bad, development_end="2026-04-02")),
    ).json()
    assert not ok["issues"] and not vault.registry.file.exists()
    experiments = path.split("/validations/")[0] + "/experiments"
    choices = client.get(experiments).json()["choices"]
    for window in (ok["windows"][0], ok["holdout"]):
        hidden = next(i["snapshot_id"] for i in vault.markets(window)["BTC"]["inputs"] if i["purpose"] == "trade")
        assert hidden not in str(choices) and hidden not in str(ok)
        attempt = client.post(experiments, json=dict(question="开发样本", snapshots=[hidden]))
        assert attempt.status_code == 409
        replay = dict(revision=ok["revision"], window=window["id"], scenario="original", base="BTC")
        assert client.get(path + "/replay", params=replay).status_code == 409
    assert not vault.registry.file.exists()
    assert (
        client.post(
            path + "/confirm", json=dict(revision=3, fingerprint=early["fingerprint"], confirm=True)
        ).status_code
        == 409
    )
    assert client.get(path + "?revision=2").json() == missing


@pytest.mark.parametrize("revoke_suspended", [False, True])
def test_real_rolling_and_one_final_with_latest_admission(
    study: Study, monkeypatch: pytest.MonkeyPatch, revoke_suspended: bool
) -> None:
    client, url, source, vault = study
    path, edit = prepare(study)
    ready = client.post(path + "/revise", json=edit).json()
    assert ready["issues"] == []
    selection = dict(revision=2, fingerprint=ready["fingerprint"])
    approval = dict(selection, confirm=True)
    result = client.post(path + "/confirm", json=approval)
    assert result.status_code == 200, result.text[:500]
    review = result.json()
    assert review["status"] == "waiting", (review.get("error"), review.get("rolling", {}).get("verdicts"))
    assert review["roster"] == ["BTC", "ETH"] and not review["qualifications"]
    assert len(review["rolling"]["rows"]) == 36
    lock = dict(approval, roster=review["roster"], lock_id=review["lock_id"])
    assert client.post(path + "/final", json=dict(lock, roster=["BTC"])).status_code == 409
    commit = EvidenceStore.commit

    def fail_publication(self, project, staging, data):
        if data["kind"] == "validation":
            raise OSError("publication interrupted")
        return commit(self, project, staging, data)

    with monkeypatch.context() as fault:
        fault.setattr(EvidenceStore, "commit", fail_publication)
        assert client.post(path + "/final", json=lock).status_code == 409
    pending = client.get(path).json()
    assert pending["status"] == "publishing" and not pending["qualifications"]
    assert client.post(path + "/final", json=lock).json() == pending
    final_run = pending["stages"]["final"]["run_id"]
    registered = vault.registry.lookup(final_run)
    report = client.post(path + "/restore", json=selection).json()
    assert report["stages"]["final"]["run_id"] == final_run and vault.registry.lookup(final_run) == registered
    assert report["status"] == "complete", report.get("error")
    assert report["final"]["verdicts"] == {"BTC": "pass", "ETH": "fail"}
    assert client.post(path + "/final", json=lock).json() == report
    assert client.post(path + "/final", json=dict(lock, roster=["ETH"])).status_code == 409
    assert list(report["qualifications"]) == ["BTC"]
    query = dict(revision=2, window=report["holdout"]["id"], scenario="original", base="BTC")
    replay = client.get(path + "/replay", params=query).json()
    assert replay["view"]["snapshot_id"] == replay["input"]["snapshot_id"]
    assert not replay["view"]["gaps"] and len(replay["view"]["bars"]) == 1440
    assert [p["arm"] for p in replay["paths"]] == ["A", "B"]
    for leg in replay["paths"]:
        assert leg["run_id"] == final_run and leg["freeze_id"] == report["fingerprint"]
        assert leg["received"]["trade"] == replay["input"]["checksum"]
        assert not {"observation", "seal", "prefix", "halted"}.intersection(leg)
    rejected = dict(revision=2, receipt=report["receipt"], **report["identities"]["ETH"])
    denial = client.post(path + "/check", json=rejected).json()
    assert not denial["allowed"] and denial["status"] == "none"
    check = dict(revision=2, receipt=report["receipt"], **report["identities"]["BTC"])
    assert client.post(path + "/check", json=check).json()["allowed"]
    other = get_store().create_project("Other").project_id
    assert not client.post(path.replace(vault.project, other) + "/check", json=check).json()["allowed"]
    for field, value in (("path_id", "BTC-B"), ("parameters_hash", "f" * 64), ("receipt", "f" * 64)):
        assert not client.post(path + "/check", json=check | {field: value}).json()["allowed"]

    def change(action):
        return client.post(path + "/qualification", json=dict(selection, base="BTC", action=action, reason="复核账本"))

    def allowed():
        return client.post(path + "/check", json=check).json()["allowed"]

    folder = vault.public.root / "validations" / vault.project / report["validation_id"]
    current = folder / "qualifications" / report["receipt"]
    offline = current.rename(current.with_suffix(".offline"))
    assert not allowed()
    history = client.get(path)
    assert history.status_code == 200
    assert history.json()["qualifications"] == {"BTC": {"status": "unknown", "history": []}}
    assert history.json()["final"] == report["final"]
    assert history.json()["report_revision"] == report["report_revision"]
    assert change("suspend").status_code == 409 and not current.exists()
    offline.rename(current)
    if revoke_suspended:
        inputs = vault.markets(report["holdout"])["BTC"]["inputs"]
        vault.store.revoke(vault.project, next(i["snapshot_id"] for i in inputs if i["purpose"] == "trade"))
        assert not allowed()
    assert change("suspend").status_code == 200 and not allowed()
    if revoke_suspended:
        assert change("revoke").status_code == 200 and not allowed()
        assert change("resume").status_code == 409
        assert client.post(path + "/restore", json=selection).json()["qualifications"]["BTC"]["status"] == "revoked"
        assert not allowed()
        return
    ledger = next((folder / report["stages"]["final"]["run_id"]).rglob("events.jsonl"))
    moved = ledger.rename(ledger.with_suffix(".offline"))
    assert change("resume").status_code == 409
    assert client.get(path).json()["qualifications"]["BTC"]["status"] == "suspended"
    moved.rename(ledger)
    assert change("resume").status_code == 200 and allowed()
    assert change("revoke").status_code == 200 and not allowed()
    assert change("resume").status_code == 409
    assert client.post(path + "/notes", json=dict(selection, text="继续观察")).status_code == 200
    restored = client.post(path + "/restore", json=selection).json()
    assert restored["report_revision"] == report["report_revision"] and not allowed()
    assert [e["after"] for e in restored["qualifications"]["BTC"]["history"]] == [
        "active",
        "suspended",
        "active",
        "revoked",
    ]
    assert get_store().get_revision(source["report_revision"]).verification_status == "unverified"
    assert client.post(path + "/final", json=lock).json()["qualifications"] == restored["qualifications"]


def test_interrupted_execution_consumes_interval_without_qualification(
    study: Study, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    client, url, _, vault = study
    path, edit = prepare(study)
    ready = client.post(path + "/revise", json=edit).json()
    approve = dict(revision=2, fingerprint=ready["fingerprint"], confirm=True)
    call = subprocess.run

    def interrupt(command, *args, **kwargs):
        if any("validations/v2_runner.py" in str(part) for part in command):
            raise OSError("interrupted")
        return call(command, *args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(subprocess, "run", interrupt)
        response = client.post(path + "/confirm", json=approve).json()
    assert response["status"] == "failed" and response["error"] and response["qualifications"] == {}
    run = response["stages"]["rolling"]
    assert len(vault.registry.lookup(run["run_id"])["access"]) == 1
    assert client.post(path + "/confirm", json=approve).json() == response
    assert client.post(path + "/restore", json={k: approve[k] for k in ("revision", "fingerprint")}).json() == response
    assert "final" not in response["stages"]
    original = next(
        i["snapshot_id"] for i in vault.markets(ready["windows"][0])["BTC"]["inputs"] if i["purpose"] == "trade"
    )
    instrument, streams = validation_market.market("BTC", 1)
    _, series, bars = streams[0]
    bars[-1].update(high="102", available_at=series["end"] + 1)
    corrected = vault.store.publish_market(
        vault.project, instrument, series, bars, previous=original, reason="更正最高价"
    )
    matches = client.get(url, params={"snapshot_id": corrected}).json()["validations"]
    assert [r["report_revision"] for r in matches] == [response["report_revision"]]
    vault.store.revoke(vault.project, corrected)
    assert not client.get(url, params={"snapshot_id": corrected}).json()["validations"]


def test_wait_before_claim_and_recover_registration_after_crash(study: Study, monkeypatch: pytest.MonkeyPatch) -> None:
    """An unavailable warmup must not spend a batch. A committed claim survives a lost local write."""
    import os
    from src.nautilus_daily.okx import DAY

    client, url, source, vault = study
    path, edit = prepare(study)
    ready = client.post(path + "/revise", json=edit).json()
    key = ready["validation_id"]
    selection = dict(revision=2, fingerprint=ready["fingerprint"])
    approve = dict(selection, confirm=True)
    first = ready["windows"][0]["start"]
    earlier = dict(
        project_id="other",
        run_id="prior",
        stage="final",
        roster=["BTC"],
        fingerprint="prior",
        windows=[dict(id="before", start=first - DAY, end=first)],
    )
    vault.registry.reserve(earlier)
    waiting = client.post(path + "/confirm", json=approve)
    assert waiting.status_code == 409 and "预热" in waiting.text
    assert client.get(path).json()["status"] == "draft"
    vault.registry.open_window(earlier, "before")

    replace = os.replace

    def interrupt(before, after, *args, **kwargs):
        if str(after).endswith(key + "/2.json"):
            raise OSError("lost local write after claim")
        return replace(before, after, *args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(os, "replace", interrupt)
        assert client.post(path + "/confirm", json=approve).status_code == 409
    interrupted = client.get(path).json()
    run = interrupted["stages"]["rolling"]
    assert not run["access"] and interrupted["status"] == "running"
    assert client.post(path + "/confirm", json=approve).json() == interrupted
    report = client.post(path + "/restore", json=selection).json()
    assert report["status"] == "failed" and report["stages"]["rolling"]["run_id"] == run["run_id"]
    assert not vault.registry.lookup(run["run_id"])["access"]
    assert client.post(url, json=source).json()["exposure_end"] > ready["exposure_end"]
    vault.public.revoke(vault.project, report["receipt"])
    assert client.get(path + "?revision=2").status_code == 409
    assert client.post(path + "/confirm", json=approve).status_code == 409
    assert not any(row["validation_id"] == key for row in client.get(url).json()["validations"] if row["revision"] == 2)
    amended = client.post(
        path + "/revise", json=edit | selection | dict(criteria=dict(CRITERIA, maker_bps="2"), reason="修改压力费用")
    ).json()
    assert amended["revision"] == 3 and amended["issues"] and "approval" not in amended
    assert client.post(path + "/confirm", json=approve).status_code == 409
