"""P3 reports must cite only the exact, readable evidence used for their verdicts."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from src.experiments import report, research, service
from src.experiments.v2_template import DEFAULTS, RULES
from src.nautilus_daily.contract import digest
from src.nautilus_daily.okx import DEFAULT
from src.projects.shared import get_store
from src.projects.store import ProjectRefused

SYMBOL = DEFAULT["id"]
MARKET = dict(instrument=SYMBOL, start=10, end=20, inputs=[dict(snapshot_id="trade", purpose="trade")])
PID = "project"


def _material(**kwargs) -> dict:
    return dict(support=[], against=[], unknown=[], scope="Offline") | kwargs


def _report_data():
    source = dict(snapshot_id="trade", start=15, end=30)
    wire = dict(snapshot_id="wire", revision_id="wire", line=1, event_id="first", text="部分成交")
    plan = dict(
        question="三档挂单成本？",
        hypothesis="maker",
        criteria="quantity",
        rules=RULES,
        parameters=DEFAULTS,
        project_id=PID,
        evidence=_material(against=[wire]),
        markets=[MARKET],
        source=source,
    )
    state = dict(
        plan=plan,
        plan_revision="r2",
        freeze_id="freeze",
        idea_id="idea",
        experiment_id="exp",
        revision=2,
        fingerprint="fp",
    )
    run = dict(
        run_id="replay",
        original_run_id="old",
        created_at="2026-01-01",
        status="complete",
        difference=None,
        progress={"ETH-A": "missing"},
    )
    row = dict(fee_per_10000="1.4", completion="0.12345678901", fills=2, vwap=None)
    table = dict(A=row, B=row, delta=row)
    comparison = dict(
        instrument=SYMBOL,
        verdict="低费用",
        reasons=[],
        included=["s1"],
        excluded=[],
        anomalies=[],
        paired=table,
        whole=table,
    )
    events = [
        dict(kind=kind, time=t, order_id="o1", leg="entry")
        for kind, t in (("submit", 100), ("arrive", 300), ("fill", 60000), ("fill", 60001))
    ]
    events.append(dict(order_id="o2", kind="submit", time=60002, leg="entry"))
    result = dict(comparisons={"BTC": comparison}, paths={"BTC-B": dict(instrument=SYMBOL, events=events)})
    return state, run, result


def test_generated_fingerprint_round_trips_through_plan_note(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.delenv("VIBE_EVIDENCE_DSN", raising=False)
    projects = get_store()
    pid = projects.create_project("Research").project_id
    value = digest({"synthetic": 192})
    monkeypatch.setattr(service, "digest", lambda _: value)
    draft = service.create(pid, question="三档挂单成本？")
    assert draft["fingerprint"] == value
    note = projects.get_revision(draft["plan_revision"])
    assert note is not None
    assert note.content.replace("·", "").endswith(value)


@pytest.mark.parametrize("field", ["freeze_id", "run_id", "revision_id"])
def test_generated_report_references_do_not_relax_note_checks(field, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    projects = get_store()
    pid = projects.create_project("Research").project_id
    state, run, result = _report_data()
    state.update(idea_id=None)
    state["plan"].update(project_id=pid, source={}, evidence=_material())
    value = digest({"synthetic": 192})
    if field == "freeze_id":
        state[field] = value
    elif field == "run_id":
        run[field] = "run_" + value[:32]
    else:
        item = dict(revision_id=value, line=1, text="低费用")
        state["plan"]["evidence"].update(support=[item], selected=[item])
    store = Mock()
    report.publish(store, state, run, result)
    links = store.register_experiment.call_args.args[1]
    note = projects.get_revision(links["report_revision"])
    assert note is not None
    assert note.run_id == run["run_id"] and links["freeze_id"] == state["freeze_id"]
    assert value[:32] in note.content.replace("·", "")
    state["plan"]["question"] = value
    with pytest.raises(ProjectRefused, match="card number"):
        report.publish(store, state, run, result)


def test_report_binds_market_paths_news_and_exact_matched_lines() -> None:
    state, run, result = _report_data()
    result["comparisons"]["BTC"]["excluded"] = [dict(signal_id="s2", reasons=["跳过", "拒单"])]
    store = Mock()
    store.get.return_value = {"id": "wire", "identity": {"series": {"start": 10, "end": 20}}}
    store.records.return_value = [{"available_at": 23}, {"available_at": 32}]
    store.register_experiment.return_value = "receipt"
    with patch.object(report, "get_store") as projects:
        save = projects.return_value.save_note
        save.return_value = (SimpleNamespace(revision_id="note", identity_hash="hash"), None)
        assert report.publish(store, state, run, result) == "receipt"
    assert save.call_args.kwargs["subject"] == "P3 · replay"
    content = save.call_args.kwargs["content"]
    assert "业务结果一致" in content and "ETH-A · missing" in content
    assert "配对 1 · 排除 1" in content and "排除 s2 · 跳过、拒单" in content
    assert "委托延迟 200 ms · 等待分钟收盘 59700 ms" in content
    assert "0.1234567890 |" in content and "无样本" in content
    pid, links, archive = store.register_experiment.call_args.args
    assert pid == PID and archive == result
    assert links["version"] == 1 and links["cutoff"] == 20
    assert links["inputs"] == [dict(snapshot_id="trade", purpose="trade", paths=["BTC-B"])]
    assert links["citations"] == [
        dict(snapshot_id="trade", purpose="citation", start=15, end=20),
        dict(snapshot_id="wire", purpose="citation", start=23, end=24),
    ]
    lines = content.splitlines()
    matched = lines.index("### 同信号入场")
    indexes = links["metric_lines"]["BTC"]
    assert indexes.keys() == {"fee_per_10000", "completion"}
    for key, num in indexes.items():
        assert num > matched and lines[num - 1].startswith("| " + report.METRICS[key] + " |")


def test_incomplete_or_different_reproduction_cannot_claim_a_match() -> None:
    state, run, result = _report_data()
    for change in (dict(status="failed"), dict(difference={"field": "fee"})):
        text, _ = report.render(state, run | change, result)
        assert "复现未通过" in text and "业务结果一致" not in text


def test_source_adjacent_to_market_is_not_listed_as_an_overlap() -> None:
    state, run, result = _report_data()
    store = Mock()
    store.get.return_value = {"identity": {"series": {"start": 0, "end": 15}}}
    state["plan"]["evidence"] = _material()
    with patch.object(report, "get_store") as projects:
        projects.return_value.save_note.return_value = (Mock(), None)
        report.publish(store, state, run, result)
    assert store.register_experiment.call_args.args[1]["citations"] == []


def _prior(fee="-0.01", completion="-0.01", *, note_change=None, line=2, included=True, instrument=SYMBOL):
    note = SimpleNamespace(
        **(
            dict(
                project_id=PID,
                identity_hash="hash",
                run_id="run",
                note_id="n",
                revision_number=1,
                revision_id="r",
                filed_reference=None,
                created_at="today",
                data_as_of="yesterday",
                source="user",
                content="fee line\ncompletion line",
            )
            | (note_change or {})
        )
    )
    links = dict(
        report_revision="r",
        report_hash="hash",
        run_id="run",
        metric_lines={"BTC": {"fee_per_10000": 1, "completion": line}},
    )
    pair = dict(delta=dict(fee_per_10000=fee, completion=completion))
    comparison = dict(instrument=instrument, included=["sig"] if included else [], paired=pair)
    with patch.object(research, "get_store") as projects, patch.object(research, "EvidenceStore") as store:
        projects.return_value.list_notes.return_value = []
        projects.return_value.get_revision.return_value = note
        store.return_value.find.side_effect = [[], [dict(id="receipt", links=links)]]
        store.return_value.records.return_value = [{"comparisons": {"BTC": comparison}}]
        return research.evidence(PID, [], "三档挂单费用？", [MARKET])


def test_prior_report_references_both_exact_rows_and_counts_publications() -> None:
    result = _prior()
    assert "0 个笔记修订、1 份已发布材料" in result["scope"]
    (support,), (against,) = result["support"], result["against"]
    assert support["line"] == 1 and support["text"].endswith("fee line")
    assert against["line"] == 2 and against["text"].endswith("completion line")
    assert all(item["run_id"] == "run" and item["snapshot_id"] == "receipt" for item in (support, against))
    assert "在已检索材料中未找到反例" not in result["unknown"]


@pytest.mark.parametrize(
    "params", [dict(included=False), dict(instrument="ETH-USDT-SWAP.OKX"), dict(fee=None, completion=None)]
)
def test_unmatched_or_noncomparable_evidence_is_not_a_counterexample(params: dict) -> None:
    result = _prior(**params)
    assert not result["support"] and not result["against"]


def test_strict_fee_vs_inclusive_completion_evidence() -> None:
    result = _prior("0", "0")
    assert not result["support"]
    assert [r["field"] for r in result["against"]] == ["fee_per_10000"]
    result = _prior("0.1", "0.1")
    assert not result["support"] and [r["field"] for r in result["against"]] == ["fee_per_10000"]


@pytest.mark.parametrize("key", ["project_id", "run_id", "identity_hash"])
def test_prior_identity_mismatch_removes_both_citations(key: str) -> None:
    result = _prior(note_change={key: "other"})
    assert not result["support"] and not result["against"]
    assert any("不可用" in gap for gap in result["unknown"])


@pytest.mark.parametrize("line", [0, 3])
def test_bad_counterexample_line_cannot_leave_only_favorable_evidence(line: int) -> None:
    result = _prior(line=line)
    assert any("不可用" in gap for gap in result["unknown"])
    assert not result["support"] and not result["against"]


def test_invalid_first_line_is_not_reinterpreted_as_last_line() -> None:
    result = _prior(fee=None, line=0)
    assert not result["against"] and any("不可用" in gap for gap in result["unknown"])


def test_edition_numbers_and_availability_use_the_corrected_article() -> None:
    data = dict(
        id="wire",
        kind="news",
        identity=dict(
            instrument=DEFAULT,
            checksum="hash",
            revision={},
            series=dict(source="wire", coverage="complete", start=0, end=30),
        ),
    )
    rows = [
        dict(id="one", title="部分成交", url="https://example.org", published_at=t, available_at=t) for t in [10, 20]
    ]
    with patch.object(research, "get_store") as projects, patch.object(research, "EvidenceStore") as store:
        projects.return_value.list_notes.return_value = []
        store.return_value.find.side_effect = lambda pid, kind: [data] if kind == "news" else []
        store.return_value.records.return_value = rows
        for selected, late in [([MARKET], False), ([dict(MARKET, end=19)], True), ([], False)]:
            result = research.evidence(PID, [], "三档挂单成本", selected)
            (article,) = result["against"]
            assert (article["line"], article["revision"], article["after_cutoff"]) == (2, 2, late)
