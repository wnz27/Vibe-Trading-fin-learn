"""A13/A15/A22: confirm what happens to the sealed interval when a review stops."""

import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from time import sleep

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.project_routes import register_project_routes
from src.validations.vault import Vault
from .test_validation_api import Study, prepare, study as study


def _screen(study: Study, **thresholds: str) -> tuple[str, dict, dict]:
    client, _, _, _ = study
    path, edit = prepare(study)
    edit["windows"] = edit["windows"][:2]
    edit["criteria"] = dict(
        edit["criteria"], regimes=dict(up=1, down=1, flat=0), passing_windows=1, scenario_windows=2, **thresholds
    )
    ready = client.post(path + "/revise", json=edit).json()
    assert not ready["issues"]
    selection = dict(revision=ready["revision"], fingerprint=ready["fingerprint"])
    response = client.post(path + "/confirm", json=dict(selection, confirm=True))
    assert response.status_code == 200, response.text[:500]
    review = response.json()
    assert len(review["rolling"]["rows"]) == 24
    return path, selection, review


def _denied(client: TestClient, path: str, review: dict) -> None:
    assert not review["qualifications"]
    for base in ("BTC", "ETH"):
        check = dict(revision=review["revision"], receipt=review["receipt"], **review["identities"][base])
        answer = client.post(path + "/check", json=check).json()
        assert not answer["allowed"] and answer["reason"]


def _only_rolling(study: Study, path: str, review: dict) -> None:
    client, _, _, vault = study
    assert client.get(path).json() == review
    assert set(review["stages"]) == {"rolling"}
    run = review["stages"]["rolling"]
    entries = json.loads(vault.registry.file.read_bytes())["entries"]
    assert set(entries) == {run["run_id"]}
    entry = entries[run["run_id"]]
    assert entry["stage"] == "rolling" and entry["windows"] == review["windows"]
    assert [a["window"] for a in entry["access"]] == [w["id"] for w in review["windows"]]
    assert not vault.public.find(vault.project, kind="validation", link={"stage": "final"})
    _denied(client, path, review)


def test_all_rejected_without_holdout_registration(study: Study) -> None:
    client, _, _, _ = study
    path, selection, review = _screen(study, min_return_pct="100")
    assert review["status"] == "screened" and review["roster"] == []
    assert review["verdicts"] == {"BTC": "fail", "ETH": "fail"}
    for row in review["rolling"]["rows"]:
        if row["scenario"] == "original":
            assert any(c["metric"] == "A 净收益率" and c["status"] == "fail" for c in row["checks"])
    request = dict(selection, confirm=True, roster=["BTC"], lock_id="0" * 64)
    assert client.post(path + "/final", json=request).status_code == 409
    _only_rolling(study, path, review)


def test_discard_prevents_using_previous_holdout_approval(study: Study) -> None:
    client, _, _, _ = study
    path, selection, review = _screen(study)
    assert review["status"] == "waiting" and review["roster"] == ["BTC", "ETH"]
    request = dict(selection, confirm=True, roster=review["roster"], lock_id=review["lock_id"])
    assert client.post(path + "/final", json=dict(request, roster=["BTC"])).status_code == 409
    _only_rolling(study, path, review)
    discarded = client.post(path + "/discard", json=selection).json()
    assert discarded["status"] == "discarded" and not discarded["roster"]
    assert client.post(path + "/final", json=request).status_code == 409
    _only_rolling(study, path, discarded)


def test_first_final_path_lost_reply_consumes_one_holdout_without_admission(
    study: Study, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _, vault = study
    path, selection, review = _screen(study)
    assert review["status"] == "waiting" and review["roster"] == ["BTC", "ETH"]
    request = dict(selection, confirm=True, roster=review["roster"], lock_id=review["lock_id"])
    run = subprocess.run
    attempts = []
    open_window = Vault.open_window
    arrival = Event()
    app = FastAPI()
    register_project_routes(app, lambda: None, arrival.set)
    challenger = TestClient(app)
    replacements = []
    claim: dict = {}

    def replace_roster(base: str) -> None:
        # The owner request holds the writer lock. Wait for HTTP arrival, never for the response here.
        arrival.clear()
        replacements.append(pool.submit(challenger.post, path + "/final", json=dict(request, roster=[base])))
        assert arrival.wait(10)

    def before_read(store: Vault, batch: dict, choice: dict) -> dict:
        entry = vault.registry.lookup(batch["run_id"])
        assert entry is not None
        claim.update(entry)
        assert claim["roster"] == request["roster"] and not claim["access"]
        replace_roster("BTC")
        return open_window(store, batch, choice)

    def lose_reply(command, *args, **kwargs):
        if not any("validations/v2_runner.py" in str(part) for part in command):
            return run(command, *args, **kwargs)
        payload = json.loads(kwargs["input"])
        binding = payload["approval"]["binding"]
        attempts.append(binding)
        entry = vault.registry.lookup(binding["run_id"])
        assert entry and entry["stage"] == "final" and entry["roster"] == review["roster"]
        assert [a["window"] for a in entry["access"]] == [review["holdout"]["id"]]
        archive = Path(payload["archive"])
        worker = pool.submit(run, command, *args, **kwargs)
        while not archive.with_suffix(".started").is_file() and not worker.done():
            sleep(0.01)
        assert archive.with_suffix(".started").is_file()
        replace_roster("ETH")
        # Keep the native ledger but interrupt the handoff before the service receives its seal.
        result = worker.result()
        assert "seal" in json.loads(result.stdout)
        assert (archive / "events.jsonl").is_file()
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    with ThreadPoolExecutor(max_workers=3) as pool:
        monkeypatch.setattr(Vault, "open_window", before_read)
        monkeypatch.setattr(subprocess, "run", lose_reply)
        failed = client.post(path + "/final", json=request).json()
        assert [f.result(timeout=10).status_code for f in replacements] == [409, 409]
    assert failed["status"] == "failed" and failed["error"]
    assert failed["verdicts"] == {"BTC": "invalid", "ETH": "invalid"}
    final = failed["stages"]["final"]
    assert len(attempts) == 1 and attempts[0]["run_id"] == final["run_id"]
    history = vault.registry.file.read_bytes()
    assert set(json.loads(history)["entries"]) == {final["run_id"], review["stages"]["rolling"]["run_id"]}
    assert vault.registry.lookup(final["run_id"]) == dict(claim, access=final["access"])
    assert len(final["access"]) == 1 and failed["roster"] == request["roster"]
    restarted = FastAPI()
    register_project_routes(restarted, lambda: None, lambda: None)
    client = TestClient(restarted)
    assert client.get(path).json() == failed
    assert client.post(path + "/final", json=dict(request, roster=["ETH"])).status_code == 409
    assert client.post(path + "/final", json=request).json() == failed
    assert client.post(path + "/restore", json=selection).json() == failed
    assert client.get(path).json() == failed
    _denied(client, path, failed)
    assert len(attempts) == 1 and vault.registry.file.read_bytes() == history


def test_failed_final_keeps_rejection_outside_the_locked_roster(study: Study, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.validations import execution
    from . import validation_market

    client, url, _, _ = study
    market = validation_market.market

    def stress_eth(base: str, window: int) -> tuple[dict, list]:
        instrument, streams = market(base, window)
        if base == "ETH" and window == 1:
            marks = next(rows for purpose, _, rows in streams if purpose == "mark")
            marks[301].update(low="90", close="90")
        return instrument, streams

    monkeypatch.setattr(validation_market, "market", stress_eth)
    path, selection, review = _screen(study)
    assert review["verdicts"] == {"BTC": "pass", "ETH": "fail"}

    def interrupted(*args, **kwargs):
        if kwargs["execute"]:
            raise OSError("executor stopped")
        return evaluate(*args, **kwargs)

    evaluate = execution.evaluate
    monkeypatch.setattr(execution, "evaluate", interrupted)
    request = dict(selection, confirm=True, roster=["BTC"], lock_id=review["lock_id"])
    failed = client.post(path + "/final", json=request).json()
    assert failed["status"] == "failed"
    assert failed["verdicts"] == {"BTC": "invalid", "ETH": "fail"}
    latest = client.get(url).json()["validations"][0]
    assert latest["verdicts"] == failed["verdicts"]
    _denied(client, path, failed)
