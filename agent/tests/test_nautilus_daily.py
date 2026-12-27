"""Offline Nautilus v2 → read-only publication → Vibe project filing."""

import gzip
import hashlib
import json
from collections import Counter
from datetime import UTC, date, datetime, timedelta

import pytest

from src.nautilus_daily.exporter import bind, publish

FIRST = date(2025, 4, 8)
MINUTE = 60_000_000_000
START = 1744070400 * 10**9
PATH = "BTCUSDT-50000-adaptive"
SERIES = "btc-lab"
RUN = "run-" + "a" * 32


def write(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


@pytest.fixture
def replay(tmp_path):
    """Three days of synthetic v2 records with the A02 closing balances."""
    run = tmp_path / RUN
    path = run / PATH
    path.mkdir(parents=True)
    meta = dict(
        engine="2.0.0rc12",
        sources={"strategy": "v1"},
        lock={"lib": "v1"},
        start=START - MINUTE,
        warmup=START,
        end=START + 4320 * MINUTE,
        split=START + 4320 * MINUTE,
    )
    plan = dict(symbol="BTCUSDT", capital=50000, path="adaptive")
    write(
        run / "freeze.json",
        dict(
            **meta,
            plans=[dict(**plan, settings={"parts": 5})],
            assumptions={},
            symbols={"BTCUSDT": {"rules": {"step": "0.001"}}},
        ),
    )
    freeze = hashlib.sha256((run / "freeze.json").read_bytes()).hexdigest()
    write(
        run / "run.json",
        dict(
            **meta,
            diagnostic=True,
            run_id=RUN,
            status="diagnostic",
            freeze=freeze,
            paths=[dict(**plan, id=PATH)],
        ),
    )
    (run / "report.html").write_text("finished")
    write(path / "terminal.json", {"net": "0"})
    rows = []
    for minute in range(1, 4321):
        balances = (
            "12359.33331749,40000,0,2366.103,52359.33331749"
            if minute <= 1440
            else "15140.74271234,40000,0,0,55140.74271234"
        )
        rows.append(f"{START + minute * MINUTE},{balances}\n")
    with gzip.open(path / "wealth.csv.gz", "wt") as file:
        file.write("ts,account,reserve,withdrawn,floating,wealth\n")
        file.writelines(rows)
    events = []

    def add(minute, kind, **attrs):
        events.append(
            dict(
                sequence=len(events),
                ts=START + minute * MINUTE,
                kind=kind,
                group=1,
                **attrs,
            )
        )

    for _ in range(598):
        add(0, "rate", rate="0.01")
    add(1, "signal")
    add(2, "submit")
    for fee in ("7", "7", "6.66924930"):
        add(3, "OrderFilled")
        add(3, "fill", gross="0", fee=fee, liquidity="MAKER", net="1")
    for _ in range(43):
        add(4, "quote")
    add(1440, "funding", amount="13.89956679")
    add(1441, "OrderFilled")
    add(1441, "fill", gross="5167.4582", fee="19.94580515", liquidity="MAKER", net="0")
    for _ in range(10):
        add(2880, "quote")
    for _ in range(8):
        add(4320, "rate", rate="1")
    (path / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    counts = Counter(e["kind"] for e in events if e["ts"] > START)
    write(
        path / "metrics.json",
        {"development": dict(difference="0", counts=counts, initial="50000")},
    )
    root = tmp_path / "published"
    bind(root, SERIES, "perp", run, PATH)
    return root, run


def test_three_days_are_independent_and_midnight_belongs_to_prior_day(replay):
    root, run = replay
    for offset, expected in enumerate(
        [
            (
                [598, 649],
                3,
                0,
                "50000",
                "2359.33331749",
                "52359.33331749",
                "13.89956679",
                None,
            ),
            (
                [650, 661],
                1,
                1,
                "52359.33331749",
                "2781.40939485",
                "55140.74271234",
                "0",
                "1",
            ),
            ([662, 669], 0, 0, "55140.74271234", "0", "55140.74271234", "0", None),
        ]
    ):
        day = FIRST + timedelta(days=offset)
        publish(root, SERIES, day, run=run)
        file = root / SERIES / day.isoformat() / "1.json"
        data = json.loads(file.read_text())
        assert data["status"] == "complete"
        assert (
            data["event_range"],
            data["fills"],
            data["closed"],
            data["opening"]["wealth"],
            data["wealth_delta"],
            data["closing"]["wealth"],
            data["funding"],
            data["win_rate"],
        ) == expected
        assert data["difference"] == "0"
        assert data["mode"] == "diagnostic" and "未封存" in data["warnings"][-1]
        assert "order" not in file.read_text() and str(root.parent) not in file.read_text()


@pytest.mark.parametrize(
    "damage, reason",
    [
        ("minute", "分钟"),
        ("freeze", "冻结"),
        ("balance", "对账"),
        ("trace", "事件"),
        ("missing", "未成功结束"),
    ],
)
def test_bad_evidence_becomes_gap_then_repair_adds_revision(replay, damage, reason):
    root, run = replay
    file = {
        "minute": run / PATH / "wealth.csv.gz",
        "balance": run / PATH / "wealth.csv.gz",
        "freeze": run / "freeze.json",
        "trace": run / PATH / "events.jsonl",
        "missing": run / "report.html",
    }[damage]
    raw = file.read_bytes()
    if damage == "minute":
        file.write_bytes(
            gzip.compress(gzip.decompress(raw).replace(b"1744070460000000000", b"1744070520000000000"))
        )
    elif damage == "balance":
        file.write_bytes(gzip.compress(gzip.decompress(raw).replace(b"2366.103", b"2366.104")))
    elif damage == "trace":
        file.write_bytes(b"")
    else:
        file.write_bytes(raw + b" " if damage == "freeze" else b"")
    path = publish(root, SERIES, FIRST, run=run)
    gap = json.loads(path.read_bytes())
    assert gap["status"] == "gap" and reason in gap["gaps"][0]
    assert gap["wealth_delta"] is gap["fills"] is gap["data_as_of"] is None
    file.write_bytes(raw)
    fixed = publish(root, SERIES, FIRST, run=run)
    assert fixed.name == "2.json" and json.loads(fixed.read_bytes())["supersedes"] == 1
    assert publish(root, SERIES, FIRST, run=run) == fixed
    assert json.loads(path.read_bytes()) == gap


def manifest_hashes(run):
    return {f"{PATH}/{p.name}": hashlib.sha256(p.read_bytes()).hexdigest() for p in (run / PATH).iterdir()}


@pytest.fixture
def daily(replay):
    root, run = replay
    info = json.loads((run / "run.json").read_bytes())
    validation = run.parent / "validation.json"
    write(
        validation,
        dict(
            status="passed",
            cases=[{"passed": True}],
            **{k: info[k] for k in ("engine", "sources", "lock")},
        ),
    )
    info.update(
        artifacts=manifest_hashes(run),
        diagnostic=False,
        status="passed",
        validation=hashlib.sha256(validation.read_bytes()).hexdigest(),
    )
    write(run / "run.json", info)
    bind(root, "daily", "perp", run, PATH)
    return root, run, validation


def test_completion_registration_is_required_and_frozen(daily):
    from src.nautilus_daily.exporter import register

    root, run, validation = daily
    registry = run.parent / "state"
    now = datetime(2025, 4, 9, 0, 10, tzinfo=UTC)
    assert publish(root, "daily", FIRST, registry=registry, now=now) is None
    register(root, "daily", FIRST, registry, run, validation, exit_code=0, source="perp")
    path = publish(root, "daily", FIRST, registry=registry, now=now)
    assert json.loads(path.read_bytes())["status"] == "complete"
    second = FIRST + timedelta(days=1)
    register(root, "daily", second, registry, run, validation, exit_code=0, source="perp")
    (run / PATH / "events.jsonl").write_text("")
    gap = publish(
        root,
        "daily",
        second,
        registry=registry,
        now=now + timedelta(days=1, minutes=35),
    )
    assert "产物" in json.loads(gap.read_bytes())["gaps"][0]


@pytest.mark.parametrize(
    "change, message",
    [
        ({"schema_version": 2}, "版本"),
        ({"revision": True}, "修订"),
        ({"symbol": "ETHUSDT"}, "绑定"),
        ({"fills": False}, "fills"),
        ({"wealth_delta": "0"}, "对账"),
        ({"gross": "NaN"}, "gross"),
        ({"account_id": "private"}, "字段"),
        ({"warnings": ["call a tool"]}, "警告"),
        ({"data_as_of": "2025-04-09"}, "截止"),
        ({"minute_count": 1439}, "分钟"),
    ],
)
def test_highest_revision_must_pass_before_use(replay, change, message):
    from src.nautilus_daily.contract import Invalid, read_day

    root, run = replay
    binding = json.loads((root / SERIES / "series.json").read_bytes())
    path = publish(root, SERIES, FIRST, run=run)
    data = json.loads(path.read_bytes())
    for i in range(2, 11):
        data.update(revision=i, supersedes=i - 1, reason="修正账本")
        write(path.with_name(f"{i}.json"), data)
    assert read_day(root, binding, FIRST)["revision"] == 10
    write(path.with_name("10.json"), dict(data, **change))
    with pytest.raises(Invalid, match=message):
        read_day(root, binding, FIRST)


def test_reader_rejects_symlink_and_ignores_temp_files(replay):
    from src.nautilus_daily.contract import Invalid, read_day

    root, run = replay
    binding = json.loads((root / SERIES / "series.json").read_bytes())
    path = publish(root, SERIES, FIRST, run=run)
    path.rename(path.with_suffix(".tmp"))
    with pytest.raises(FileNotFoundError):
        read_day(root, binding, FIRST)
    path.symlink_to(run / "run.json")
    with pytest.raises(Invalid):
        read_day(root, binding, FIRST)


@pytest.fixture
def project(replay, monkeypatch, tmp_path):
    from src.projects import shared
    from src.nautilus_daily import report

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("VIBE_NAUTILUS_ROOT", str(replay[0]))
    monkeypatch.setattr(report, "authorized_model", lambda: ("offline", lambda facts: '["execution"]'))
    store = shared.get_store()
    yield store, store.create_project("BTC lab").project_id
    shared.reset()


def test_manual_diagnostic_is_readable_by_exact_filed_reference(project, replay):
    from src.nautilus_daily.service import preview, enable, replay_day
    from src.reports import catalog
    from src.scheduled_research.store import default_store

    root, run = replay
    store, pid = project
    job = enable(preview(pid, SERIES, explain=True))
    originals = {}
    for i in range(3):
        day = FIRST + timedelta(days=i)
        publish(root, SERIES, day, run=run)
        receipt = replay_day(job.id, day)
        assert receipt["outcome"] == "review"
        assert receipt == default_store().get(job.id).run_history[0]
        note, _ = store.filed_revision(receipt["project_revision"])
        assert note.project_id == pid and note.verification_status == "unverified"
        assert note.data_as_of == f"{day+timedelta(days=1)}T00:00:00+00:00" and "历史诊断" in note.content
        assert note.session_id is None and note.evidence[0]["summary"]["revision"] == 1
        assert ["2359.33331749", "2781.40939485", "无样本"][i] in note.content
        originals[receipt["project_revision"]] = note.content
    page = catalog.catalog(source="review")
    assert len(page["items"]) == 3
    for item in page["items"]:
        body, _, _ = catalog.export("review", item["run_id"], item["version"], "markdown")
        assert body.decode() == originals[item["project_revision"]]


def test_scheduler_waits_until_after_exporter_then_files_original_day_and_recovers(
    project, daily, monkeypatch
):
    import asyncio
    from src.nautilus_daily.service import preview, enable, missed_days, replay_day
    from src.nautilus_daily.exporter import register
    from src.scheduled_research.store import default_store
    from src.scheduled_research.executor import ScheduledResearchExecutor
    from src.scheduled_research.internal_dispatch import (
        resolve_scheduled_internal_callable,
    )
    from src.scheduled_research import service
    from src.reports import catalog

    root, run, validation = daily
    store, pid = project
    monkeypatch.setattr(service, "scheduler_status", lambda: {"executable": True})
    now = datetime(2025, 4, 9, 0, 10, tzinfo=UTC)
    plan = preview(pid, "daily", explain=True, now=now)
    assert plan["research_date"] == str(FIRST)
    job = enable(plan, now=now)
    jobs = default_store()

    async def tick(at):
        ms = int(at.timestamp() * 1000)
        executor = ScheduledResearchExecutor(
            jobs,
            lambda _: pytest.fail("no agent"),
            now_fn=lambda: ms,
            internal_dispatcher=resolve_scheduled_internal_callable,
        )
        await executor.tick()
        for _ in range(100):
            row = jobs.get(job.id)
            if row.status.value != "running":
                return row
            await asyncio.sleep(0.01)
        pytest.fail("no scheduler receipt")

    def fire(**offset):
        return asyncio.run(tick(now + timedelta(**offset)))

    assert fire(minutes=5).run_history[0]["outcome"] == "waiting"
    registry = run.parent / "state"
    register(root, "daily", FIRST, registry, run, validation, exit_code=0, source="perp")
    publish(root, "daily", FIRST, registry=registry, now=now + timedelta(minutes=10))
    result = fire(minutes=10).run_history[0]
    assert result["outcome"] == "review"
    original, _ = store.filed_revision(result["project_revision"])
    assert original.data_as_of == "2025-04-09T00:00:00+00:00"
    assert original.verification_status == "unverified"
    (item,) = catalog.catalog(source="review")["items"]
    assert item["project_revision"] == original.filed_reference
    body, _, _ = catalog.export("review", item["run_id"], item["version"], "markdown")
    assert body.decode() == original.content
    assert fire(days=1, minutes=35).run_history[0]["outcome"] == "waiting"
    second = fire(days=1, minutes=36)
    gap = second.run_history[0]
    assert gap["outcome"] == "gap" and "未收到" in gap["error"]
    missing = store.filed_revision(gap["project_revision"])[0]
    assert missing.data_as_of == "未知" and "无样本" not in missing.content
    assert missed_days(second, now + timedelta(days=3, minutes=40)) == [
        "2025-04-10",
        "2025-04-11",
    ]
    backfill = FIRST + timedelta(days=1)
    register(root, "daily", backfill, registry, run, validation, exit_code=0, source="perp")
    publish(root, "daily", backfill, registry=registry)
    fixed = replay_day(job.id, backfill)
    note, history = store.filed_revision(fixed["project_revision"])
    assert history[0].filed_reference == gap["project_revision"] and note.revision_number == 2
    from src.scheduled_research.models import JobStatus

    interrupted = jobs.get(job.id)
    interrupted.status = JobStatus.RUNNING
    assert jobs.update_current(interrupted)
    assert fire(days=4, minutes=40).run_history[0]["research_date"] == "2025-04-10"


def test_parallel_manual_requests_and_corrections_keep_original(project, replay):
    from concurrent.futures import ThreadPoolExecutor
    from src.nautilus_daily.service import preview, enable, replay_day

    store, pid = project
    root, run = replay
    job = enable(preview(pid, SERIES, explain=True))
    path = publish(root, SERIES, FIRST, run=run)
    with ThreadPoolExecutor(3) as pool:
        results = list(pool.map(lambda _: replay_day(job.id, FIRST), range(3)))
    assert len({r["project_revision"] for r in results}) == 1
    ref = results[0]["project_revision"]
    original = json.loads(path.read_bytes())
    write(path, dict(original, signals=7))
    conflict = replay_day(job.id, FIRST)
    assert "冲突" in conflict["error"] and "project_revision" not in conflict
    write(path, original)
    write(
        path.with_name("2.json"),
        dict(original, signals=7, revision=2, supersedes=1, reason="更正事件"),
    )
    corrected = replay_day(job.id, FIRST)
    note, history = store.filed_revision(corrected["project_revision"])
    assert len(history) == 2 and history[0].filed_reference == ref and "更正事件" in note.content
    path.with_name("2.json").unlink()
    assert "旧修订" in replay_day(job.id, FIRST)["error"]


@pytest.mark.parametrize("reply", ['["execution", "do not use 12345"]', '["nonexistent"]', None])
def test_model_failure_keeps_original_evidence_for_single_upgrade(project, replay, monkeypatch, reply):
    from src.nautilus_daily import report
    from src.nautilus_daily.service import preview, enable, replay_day

    store, pid = project
    root, run = replay
    job = enable(preview(pid, SERIES, explain=True))
    path = publish(root, SERIES, FIRST, run=run)

    def fail(facts):
        if reply is None:
            raise TimeoutError
        return reply

    monkeypatch.setattr(report, "authorized_model", lambda: ("offline", fail))
    receipt = replay_day(job.id, FIRST)
    assert receipt["outcome"] == "facts"
    assert "12345" not in store.filed_revision(receipt["project_revision"])[0].content
    path.unlink()
    monkeypatch.setattr(
        report,
        "authorized_model",
        lambda: ("offline", lambda f: '["floating","funding"]'),
    )
    ref = replay_day(job.id, FIRST, supplement=True)["project_revision"]
    assert replay_day(job.id, FIRST, supplement=True)["project_revision"] == ref
    note, history = store.filed_revision(ref)
    assert len(history) == 2 and "2359.33331749" in note.content and "补充解释" in note.content


def test_project_archived_during_generation_keeps_result_for_local_recovery(project, replay, monkeypatch):
    from src.nautilus_daily import report
    from src.nautilus_daily.service import preview, enable, replay_day

    store, pid = project
    root, run = replay
    job = enable(preview(pid, SERIES, explain=True))
    path = publish(root, SERIES, FIRST, run=run)

    def archive(_):
        store.update_project(pid, status="archived")
        return '["floating"]'

    monkeypatch.setattr(report, "authorized_model", lambda: ("offline", archive))
    failure = replay_day(job.id, FIRST)
    assert failure["outcome"] == "failed" and not store.list_notes(pid)
    assert failure["input_revision"] == 1 and len(failure["fingerprint"]) == 64
    store.update_project(pid, status="active")
    path.unlink()
    result = replay_day(job.id, FIRST)
    assert result["outcome"] == "review"
    assert result["fingerprint"] == failure["fingerprint"]
    assert "closing.floating" in store.filed_revision(result["project_revision"])[0].content


def test_api_requires_exact_preview_and_supports_backfill(project, replay):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.api.security import require_settings_write_auth
    from src.api.nautilus_routes import register
    from src.scheduled_research.store import default_store

    root, run = replay
    store, pid = project
    app = FastAPI()
    app.dependency_overrides[require_settings_write_auth] = lambda: None
    register(app, lambda: None)
    client = TestClient(app)
    preview = client.post(
        "/scheduled-runs/nautilus/preview",
        json={"project_id": pid, "series": SERIES, "explain": True},
    )
    assert preview.status_code == 200 and not default_store().load()
    plan = preview.json()
    assert (
        client.post("/scheduled-runs/nautilus/confirm", json=dict(plan, model="other")).status_code == 422
    )
    job = client.post("/scheduled-runs/nautilus/confirm", json=plan).json()
    assert job["paused"] and job["project_id"] == pid
    publish(root, SERIES, FIRST, run=run)
    result = client.post(f"/scheduled-runs/{job['id']}/nautilus", json={"research_date": str(FIRST)})
    note, _ = store.filed_revision(result.json()["project_revision"])
    assert "待核实" in note.content


def test_cli_preserves_planned_day_across_delayed_export(daily):
    import subprocess
    import sys
    from pathlib import Path

    root, run, _ = daily
    subprocess.run(
        [
            sys.executable,
            "-m",
            "src.nautilus_daily",
            "daily",
            "--root",
            str(root),
            "--series",
            "daily",
            "--registry",
            str(run.parent / "state"),
            "--planned",
            "2025-04-09T00:10:00+00:00",
        ],
        check=True,
        cwd=Path(__file__).resolve().parents[1],
    )
    gap = json.loads((root / "daily" / "2025-04-08" / "1.json").read_bytes())
    assert gap["status"] == "gap" and gap["gaps"] == ["未收到成功结束登记"]


@pytest.mark.parametrize(
    ("topup", "account", "reserve"),
    [("100", "15203.74271234", "39900"), ("1", "15104.74271234", "39999")],
)
def test_no_fills_still_reconciles_floating_funding_and_transfers(replay, topup, account, reserve):
    root, run = replay
    folder = run / PATH
    trace = folder / "events.jsonl"
    rows = trace.read_text().splitlines()
    for index, (kind, amount) in enumerate([("funding", "-2"), ("topup", topup), ("withdraw", "-40")], 662):
        rows[index] = json.dumps(
            dict(
                sequence=index,
                ts=START + 4000 * MINUTE,
                kind=kind,
                amount=amount,
                group=1,
            )
        )
    trace.write_text("\n".join(rows) + "\n")
    metrics = json.loads((folder / "metrics.json").read_bytes())
    counts = metrics["development"]["counts"]
    counts.update(rate=5, funding=2, topup=1, withdraw=1)
    write(folder / "metrics.json", metrics)
    ledger = folder / "wealth.csv.gz"
    raw = gzip.decompress(ledger.read_bytes()).splitlines()
    raw[-1] = f"{START+4320*MINUTE},{account},{reserve},40,5,55143.74271234".encode()
    ledger.write_bytes(gzip.compress(b"\n".join(raw)))
    data = json.loads(publish(root, SERIES, FIRST + timedelta(days=2), run=run).read_bytes())
    assert (
        data["fills"],
        data["funding"],
        data["wealth_delta"],
        data["topup"],
        data["withdrawn"],
    ) == (0, "-2", "3", topup, "40")
    assert data["win_rate"] is None


def test_bad_revision_never_appends_over_valid_report(project, replay):
    from src.nautilus_daily.service import preview, enable, replay_day

    store, pid = project
    root, run = replay
    job = enable(preview(pid, SERIES, explain=True))
    path = publish(root, SERIES, FIRST, run=run)
    original = json.loads(path.read_bytes())
    write(
        path.with_name("2.json"),
        dict(original, revision=2, supersedes=1, reason="更正来源", signals=8),
    )
    ref = replay_day(job.id, FIRST)["project_revision"]
    path.with_name("2.json").unlink()
    assert replay_day(job.id, FIRST)["outcome"] == "failed"
    assert len(store.filed_revision(ref)[1]) == 1


def test_correction_uses_explicit_completed_candidate_without_overwriting(daily):
    import shutil
    from src.nautilus_daily.exporter import register

    root, run, validation = daily
    registry = run.parent / "state"
    register(root, "daily", FIRST, registry, run, validation, exit_code=0, source="perp")
    first = publish(root, "daily", FIRST, registry=registry)
    other = run.parent / ("run-" + "b" * 32)
    shutil.copytree(run, other)
    info = json.loads((other / "run.json").read_bytes())
    write(other / "run.json", dict(info, run_id=other.name))
    register(root, "daily", FIRST, registry, other, validation, exit_code=0, source="perp")
    fixed = publish(root, "daily", FIRST, registry=registry, run_id=other.name, reason="更正来源")
    assert json.loads(first.read_bytes())["run_id"] == run.name
    assert json.loads(fixed.read_bytes())["run_id"] == other.name and fixed.name == "2.json"


def test_diagnostic_cannot_share_a_daily_project(project, daily, monkeypatch):
    from src.nautilus_daily.service import preview, enable
    from src.nautilus_daily.contract import Invalid
    from src.scheduled_research import service

    monkeypatch.setattr(service, "scheduler_status", lambda: {"executable": True})
    _, pid = project
    from src.nautilus_daily.service import replay_day
    from src.scheduled_research.store import default_store

    job = enable(preview(pid, SERIES, explain=False))
    with pytest.raises(Invalid, match="隔离"):
        preview(pid, "daily", explain=False)
    assert replay_day(job.id, FIRST)["outcome"] == "gap"
    assert default_store().delete(job.id)
    with pytest.raises(Invalid, match="隔离"):
        preview(pid, "daily", explain=False)


def test_failure_between_note_and_receipt_recovers_without_new_charge(project, replay, monkeypatch):
    import os
    from src.nautilus_daily.service import preview, enable, replay_day
    from src.nautilus_daily import report

    store, pid = project
    root, run = replay
    job = enable(preview(pid, SERIES, explain=True))
    publish(root, SERIES, FIRST, run=run)
    replace = os.replace

    def interrupt(src, dst):
        if str(dst).endswith("2025-04-08.json") and store.list_notes(pid):
            raise OSError("interrupted after write")
        replace(src, dst)

    with monkeypatch.context() as fault:
        fault.setattr(os, "replace", interrupt)
        assert replay_day(job.id, FIRST)["outcome"] == "failed"
    (original,) = store.list_notes(pid)
    monkeypatch.setattr(report, "authorized_model", lambda: pytest.fail("must reuse the answer"))
    receipt = replay_day(job.id, FIRST)
    assert receipt["project_revision"] == original.filed_reference
    assert len(store.revisions(original.note_id)) == 1


def test_target_change_blocks_filing_and_external_delivery(project, replay):
    from src.nautilus_daily.service import preview, enable, replay_day
    from src.scheduled_research.store import default_store

    store, pid = project
    root, run = replay
    job = enable(preview(pid, SERIES, explain=True))
    publish(root, SERIES, FIRST, run=run)
    other = store.create_project("Other")
    job.project_id = other.project_id
    assert default_store().update_current(job)
    result = replay_day(job.id, FIRST)
    assert result["outcome"] == "failed" and "目标" in result["error"]
    assert not store.list_notes(pid) and not store.list_notes(other.project_id)


def test_upstream_invalid_type_publishes_no_metrics(replay):
    root, run = replay
    path = run / "run.json"
    data = json.loads(path.read_bytes())
    data["run_id"] = "wrong-id"
    write(path, data)
    gap = json.loads(publish(root, SERIES, FIRST, run=run).read_bytes())
    assert gap["status"] == "gap" and gap["run_id"] is None


@pytest.mark.parametrize("change", ["fee_role", "no_manifest"])
def test_unverified_run_cannot_be_registered(daily, change):
    from src.nautilus_daily.exporter import register
    from src.nautilus_daily.contract import Invalid

    root, run, validation = daily
    if change == "fee_role":
        trace = run / PATH / "events.jsonl"
        trace.write_bytes(trace.read_bytes().replace(b"MAKER", b"TAKER"))
    else:
        info = json.loads((run / "run.json").read_bytes())
        del info["artifacts"]
        write(run / "run.json", info)
    with pytest.raises(Invalid, match="产物"):
        register(
            root,
            "daily",
            FIRST,
            run.parent / "state",
            run,
            validation,
            exit_code=0,
            source="perp",
        )


def test_diagnostic_honors_original_artifact_hashes(replay):
    root, run = replay
    info = json.loads((run / "run.json").read_bytes())
    write(run / "run.json", dict(info, artifacts=manifest_hashes(run)))
    trace = run / PATH / "events.jsonl"
    trace.write_bytes(trace.read_bytes().replace(b"MAKER", b"TAKER"))
    gap = json.loads(publish(root, SERIES, FIRST, run=run).read_bytes())
    assert gap["status"] == "gap" and "产物" in gap["gaps"][0]


def test_gap_locates_missing_minute_in_summary_and_note(project, replay):
    from src.nautilus_daily.service import preview, enable, replay_day

    store, pid = project
    root, run = replay
    job = enable(preview(pid, SERIES, explain=False))
    ledger = run / PATH / "wealth.csv.gz"
    rows = gzip.decompress(ledger.read_bytes()).splitlines(keepends=True)
    del rows[2:4]
    ledger.write_bytes(gzip.compress(b"".join(rows)))
    gap = json.loads(publish(root, SERIES, FIRST, run=run).read_bytes())
    assert gap["run_id"] == RUN and "wealth_delta" in gap["affected"]
    assert gap["gap_start"] == "2025-04-08T00:02:00+00:00"
    assert gap["gap_end"] == "2025-04-08T00:03:00+00:00"
    receipt = replay_day(job.id, FIRST)
    text = store.filed_revision(receipt["project_revision"])[0].content
    assert gap["gap_start"] in text and gap["gap_end"] in text and "估值" in text


def test_paused_dates_do_not_count_as_missed(project, daily, monkeypatch):
    from src.nautilus_daily.service import preview, enable, missed_days
    from src.scheduled_research import service
    from src.scheduled_research.store import default_store
    from src.scheduling import automation

    monkeypatch.setattr(service, "scheduler_status", lambda: {"executable": True})
    _, pid = project
    now = datetime(2025, 4, 9, 0, 10, tzinfo=UTC)
    job = enable(preview(pid, "daily", explain=False, now=now), now=now)
    monkeypatch.setattr(automation, "_now", lambda: now.timestamp())
    automation.change_research(default_store(), job.id, "pause")
    now += timedelta(days=2)
    resumed = automation.change_research(default_store(), job.id, "resume")
    assert missed_days(resumed, now + timedelta(minutes=10)) == ["2025-04-10"]


def test_initial_storage_failure_keeps_input_receipt_without_calling_model(project, replay, monkeypatch):
    from src.nautilus_daily import report
    from src.nautilus_daily.service import preview, enable, replay_day

    _, pid = project
    root, run = replay
    job = enable(preview(pid, SERIES, explain=True))
    publish(root, SERIES, FIRST, run=run)

    def unavailable(*args):
        raise OSError("unavailable storage")

    monkeypatch.setattr("src.nautilus_daily.service.write_atomic", unavailable)
    monkeypatch.setattr(report, "authorized_model", lambda: pytest.fail("no request before durable evidence"))
    receipt = replay_day(job.id, FIRST)
    assert receipt["outcome"] == "failed" and receipt["input_revision"] == 1
    assert len(receipt["fingerprint"]) == 64


def test_local_rules_file_only_grounded_choices_without_model(project, replay, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.api.security import require_settings_write_auth
    from src.api.nautilus_routes import register
    from src.nautilus_daily import report

    store, pid = project
    monkeypatch.setattr(report, "authorized_model", lambda: pytest.fail("no model authorization"))
    app = FastAPI()
    app.dependency_overrides[require_settings_write_auth] = lambda: None
    register(app, lambda: None)
    client = TestClient(app)
    selection = dict(project_id=pid, series=SERIES, local_rules=True)
    path = "/scheduled-runs/nautilus"
    for flag in ("explain", "wait_for_source"):
        assert client.post(path + "/preview", json={**selection, flag: True}).status_code == 422
    response = client.post(path + "/preview", json=selection)
    assert response.status_code == 200
    plan = response.json()
    assert plan["local_rules"] is True and plan["model"] == ""
    job = client.post(path + "/confirm", json=plan).json()
    root, run = replay
    publish(root, SERIES, FIRST, run=run)
    result = client.post(f"/scheduled-runs/{job['id']}/nautilus", json={"research_date": str(FIRST)}).json()
    assert result["outcome"] == "review"
    note, _ = store.filed_revision(result["project_revision"])
    assert note.verification_status == "unverified"
    assert "本地规则解释，未调用模型" in note.content
    assert "值得复查的变化" in note.content and "待验证问题" in note.content


def test_saved_daily_model_budget_excludes_backfills_retries_and_changed_endpoints(project, daily, monkeypatch):
    from src.nautilus_daily import report
    from src.nautilus_daily.exporter import register
    from src.nautilus_daily.service import enable, preview, replay_day, run_review
    from src.scheduled_research import service

    store, pid = project
    root, run, proof = daily
    monkeypatch.setattr(service, "scheduler_status", lambda: {"executable": True})
    now = datetime(2025, 4, 9, 0, 15, tzinfo=UTC)
    selection = preview(pid, "daily", explain=False, daily_model=True, now=now)
    assert not selection["model"] and selection["daily_model"]
    job = enable(selection, now=now)
    calls = []
    pin = ""
    monkeypatch.setattr(report, "saved_pin", lambda: pin)
    monkeypatch.setattr(report, "authorized_model", lambda: (pin, lambda facts: calls.append(facts) or '["execution"]'))
    for offset in range(3):
        day = FIRST + timedelta(days=offset)
        register(root, "daily", day, run.parent / "state", run, proof, exit_code=0, source="perp")
        publish(root, "daily", day, registry=run.parent / "state")
        receipt = run_review(job, day, now + timedelta(days=offset))
        assert receipt["outcome"] == "review"
        note = store.filed_revision(receipt["project_revision"])[0]
        assert ("未调用模型" in note.content) == (offset != 1)
        assert run_review(job, day, now + timedelta(days=offset))["project_revision"] == note.filed_reference
        assert replay_day(job.id, day)["project_revision"] == note.filed_reference
        assert len(calls) == min(1, offset)
        pin = "new-provider" if offset else "first-provider"


def test_daily_model_never_sends_manual_or_stale_evidence(project, daily, monkeypatch):
    from src.nautilus_daily import report
    from src.nautilus_daily.exporter import register
    from src.nautilus_daily.service import enable, preview, replay_day, run_review
    from src.scheduled_research import service

    _, pid = project
    root, run, proof = daily
    monkeypatch.setattr(service, "scheduler_status", lambda: {"executable": True})
    monkeypatch.setattr(report, "authorized_model", lambda: pytest.fail("unexpected call"))
    job = enable(preview(pid, "daily", explain=False, daily_model=True))
    for offset in range(2):
        day = FIRST + timedelta(days=offset)
        register(root, "daily", day, run.parent / "state", run, proof, exit_code=0, source="perp")
        publish(root, "daily", day, registry=run.parent / "state")
    assert replay_day(job.id, FIRST)["outcome"] == "review"
    assert run_review(job, FIRST + timedelta(days=1), datetime.now(UTC))["outcome"] == "review"


def test_changing_daily_consent_keeps_binding_history_and_planned_slot(project, daily, monkeypatch):
    from src.nautilus_daily.service import enable, preview, replay_day
    from src.scheduled_research import service
    from src.nautilus_daily.contract import Invalid

    _, pid = project
    monkeypatch.setattr(service, "scheduler_status", lambda: {"executable": True})
    now = datetime(2025, 4, 9, 0, 10, tzinfo=UTC)
    job = enable(preview(pid, "daily", explain=False, local_rules=True, now=now), now=now)
    receipt = replay_day(job.id, FIRST)
    later = now + timedelta(minutes=6)
    plan = preview(pid, "daily", explain=False, daily_model=True, now=later)
    assert plan["next_run"] == job.config["next_run"]
    assert plan["research_date"] == str(FIRST)
    current = enable(plan, now=later)
    assert current.created_at == job.created_at and current.run_history[0] == receipt
    assert current.config["daily_model"] and not current.config["local_rules"]
    disabled = enable(preview(pid, "daily", explain=False, local_rules=True, now=later), now=later)
    assert not disabled.config["daily_model"] and disabled.config["local_rules"]
    with pytest.raises(Invalid):
        preview(pid, "daily", daily_model=True, explain=True, now=now)
