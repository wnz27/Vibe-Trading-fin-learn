"""A09. Replay a real overnight position and a late public book in isolated v2."""

import json
import os
import subprocess
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from src.nautilus_daily import exporter, okx, okx_books, okx_daily
from src.nautilus_daily.contract import DAY, Record, fingerprint, read_binding, read_day

if __name__ == "__main__":
    # The independent v2 suite owns the "tests" package during upstream validation.
    import evidence_daily_sample as sample
else:
    from tests import evidence_daily_sample as sample

MIDNIGHT = sample.BEGIN + okx.DAY
SECOND = sample.FIRST + DAY


def _overnight(endpoint: str, **params: Any) -> list:
    rows = sample._feed(endpoint, **params)
    if params.get("bar") == "1m":
        for row in rows:
            # Preserve the three actual fills at 23:01 and delay the stop until D+1.
            if sample.BEGIN + 23 * okx.HOUR < int(row[0]) < MIDNIGHT:
                row[1:5] = ["111", "112", "110", "111"]
                if len(row) == 9:
                    row[7] = str(Decimal(row[6]) * 111)
    return rows


def _produce(directory: Path, stage: str, validation: Path) -> None:
    """Run through the original P1 CLI with only the external OKX observations simulated."""
    from examples.backtest.perp_tranche.__main__ import verify

    tiny = stage == "tiny"
    repair = stage == "repair"
    if tiny:
        sample.FILTERS.update(instId="TINY-USDT-SWAP", ctValCcy="TINY", tickSz="0.00000001")

    def feed(endpoint: str, **params: Any) -> list:
        rows = _overnight(endpoint, **params)
        if tiny and "bar" in params:
            for row in rows:
                row[1:5] = ["0.00000010"] * 4
        return rows

    def books(day: date, **kwargs: Any) -> dict:
        rows = sample._books(day, **kwargs)
        if tiny:
            return {t: [row[0], "1.0E-7", "1.1E-7", "OKX"] for t, row in rows.items()}
        if day == sample.FIRST and not repair:
            rows.pop(str(sample.BEGIN + okx.HOUR))
        return rows

    instrument = directory / "instrument.json"
    if not repair:
        instrument.write_text(json.dumps(okx.definition(sample.FILTERS)))
        if validation == directory / "validation/validation.json":
            verify(validation.parent)
    argv = [
        "okx_daily",
        "--series",
        sample.SERIES,
        "--first",
        str(sample.FIRST),
        "--through",
        str(sample.FIRST if tiny else SECOND),
        "--root",
        str(directory / "public"),
        "--registry",
        str(directory / "private"),
        "--validation",
        str(validation),
        "--instrument",
        str(instrument),
    ]
    with (
        patch.object(sys, "argv", argv),
        patch.object(okx, "fetch", feed),
        patch.object(okx_books, "history", books),
    ):
        okx_daily.main()


@pytest.fixture
def daily_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from src.config.evidence import evidence_settings, v2_paths
    from src.evidence.store import EvidenceStore
    from src.projects.shared import get_store

    python, checkout = v2_paths()
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path / "home"))
    root, dsn = evidence_settings()
    if not (dsn and python and checkout):
        pytest.skip("requires independent v2 checkout and disposable PostgreSQL")
    pytest.importorskip("psycopg")
    store = EvidenceStore(root, dsn)
    project = get_store().create_project("A09 overnight").project_id
    proof = Path(os.getenv("VIBE_EVIDENCE_TEST_VALIDATION") or tmp_path / "validation/validation.json")

    def produce(stage: str) -> None:
        env = dict(
            PATH=os.environ["PATH"],
            PYTHONDONTWRITEBYTECODE="1",
            PYTEST_ADDOPTS="-p no:cacheprovider",
            PYTHONPATH=os.pathsep.join(
                [checkout, str(Path(checkout) / "python"), str(Path(__file__).resolve().parents[1])]
            ),
        )
        subprocess.run([python, "-B", __file__, str(tmp_path), stage, proof], env=env, check=True)

    return store, project, produce, proof


def test_archived_small_quotes_publish_without_rewriting_the_source(tmp_path: Path, daily_project) -> None:
    from src.evidence.daily import publish_run

    store, project, produce, _ = daily_project
    produce("tiny")
    registry = tmp_path / "private"
    path = registry / f".{sample.SERIES}-okx" / "market" / f"{sample.FIRST}.json"
    original = path.read_bytes()
    assert b"1.0E-7" in original
    receipt = publish_run(store, project, tmp_path / "public", registry, sample.SERIES, sample.FIRST)
    inputs = store.get(project, receipt)["links"]["inputs"]
    book = next(i for i in inputs if i["purpose"] == "book")
    quotes = store.records(store.get(project, book["snapshot_id"]))
    assert len(quotes) == 24
    assert {(row["bid"], row["ask"]) for row in quotes} == {("0.00000010", "0.00000011")}
    assert path.read_bytes() == original


def test_earlier_summary_of_a_continuous_replay_stops_at_its_own_close(tmp_path: Path, daily_project) -> None:
    from src.evidence.daily import publish_run
    from src.evidence.query import references, review, run_details
    from src.projects.shared import get_store

    store, project, produce, proof = daily_project
    public, registry = tmp_path / "public", tmp_path / "private"
    produce("first")
    binding = read_binding(public, sample.SERIES)
    second = read_day(public, binding, SECOND)
    state = registry / f".{sample.SERIES}-okx"
    run = state / "runs" / second["run_id"]
    exporter.register(
        public, sample.SERIES, sample.FIRST, registry, run, proof, exit_code=0, source=binding["source_task"]
    )
    exporter.publish(public, sample.SERIES, sample.FIRST, registry=registry, run_id=run.name, reason="修正账本")
    first = read_day(public, binding, sample.FIRST)
    assert first["revision"] == 2 and first["run_id"] == second["run_id"]
    note, _ = get_store().save_note(
        project_id=project,
        subject="First close",
        content="Filed",
        data_as_of=str(sample.FIRST),
        run_id="nautilus_continuous",
        review_links=[],
        evidence=[dict(kind="nautilus_daily", mode="simulation", summary=first, fingerprint=fingerprint(first))],
    )
    receipt = publish_run(store, project, public, registry, sample.SERIES, sample.FIRST)
    links = store.get(project, receipt)["links"]
    trade = next(i for i in links["inputs"] if i["purpose"] == "trade")
    assert trade["end"] == links["cutoff"] == MIDNIGHT
    key = trade["snapshot_id"]
    assert not references(store, project, key, MIDNIGHT, MIDNIGHT + 60000)
    assert references(store, project, key, MIDNIGHT - 60000, MIDNIGHT)[0]["filed_reference"] == note.filed_reference
    for kwargs in ({}, dict(end=MIDNIGHT + okx.DAY, cutoff=MIDNIGHT + okx.DAY)):
        view = review(store, note, **kwargs)
        assert view["series"]["end"] == MIDNIGHT
        assert view["coverage"]["actual"] == view["coverage"]["expected"] == 1440
        assert view["gaps"] == (
            [dict(start=MIDNIGHT, end=MIDNIGHT + okx.DAY, reason="outside_snapshot")] if kwargs else []
        )
        assert len(view["bars"]) == len(view["engine"]) == 1440
        assert view["bars"][-1]["time"] == MIDNIGHT - 60000
        assert len(view["run"]["fills"]) == first["fills"]
        assert view["run"]["positions"][-1]["time"] == MIDNIGHT
        assert next(i for i in view["run"]["inputs"] if i["purpose"] == "trade")["end"] == MIDNIGHT
    wide = review(store, note, start=trade["start"] - 60000, end=MIDNIGHT + okx.DAY)
    assert wide["gaps"] == [
        dict(start=trade["start"] - 60000, end=trade["start"], reason="outside_snapshot"),
        dict(start=MIDNIGHT, end=MIDNIGHT + okx.DAY, reason="outside_snapshot"),
    ]
    identity = {k: second[k] for k in ("run_id", "path_id", "freeze_id")}
    assert len(run_details(store, project, **identity)["fills"]) == first["fills"]
    publish_run(store, project, public, registry, sample.SERIES, SECOND)
    details = run_details(store, project, **identity)
    assert len(details["fills"]) == first["fills"] + second["fills"]
    assert details["filed_references"] == [note.filed_reference]
    later = next(f for f in details["fills"] if f["time"] > MIDNIGHT)
    assert run_details(store, project, **identity, sequence=later["sequence"])["filed_references"] == []
    assert all(
        r["filed_reference"] != note.filed_reference
        for r in references(store, project, key, MIDNIGHT, MIDNIGHT + 60000)
    )
    # Even the hidden suffix is part of the original sealed run and must verify.
    raw = state / "market" / f"{SECOND}.json"
    raw.write_bytes(raw.read_bytes() + b" ")
    with pytest.raises(ValueError, match="历史行情已变化"):
        publish_run(store, project, public, registry, sample.SERIES, sample.FIRST)


def test_overnight_position_survives_book_only_repair(tmp_path: Path, daily_project) -> None:
    from src.evidence.daily import publish_run
    from src.evidence.query import references

    store, project, produce, _ = daily_project
    public = tmp_path / "public"

    def publish(revision: int | None = None) -> Record:
        receipt = publish_run(store, project, public, tmp_path / "private", sample.SERIES, SECOND, revision=revision)
        return store.records(store.get(project, receipt))[0]

    # Both summaries predate evidence publication. The active chain now points at revision 2.
    produce("first")
    binding = read_binding(public, sample.SERIES)
    prior = read_day(public, binding, SECOND)
    produce("repair")
    original = publish(1)
    assert original["run_id"] == prior["run_id"] and original["freeze_id"] == prior["freeze_id"]
    with pytest.raises(ValueError, match="修订"):
        publish(3)
    carried = dict(time=MIDNIGHT, quantity="1333.4974")
    assert original["positions"][1] == carried
    entries = [f for f in original["fills"] if f["time"] <= MIDNIGHT]
    exits = [f for f in original["fills"] if f["time"] > MIDNIGHT]
    assert entries[-1]["after"] == exits[0]["before"] == carried["quantity"]
    assert exits[-1]["after"] == "0"

    revised = publish()
    summary = read_day(public, binding, SECOND)
    assert summary["revision"] == 2 and "盘口" in summary["reason"]
    assert original["freeze_id"] != revised["freeze_id"] == summary["freeze_id"]
    assert revised["positions"] == original["positions"] and revised["fills"] == original["fills"]
    before, after = [{i["purpose"]: i["snapshot_id"] for i in row["inputs"]} for row in (original, revised)]
    assert before["book"] != after["book"]
    assert before["trade"] == after["trade"]
    refs = references(store, project, before["trade"], MIDNIGHT - 60000, MIDNIGHT + 60000)
    assert {r["run_id"] for r in refs} == {original["run_id"], revised["run_id"]}

    from src.evidence.query import run_details

    for run_data in (original, revised):
        identity = {k: run_data[k] for k in ("run_id", "freeze_id", "path_id")}
        fill = run_data["fills"][0]
        result = run_details(store, project, **identity, sequence=fill["sequence"])
        assert result["fills"] == [fill] and result["snapshot_id"] == before["trade"]
        assert result["bar"]["close_time"] == fill["time"]
        with pytest.raises(ValueError):
            run_details(store, project, **dict(identity, freeze_id="0" * 64))
        with pytest.raises(ValueError):
            run_details(store, project, **identity, sequence=99999)

    raw = tmp_path / "private" / f".{sample.SERIES}-okx" / "market" / f"{SECOND}.json"
    raw.write_bytes(raw.read_bytes() + b" ")
    with pytest.raises(ValueError, match="历史行情已变化"):
        publish(1)

    # An explicit revision must not bypass validation of a damaged successor.
    (public / sample.SERIES / str(SECOND) / "2.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="摘要字段"):
        read_day(public, binding, SECOND, revision=1)


if __name__ == "__main__":
    _produce(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]))
