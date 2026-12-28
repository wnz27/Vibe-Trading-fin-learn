"""Validate P3 plans from project-visible P2 records without launching the engine."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from src.evidence.index import Unavailable
from src.experiments import inputs, planning
from src.nautilus_daily.contract import Invalid
from src.nautilus_daily.okx import DAY, DEFAULT, HOUR

QUESTION = "三档挂单能否降低手续费？"
START = 20_000 * DAY
END = START + DAY
PID = "demo"


def markets(tmp_path: Path) -> Mock:
    store = Mock(root=tmp_path, dsn="test")
    records: dict[str, dict] = {}
    for base in ("BTC", "ETH"):
        symbol = base + "-USDT-SWAP"
        rules = dict(DEFAULT, base=base, unit=base, symbol=symbol, id=symbol + ".OKX")
        for name in ("trade", "mark", "warmup", "funding", "book"):
            key = base + name
            aux = name in ("book", "funding")
            kind = name if aux else "catalog"
            series = dict(
                start=START - 90 * DAY if name == "warmup" else START,
                end=START if name == "warmup" else END + int(aux),
                source="OKX",
                adjustment="na",
                interval="1h" if name == "warmup" else "1m",
                price_type="mark" if name == "mark" else "trade",
            )
            identity = dict(instrument=rules, series=series, kind=kind)
            if aux:
                identity["checksum"] = key
            records[key] = dict(
                kind=kind,
                id=key,
                identity=identity,
                metadata=dict(checksum=key, gaps=[]),
                published_at=len(records),
            )

    store.find.side_effect = lambda pid, kind: [r for r in records.values() if r["kind"] == kind]
    store.get.side_effect = lambda pid, key: records[key]
    store.records.return_value = [{"time": ts} for ts in range(START, END + 1, 8 * HOUR)]
    return store


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Mock:
    monkeypatch.setattr(inputs.catalog, "verify_files", lambda *args: None)
    monkeypatch.setattr(planning.research, "evidence", lambda pid, gaps, *args: {"unknown": gaps})
    monkeypatch.setattr("src.experiments.execution.versions", lambda: {"engine": "v2"})
    return markets(tmp_path)


def test_inventory_filters_sources_and_binds_each_approved_stream(store: Mock) -> None:
    choices = planning.inventory(store, PID)
    assert [r["snapshot_id"] for r in choices] == ["ETHtrade", "BTCtrade"]
    plan = planning.proposal(store, PID, QUESTION, snapshots=["BTCtrade", "ETHtrade"])
    assert plan["issues"] == plan["changes"] == plan["evidence"]["unknown"] == []
    assert plan["versions"] == {"engine": "v2"}
    for market, base in zip(plan["markets"], ("BTC", "ETH"), strict=True):
        streams = inputs.load(store, PID, market, verify=True)
        assert set(streams) == {"trade", "warmup", "mark", "funding", "book"}
        assert all(v["id"] == base + k for k, v in streams.items())
    store.get(PID, "BTCtrade")["identity"]["series"]["source"] = "different"
    assert planning.inventory(store, PID) == choices[:1]
    assert inputs.select(store, PID, choices, []) == []
    with pytest.raises(Invalid):
        inputs.select(store, PID, choices, ["BTCtrade", "BTCtrade"])


def test_unavailable_or_unsupported_catalog_has_no_selectable_market(store: Mock) -> None:
    store.get(PID, "BTCtrade")["identity"]["instrument"]["id"] = "SOL-USDT-SWAP.OKX"
    assert [c["snapshot_id"] for c in planning.inventory(store, PID)] == ["ETHtrade"]
    store.find.side_effect = Unavailable()
    assert planning.inventory(store, PID) == []


def test_plan_distinguishes_bad_parameters_missing_engine_and_damaged_files(store: Mock) -> None:
    with pytest.raises(Invalid, match="参数与模板不匹配"):
        planning.proposal(store, PID, QUESTION, parameters={})
    with patch("src.experiments.execution.versions", side_effect=Invalid("v2 unavailable")):
        plan = planning.proposal(store, PID, QUESTION)
    assert plan["versions"] == {} and "v2 unavailable" in plan["issues"]
    with patch.object(inputs.catalog, "verify_files", side_effect=OSError):
        damaged = planning.proposal(store, PID, QUESTION, snapshots=["BTCtrade"])
    assert "trade · BTCtrade 校验失败" in damaged["markets"][0]["gaps"]


def test_missing_mismatched_or_damaged_versions_cannot_serve_as_inputs(store: Mock) -> None:
    store.get(PID, "BTCmark")["identity"]["series"]["adjustment"] = "adjusted"
    store.get(PID, "BTCwarmup")["identity"]["series"]["source"] = "other"
    store.get(PID, "BTCbook")["identity"]["series"]["end"] -= 1
    store.records.return_value = [{"time": START}]
    plan = planning.proposal(store, PID, QUESTION, snapshots=["BTCtrade"])
    (market,) = plan["markets"]
    assert set(market["gaps"]) == {
        f"warmup · {START - 90 * DAY}–{START} 缺少同版输入",
        f"mark · {START}–{END} 缺少同版输入",
        f"book · {START}–{END} 缺少同版输入",
        f"funding · 缺少结算 {START + 8 * HOUR}",
        f"funding · 缺少结算 {START + 16 * HOUR}",
        f"funding · 缺少结算 {END}",
    }
    assert "无完整的五类冻结输入" in plan["issues"]
    assert "BTC-USDT-SWAP.OKX · " + market["gaps"][0] in plan["evidence"]["unknown"]
    with pytest.raises(Invalid, match="funding"):
        inputs.load(store, PID, market, verify=True)
    store.get(PID, "BTCtrade")["metadata"]["checksum"] = "changed"
    with pytest.raises(Invalid, match="BTCtrade"):
        inputs.load(store, PID, market, verify=False)


@pytest.mark.parametrize(
    "bad",
    [
        {"size_step": "0"},
        {"multiplier": "Infinity"},
        {"price_step": None},
        {"min_size": "351"},
        {"valid_from": START + 1},
        {"valid_until": END - 1},
    ],
)
def test_invalid_contract_is_reported_as_a_gap(store: Mock, bad: dict) -> None:
    store.get(PID, "BTCtrade")["identity"]["instrument"].update(bad)
    plan = planning.proposal(store, PID, QUESTION, snapshots=["BTCtrade"])
    assert plan["markets"][0]["gaps"] == [f"合约规则缺失或无效 · {START}–{END}"]


def test_contract_limits_may_equal_the_entire_window_and_one_lot(store: Mock) -> None:
    store.get(PID, "BTCtrade")["identity"]["instrument"].update(valid_from=START, valid_until=END, max_size="0.0001")
    plan = planning.proposal(store, PID, QUESTION)
    assert not plan["issues"] and not plan["markets"][0]["gaps"]


def test_original_filing_is_distinct_from_selected_snapshot_on_revision(store: Mock) -> None:
    receipt = {"links": {"inputs": [dict(purpose="trade", snapshot_id="BTCtrade")], "cutoff": END}}
    with patch.object(inputs, "get_store") as projects, patch.object(inputs, "filing_receipt", return_value=receipt):
        projects.return_value.filed_revision.return_value = (SimpleNamespace(project_id=PID), [])
        with pytest.raises(KeyError):
            inputs.source_view(store, "other", dict(filed_reference="review"))
        draft = planning.proposal(
            store, PID, QUESTION, filed_reference="review", snapshot_id="ETHtrade", start=START + 1
        )
        assert draft["source"]["origin"] == "BTCtrade"
        assert draft["changes"] == [
            "原复盘 BTCtrade → 所选证据 ETHtrade",
            f"ETH-USDT-SWAP.OKX 开发区间采用整份快照 {START}–{END}，与提问窗口不同",
        ]
        revision = planning.proposal(store, PID, QUESTION, prior=draft, reason="保留选择")
        assert revision["markets"] == draft["markets"] and revision["changes"] == draft["changes"]
        revised = planning.proposal(
            store,
            PID,
            QUESTION + " BTC",
            prior=draft,
            reason="切换",
            snapshots=["BTCtrade"],
            parameters=dict(draft["parameters"], parts=2),
        )
    assert revised["source"] == draft["source"]
    assert revised["changes"][:2] == ["parts · 5 → 2", QUESTION + " → " + QUESTION + " BTC"]
    assert "− ETHmark" in revised["changes"] and "+ BTCtrade" in revised["changes"]
    assert "执行环境或策略版本变更" not in revised["changes"]


def test_source_and_question_boundaries(store: Mock) -> None:
    for source in (dict(snapshot_id="BTCmark"), dict(snapshot_id="BTCwarmup"), dict(snapshot_id="BTCtrade", start=END)):
        with pytest.raises(Invalid):
            inputs.source_view(store, PID, source)
    for text in (" ", "订单号:123", "/Users/owner/private"):
        with pytest.raises(Invalid):
            planning.public_text(text)
    assert planning.public_text("  " + QUESTION) == QUESTION
    assert planning.issues("三档挂单成本 BTC ETH") == []
    for question in ("三档挂单成本 SOL", "三档挂单成本期权", "手续费", "三档挂单"):
        assert planning.issues(question)


@pytest.mark.parametrize(
    "start,end,valid", [(0, 245 * DAY, True), (1, DAY, False), (0, DAY + 1, False), (0, 246 * DAY, False)]
)
def test_plan_limits_each_window_independently(store: Mock, start: int, end: int, valid: bool) -> None:
    store.get(PID, "BTCtrade")["identity"]["series"].update(start=start, end=end)
    plan = planning.proposal(store, PID, QUESTION)
    assert ("开发区间需为 UTC 整日且不超过 245 天" not in plan["issues"]) is valid
    assert "两份合约须选择同一个开发区间" in plan["issues"]
    assert any("合约规则" in r for r in plan["markets"][0]["gaps"]) is False


def test_zero_length_contract_window_is_never_approvable(store: Mock) -> None:
    store.get(PID, "BTCtrade")["identity"]["series"]["end"] = START
    market = planning.proposal(store, PID, QUESTION)["markets"][0]
    assert any("合约规则" in gap for gap in market["gaps"])
