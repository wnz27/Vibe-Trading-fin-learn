"""Exercise offline research through project HTTP and immutable project revisions."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.project_routes import register_project_routes
from src.projects.shared import get_store

Project = tuple[TestClient, str, str]
QUESTION = "同一组短线信号，三档挂单能否在不降低目标数量完成率的前提下减少每万元入场手续费？"


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    app = FastAPI()
    register_project_routes(app, lambda: None, lambda: None)
    pid = get_store().create_project("Offline").project_id
    return TestClient(app), pid, f"/api/projects/{pid}/experiments"


def test_question_records_both_sides_but_missing_data_never_approves(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("VIBE_EVIDENCE_DSN", raising=False)
    client, pid, url = project
    unavailable = client.post(url, json={"question": QUESTION, "snapshot_id": "a" * 64})
    assert unavailable.status_code == 503 and unavailable.json()["detail"] == "Evidence index unavailable"
    projects = get_store()
    citations = []
    for text in ("同额成交时，三档挂单手续费较低。", "价格未回到第二档，主动单成交更多。"):
        note, _ = projects.save_note(
            project_id=pid, subject="Observation", content=text, data_as_of="2026-01-02", source="user"
        )
        citations.append(note.note_id)
    response = client.post(url, json={"question": QUESTION})
    assert response.status_code == 200, response.text
    draft = response.json()
    assert draft["status"] == "draft" and not draft.get("strategy")
    idea = projects.get_idea(draft["idea_id"])
    assert idea and idea.kind == "hypothesis"
    evidence = draft["plan"]["evidence"]
    assert [evidence[side][0]["note_id"] for side in ("support", "against")] == citations
    assert evidence["unknown"] and draft["plan"]["issues"]
    assert client.get(f"{url}/{draft['experiment_id']}").json() == draft


def test_only_owner_can_revise_and_discard_current_plan(project: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VIBE_EVIDENCE_DSN", raising=False)
    client, pid, url = project
    draft = client.post(url, json={"question": "用现货脚本择时"}).json()
    key = draft["experiment_id"]
    before = dict(revision=1, fingerprint=draft["fingerprint"])
    assert client.post(f"{url}/{key}/confirm", json=before).status_code == 422
    assert client.post(f"{url}/{key}/confirm", json=dict(before, confirm=1)).status_code == 422
    assert client.post(f"{url}/{key}/confirm", json=dict(before, confirm=True, source="model")).status_code == 422
    assert client.post(f"{url}/{key}/confirm", json=dict(before, confirm=True)).status_code == 409
    parameters = dict(draft["plan"]["parameters"], maker="0.00015")
    edit = dict(before, question=QUESTION, reason="核对费率", parameters=parameters)
    other = get_store().create_project("Other").project_id
    assert client.post(f"{url.replace(pid, other)}/{key}/revise", json=edit).status_code == 404
    revised = client.post(f"{url}/{key}/revise", json=edit).json()
    assert revised["revision"] == 2 and any("maker" in field for field in revised["plan"]["changes"])
    assert client.post(f"{url}/{key}/confirm", json=dict(before, confirm=True)).status_code == 409
    assert client.get(f"{url}/{key}?revision=1").json() == draft
    current = dict(revision=2, fingerprint=revised["fingerprint"])
    result = client.post(f"{url}/{key}/discard", json=current).json()
    assert result["status"] == "discarded" and not result.get("approval")
    assert client.post(f"{url}/{key}/confirm", json=dict(current, confirm=True)).status_code == 409
    assert len(get_store().revisions(revised["plan_revision"].split("_r")[0])) == 2
    assert len(client.get(url).json()["experiments"]) == 2


def test_source_keeps_exact_eth_revision_and_blocks_incomplete_pair(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    from .experiment_market import BEGIN, END, market, publish
    from src.config.evidence import evidence_settings
    from src.config.evidence import v2_paths
    from src.evidence.store import EvidenceStore

    if not (evidence_settings()[1] and v2_paths()[0]):
        pytest.skip("requires PostgreSQL and independent v2")
    client, pid, url = project
    store = EvidenceStore(*evidence_settings())
    btc = publish(store, pid, "BTC")
    inst, streams = market("ETH")
    _, series, rows = streams[0]
    eth = store.publish_market(pid, inst, series, rows)
    note, _ = get_store().save_note(
        project_id=pid,
        subject="Frozen",
        content="Same signal",
        data_as_of="2026-01-03",
        review_links=[],
        session_id="source",
    )
    assert note.filed_reference
    store.register_research(pid, note.filed_reference, btc, [], END)
    draft = client.post(
        url,
        json=dict(
            question=QUESTION, filed_reference=note.filed_reference, snapshot_id=eth, start=BEGIN, end=END, cutoff=END
        ),
    ).json()
    source = draft["plan"]["source"]
    assert source["origin"] == btc and source["snapshot_id"] == eth
    assert len(draft["plan"]["markets"]) == 1
    base = f"{url}/{draft['experiment_id']}"
    edit = dict(
        revision=1,
        fingerprint=draft["fingerprint"],
        parameters=draft["plan"]["parameters"],
        snapshots=[btc, eth],
        question=QUESTION,
        reason="补 BTC",
    )
    revised = client.post(base + "/revise", json=edit).json()
    assert revised["plan"]["source"] == source
    ready, missing = revised["plan"]["markets"]
    assert not ready["gaps"] and len(ready["inputs"]) == 5
    for purpose in ("mark", "funding", "book", "warmup"):
        assert any(purpose in gap for gap in missing["gaps"])
    approval = dict(revision=2, fingerprint=revised["fingerprint"], confirm=True)
    # Interrupt after the report note but before the evidence receipt.
    with monkeypatch.context() as fault:

        def unavailable(*args, **kwargs):
            raise OSError("interrupted")

        fault.setattr(EvidenceStore, "register_experiment", unavailable)
        assert client.post(base + "/confirm", json=approval).status_code == 409
    interrupted = client.get(base).json()
    assert interrupted["status"] == "incomplete" and not interrupted["paths"]
    reports = [n for n in get_store().list_notes(pid) if n.run_id == interrupted["run_id"]]
    assert len(reports) == 1
    mark = next(i["snapshot_id"] for i in ready["inputs"] if i["purpose"] == "mark")
    store.revoke(pid, mark)
    assert client.post(base + "/confirm", json=approval).status_code == 409
    assert not store.find(pid, kind="experiment", link={"run_id": interrupted["run_id"]})
    assert publish(store, pid, "BTC") == btc
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(lambda _: client.post(base + "/confirm", json=approval).json(), range(2))
    assert first["run_id"] == second["run_id"] == interrupted["run_id"]
    assert first["report_revision"] == reports[0].revision_id
    assert first["status"] == "incomplete" and set(first["paths"]) == {"BTC-A", "BTC-B"}
    assert set(first["comparisons"]) == {"BTC"} and "funding" in first["progress"]["ETH-A"]
    store.revoke(pid, eth)
    assert (
        client.post(
            base + "/confirm", json=dict(revision=2, fingerprint=revised["fingerprint"], confirm=True)
        ).status_code
        == 409
    )
    assert get_store().filed_revision(note.filed_reference)[0].content == "Same signal"


def test_frozen_run_archives_repeats_and_reproduces_from_original(project: Project) -> None:
    from .experiment_market import BEGIN, END, publish
    from src.config.evidence import evidence_settings, v2_paths
    from src.evidence.store import EvidenceStore

    if not (evidence_settings()[1] and v2_paths()[0]):
        pytest.skip("requires PostgreSQL and independent v2")
    client, pid, url = project
    store = EvidenceStore(*evidence_settings())
    ids = [publish(store, pid, base) for base in ("BTC", "ETH")]
    unsupported = client.post(
        url, json=dict(question="SOL 永续三档挂单和五档挂单的手续费差多少？", snapshots=ids)
    ).json()
    assert unsupported["plan"]["issues"] and unsupported["status"] == "draft"
    draft = client.post(url, json=dict(question=QUESTION, snapshots=ids)).json()
    assert draft["plan"]["issues"] == []
    base = f"{url}/{draft['experiment_id']}"
    choice = dict(revision=1, fingerprint=draft["fingerprint"])
    approved = dict(choice, confirm=True)
    response = client.post(base + "/confirm", json=approved)
    assert response.status_code == 200, response.text[:350]
    run = response.json()
    assert run["status"] == "complete", run["progress"]
    assert set(run["paths"]) == {"BTC-A", "BTC-B", "ETH-A", "ETH-B"}
    assert run["comparisons"]["BTC"]["verdict"] == "本批样本不支持"
    assert run["comparisons"]["ETH"]["whole"]["A"]["wealth_delta"] == "5.61684"
    assert run["comparisons"]["BTC"]["paired"]["B"]["fees"] == "1.212"
    assert client.post(base + "/confirm", json=approved).json()["run_id"] == run["run_id"]
    report = get_store().get_revision(run["report_revision"])
    assert report is not None
    assert report.verification_status == "unverified" and report.content == run["report"]
    selected = dict(choice, run_id=run["run_id"])
    # Simulate loss of the final local acknowledgement after PostgreSQL committed.
    folder = store.root / "experiments" / pid / draft["experiment_id"]
    state = json.loads((folder / "1.json").read_bytes())
    state["runs"][0].pop("receipt")
    state["status"] = state["runs"][0]["status"] = "incomplete"
    (folder / "1.json").write_text(json.dumps(state))
    ledger = folder / run["run_id"] / "BTC-A" / "events.jsonl"
    offline = ledger.rename(ledger.with_suffix(".offline"))
    restored = client.post(base + "/restore", json=selected).json()
    assert restored["report_revision"] == report.revision_id and restored["status"] == "complete"
    assert not ledger.exists() and len(store.find(pid, kind="experiment")) == 1
    offline.rename(ledger)
    clone = client.post(base + "/reproduce", json=selected).json()
    assert clone["status"] == "complete" and clone["run_id"] != run["run_id"]
    assert clone["original_run_id"] == run["run_id"] and clone["difference"] is None
    assert client.get(base, params={"run_id": run["run_id"]}).json()["report"] == report.content
    references = client.get(f"/api/projects/{pid}/evidence/{ids[0]}/references").json()["references"]
    assert {(r["run_id"], r["path_id"]) for r in references} == {
        (r["run_id"], key) for r in [run, clone] for key in ["BTC-A", "BTC-B"]
    }
    assert not client.get(f"/api/projects/{pid}/evidence/{ids[0]}/references?start={END}").json()["references"]
    bars = client.get(f"{base}/runs/{run['run_id']}/bars?instrument=BTC-USDT-SWAP.OKX").json()
    assert bars["snapshot_id"] == ids[0] and bars["bars"][301]["time"] == BEGIN + 301 * 60000
    event = next(e for e in run["paths"]["BTC-A"]["events"] if e["kind"] == "cancel" and e["tier"] == 2)
    note = dict(selected, path_id="BTC-A", sequence=event["sequence"], text="第二档撤余 4")
    assert client.post(base + "/notes", json=note).json()["notes"][0]["sequence"] == event["sequence"]
    assert client.post(base + "/notes", json=dict(note, sequence=100000)).status_code == 409
    previous = client.post(url, json=dict(question=QUESTION, snapshots=ids)).json()
    assert any(c.get("run_id") == run["run_id"] for c in previous["plan"]["evidence"]["against"])
    assert "委托延迟 200 ms" in report.content and "等待分钟收盘 119300 ms" in report.content
    edit = dict(
        choice, question=QUESTION, reason="更新目标费率", parameters=dict(draft["plan"]["parameters"], maker="0.00012")
    )
    revised = client.post(base + "/revise", json=edit).json()
    assert revised["status"] == "draft" and not revised.get("approval")
    assert client.post(base + "/confirm", json=approved).status_code == 409
    assert client.get(base, params=dict(revision=1, run_id=run["run_id"])).json()["report"] == report.content
    frozen = store.root / "experiments" / pid / draft["experiment_id"] / run["freeze_id"]
    (frozen / "parameters.json").write_text("{}")
    blocked = client.post(base + "/reproduce", json=selected)
    assert blocked.status_code == 409 and "参数" in blocked.text
    assert client.post(base + "/restore", json=selected).json()["report"] == report.content


def test_arbitrary_instructions_private_material_or_writes_from_read_only_auth_are_refused(project: Project) -> None:
    from fastapi import HTTPException

    client, _, url = project
    assert client.post(url, json=dict(question=QUESTION, script="print(1)")).status_code == 422
    assert client.post(url, json=dict(question=QUESTION + " 账号：sensitive")).status_code == 409

    assert client.post(url, json=dict(question=QUESTION + " order_id=private")).status_code == 409

    def deny():
        raise HTTPException(403)

    app = FastAPI()
    register_project_routes(app, lambda: None, deny)
    assert TestClient(app).post(url, json=dict(question=QUESTION)).status_code == 403


def test_sources_open_the_original_revision_only_in_its_project(project: Project) -> None:
    client, pid, url = project
    projects = get_store()
    old, _ = projects.save_note(
        project_id=pid, subject="Research", source="user", content="挂单手续费较低。", data_as_of="2026-01-02"
    )
    projects.save_note(
        project_id=pid, note_id=old.note_id, source="user", content="部分成交。", data_as_of="2026-01-03"
    )
    path = f"{url}/sources/{old.revision_id}"
    assert client.get(path).json() == dict(
        revision_id=old.revision_id, subject="Research", content=old.content, identity_hash=old.identity_hash
    )
    other = projects.create_project("Not authorized").project_id
    assert client.get(path.replace(pid, other)).status_code == 404


def test_explicit_false_rejects_approval_and_omitted_evidence_stays_absent(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("VIBE_EVIDENCE_DSN", raising=False)
    client, _, url = project
    draft = client.post(url, json={"question": QUESTION}).json()
    assert draft["plan"]["source"] == {}
    base = url + "/" + draft["experiment_id"]
    selected = dict(revision=1, fingerprint=draft["fingerprint"])
    assert client.post(base + "/confirm", json=dict(selected, confirm=False)).status_code == 422
    assert client.get(base).json()["status"] == "draft"
