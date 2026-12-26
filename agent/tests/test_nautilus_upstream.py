"""Exercise the v2 process handoff with a synthetic, offline producer."""

import json
import os
import sys
from datetime import UTC, datetime, timedelta

import pytest

from src.nautilus_daily.exporter import publish

from .test_nautilus_daily import FIRST, PATH, daily as daily, project as project, replay as replay


PRODUCER = """
import os
import signal
import sys

source, target, code = sys.argv[1:]
print(target, flush=True)
os.rename(source, target)
with open(target + '.starts', 'a') as log:
    log.write(os.getenv("NAUTILUS_RESEARCH_DATE", "missing") + "\\n")
print("completed")
if int(code) < 0:
    signal.raise_signal(-int(code))
sys.exit(int(code))
"""


@pytest.fixture
def producer(daily):
    root, run, proof = daily
    registry = run.parent / "private" / "registry"
    runs = run.parent / "private runs"
    runs.mkdir()
    target = runs / run.name

    def invoke(*options, date="2025-04-08T20:10:00-04:00", code=0, existing=False, series="btc", source="perp"):
        from src.nautilus_daily.upstream import main

        return main(
            [
                "--root",
                str(root),
                "--registry",
                str(registry),
                "--runs",
                str(runs),
                "--series",
                series,
                "--source",
                source,
                "--validation",
                str(proof),
                "--planned",
                date,
                *options,
                "--",
                sys.executable,
                "-I",
                "-c",
                PRODUCER,
                str(target if existing else run),
                str(target),
                str(code),
            ]
        )

    return invoke, root, registry, target


def test_first_success_dispatches_and_files_the_planned_utc_day(producer, project, monkeypatch):
    from src.nautilus_daily.dispatch import dispatch
    from src.nautilus_daily.service import enable, preview, scheduled
    from src.reports import catalog
    from src.scheduled_research import service

    invoke, root, registry, target = producer
    store, pid = project
    due = datetime(2025, 4, 9, 0, 10, tzinfo=UTC)
    assert dispatch(root, "btc", registry, now=due - timedelta(minutes=5), enable=True) == []
    assert invoke("--bind-path", PATH) == 0
    assert target.with_suffix(".starts").read_text() == "2025-04-08\n"
    receipt = json.loads((registry / "btc" / str(FIRST) / f"{target.name}.json").read_bytes())
    assert receipt["run"] == str(target.resolve())
    assert receipt["validation_hash"] == json.loads((target / "run.json").read_bytes())["validation"]
    (published,) = dispatch(root, "btc", registry, now=due)
    summary = json.loads(published.read_bytes())
    assert summary["status"] == "complete" and summary["wealth_delta"] == "2359.33331749"

    monkeypatch.setattr(service, "scheduler_status", lambda: {"executable": True})
    job = enable(preview(pid, "btc", explain=True, now=due), now=due)
    scheduled(job, int((due + timedelta(minutes=5)).timestamp() * 1000))
    result = job.run_history[0]
    assert result["outcome"] == "review" and result["research_date"] == str(FIRST)
    note, _ = store.filed_revision(result["project_revision"])
    assert note.project_id == pid and note.data_as_of == "2025-04-09T00:00:00+00:00"
    assert note.evidence[0]["summary"] == summary and note.verification_status == "unverified"
    (item,) = catalog.catalog(source="review")["items"]
    assert item["project_revision"] == result["project_revision"]
    body, _, _ = catalog.export("review", item["run_id"], item["version"], "markdown")
    assert body.decode() == note.content and "2359.33331749" in note.content


def test_old_run_cannot_be_claimed_by_a_new_successful_exit(daily, producer):
    invoke, root, registry, target = producer
    daily[1].rename(target)
    with pytest.raises(SystemExit, match="2"):
        invoke("--bind-path", PATH, existing=True)
    assert not list(registry.rglob("*.json")) and not (root / "btc").exists()


@pytest.mark.parametrize("series,source", [("btc", "perp"), ("daily", "bad/source"), ("daily", "other")])
def test_invalid_binding_is_refused_before_starting_the_supplier(producer, series, source):
    invoke, _, registry, target = producer
    with pytest.raises(SystemExit, match="2"):
        invoke(series=series, source=source)
    assert not target.exists() and not registry.exists()


def test_successful_day_cannot_start_a_second_supplier(producer):
    invoke, _, registry, target = producer
    assert invoke("--bind-path", PATH) == 0
    receipt = registry / "btc" / str(FIRST) / f"{target.name}.json"
    before = receipt.read_bytes()
    with pytest.raises(SystemExit, match="2"):
        invoke(existing=True)
    assert target.with_suffix(".starts").read_text() == "2025-04-08\n"
    assert receipt.read_bytes() == before


def test_lost_registration_requires_manual_recovery_without_another_run(producer, daily, monkeypatch):
    from src.nautilus_daily.exporter import register

    invoke, root, registry, target = producer

    def disk_full(*args):
        raise OSError(f"private storage full at {registry}")

    with monkeypatch.context() as failure:
        failure.setattr(os, "link", disk_full)
        with pytest.raises(SystemExit, match="2"):
            invoke(series="daily")
    with pytest.raises(SystemExit, match="2"):
        invoke(series="daily", existing=True)
    assert target.with_suffix(".starts").read_text() == "2025-04-08\n"
    cutoff = datetime(2025, 4, 9, 0, 45, tzinfo=UTC)
    assert publish(root, "daily", FIRST, registry=registry, now=cutoff - timedelta(minutes=5)) is None
    gap = publish(root, "daily", FIRST, registry=registry, now=cutoff)
    assert json.loads(gap.read_bytes())["gaps"] == ["上游已尝试，结束登记未完成"]
    assert str(registry) not in gap.read_text() and "storage full" not in gap.read_text()
    register(root, "daily", FIRST, registry, target, daily[2], exit_code=0, source="perp")
    fixed = json.loads(publish(root, "daily", FIRST, registry=registry).read_bytes())
    assert fixed["status"] == "complete" and fixed["supersedes"] == 1


@pytest.mark.parametrize("planned", ["2025-04-09T00:10:00", "2099-04-09T00:10:00Z", "next_close"])
def test_invalid_or_unclosed_day_does_not_consume_a_run(producer, planned):
    invoke, _, _, target = producer
    if planned == "next_close":
        planned = f"{datetime.now(UTC).date() + timedelta(days=1)}T00:10:00Z"
    with pytest.raises(SystemExit, match="2"):
        invoke("--bind-path", PATH, date=planned)
    assert not target.exists()


def test_unwritable_receipt_never_exposes_an_initial_binding(producer):
    invoke, root, registry, _ = producer
    (registry / "btc").mkdir(parents=True)
    (registry / "btc" / str(FIRST)).symlink_to(root, target_is_directory=True)
    with pytest.raises(SystemExit, match="2"):
        invoke("--bind-path", PATH)
    assert not (root / "btc").exists()


@pytest.mark.parametrize("code, status", [(7, 7), (-15, 143)])
def test_failed_or_interrupted_supplier_never_registers_a_passed_manifest(producer, code, status):
    invoke, root, registry, target = producer
    assert invoke("--bind-path", PATH, code=code) == status
    assert json.loads((target / "run.json").read_bytes())["status"] == "passed"
    assert not list(registry.rglob("*.json")) and not (root / "btc").exists()
    with pytest.raises(SystemExit, match="2"):
        invoke("--bind-path", PATH, existing=True)
    assert target.with_suffix(".starts").read_text() == "2025-04-08\n"


def test_failed_producer_emits_a_specific_gap_after_the_window(producer):
    from src.nautilus_daily.dispatch import dispatch

    invoke, root, registry, _ = producer
    assert invoke(series="daily", code=7) == 7
    (marker,) = registry.glob("*.attempt")
    assert marker.stat().st_mode & 0o077 == 0 and not list(root.rglob("*.attempt"))
    due = datetime(2025, 4, 9, 0, 10, tzinfo=UTC)
    assert dispatch(root, "daily", registry, now=due, enable=True) == []
    (published,) = dispatch(root, "daily", registry, now=due + timedelta(minutes=35))
    summary = json.loads(published.read_bytes())
    assert summary["gaps"] == ["研究未成功结束"] and summary["wealth_delta"] is None


@pytest.mark.parametrize("fault", ["wrong_day", "diagnostic", "invalid_proof", "changed_artifact"])
def test_initial_registration_checks_original_evidence_before_binding(producer, daily, fault):
    invoke, root, registry, _ = producer
    _, run, proof = daily
    if fault == "diagnostic":
        manifest = run / "run.json"
        info = dict(json.loads(manifest.read_bytes()), diagnostic=True, status="diagnostic")
        manifest.write_text(json.dumps(info))
    elif fault == "invalid_proof":
        proof.write_text("{}")
    elif fault == "changed_artifact":
        (run / PATH / "events.jsonl").write_text("")
    date = "2025-04-08T00:10:00Z" if fault == "wrong_day" else "2025-04-09T00:10:00Z"
    with pytest.raises(SystemExit, match="2"):
        invoke("--bind-path", PATH, date=date)
    assert not list(registry.rglob("*.json")) and not (root / "btc").exists()


def test_existing_series_routes_a_normal_run_without_rebinding(producer):
    invoke, root, registry, _ = producer
    registry.mkdir(parents=True)
    file = root / "daily" / "series.json"
    original = file.read_bytes()
    assert invoke(series="daily") == 0
    assert file.read_bytes() == original
    assert json.loads(publish(root, "daily", FIRST, registry=registry).read_bytes())["status"] == "complete"


def test_incomplete_setup_reports_all_required_options(capsys):
    from src.nautilus_daily.upstream import main

    with pytest.raises(SystemExit, match="2"):
        main([])
    error = capsys.readouterr().err.splitlines()[-1]
    for name in ("root", "registry", "series", "source", "runs", "validation", "planned"):
        assert f"--{name}" in error


def test_explicit_command_required_and_argument_free_executable_preserves_failure(daily, tmp_path):
    from src.nautilus_daily.upstream import main

    root, run, proof = daily
    registry = tmp_path / "registry"
    script = tmp_path / "failed-supplier"
    script.write_text(f"#!{sys.executable}\nraise SystemExit(1)\n")
    script.chmod(0o700)
    options = [
        "--root", str(root), "--registry", str(registry), "--runs", str(run.parent),
        "--series", "daily", "--source", "perp", "--validation", str(proof),
        "--planned", "2025-04-09T00:10:00Z",
    ]
    with pytest.raises(SystemExit, match="2"):
        main([*options, "--"])
    assert main([*options, "--", str(script)]) == 1
    assert not list(registry.rglob("*.json"))
