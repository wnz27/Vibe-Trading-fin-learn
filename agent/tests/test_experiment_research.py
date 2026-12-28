"""Evidence can rank previously available records. It cannot supply model facts."""

from pathlib import Path
from unittest.mock import patch

import pytest

from src.experiments.research import evidence, explanation
from src.projects.shared import get_store

QUESTION = "挂单能否减少手续费且不少成交？"
SUPPORT = "同额成交时，挂单手续费较低。"
COUNTER = "价格未回到第二档，主动单成交更多。"


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setenv("LANGCHAIN_PROVIDER", "openai")
    return get_store().create_project("Evidence").project_id


def test_only_cited_observations_can_enter_a_model_selection(project: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VIBE_EVIDENCE_DSN", raising=False)
    projects = get_store()

    def save(pid, text, **kwargs):
        return projects.save_note(
            project_id=pid,
            subject="Research",
            content=text,
            data_as_of="2026-01-02",
            **kwargs,
        )[0]

    v1 = save(project, "Review\n" + SUPPORT, source="user")
    v2 = save(project, COUNTER, source="user", note_id=v1.note_id)
    save(project, "账号:123 订单号:456 未成交", source="user")
    save(project, "/private/tmp/fills 部分成交", source="user")
    save(project, QUESTION, source="user")
    save(project, "无出处的模型猜测，挂单手续费较低。", source="agent")
    save(projects.create_project("Unrelated").project_id, "其他项目未成交", source="user")
    with patch("src.experiments.research.local_selection", return_value=[0]):
        result = evidence(project, [], QUESTION, [])
    (support,) = result["support"]
    (counter,) = result["against"]
    assert (support["revision_id"], support["line"], support["text"]) == (
        v1.revision_id,
        2,
        SUPPORT,
    )
    assert (counter["revision_id"], counter["available_at"]) == (
        v2.revision_id,
        v2.created_at,
    )
    assert result["selected"] == [support]
    assert any("未核实" in gap for gap in result["unknown"])
    assert v1.revision_id in explanation(result, {"BTC": {"verdict": "本批样本不支持"}})[0]
    uncited = dict(result, selected=[dict(support, text="不可追溯")])
    assert not explanation(uncited, {"BTC": {"verdict": "本批样本不支持"}})
    with patch("src.experiments.research.local_selection", side_effect=TimeoutError):
        fallback = evidence(project, [], QUESTION, [])
    assert not fallback["selected"] and fallback["support"] == [support] and fallback["against"] == [counter]
    with patch("src.experiments.research.local_selection", return_value=[0, 1]):
        assert evidence(project, [], QUESTION, [])["selected"] == [support, counter]
    for invalid in [[2], [999], ["外部事实"], [True], None]:
        with patch("src.experiments.research.local_selection", return_value=invalid):
            report = evidence(project, [], QUESTION, [])
            assert not report["selected"] and report["against"] == [counter]
            assert not explanation(report, {})


def test_no_sources_and_no_counterevidence_are_distinct(project: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VIBE_EVIDENCE_DSN", raising=False)
    assert "无可检索的项目笔记" in evidence(project, [], QUESTION, [])["unknown"]
    get_store().save_note(
        project_id=project,
        source="user",
        subject="Research",
        content=SUPPORT,
        data_as_of="2026-01-02",
    )
    report = evidence(project, [], QUESTION, [])
    assert report["unknown"] and "在已检索材料中未找到反例" in report["unknown"]
    assert not report["against"] and not report["selected"]


def test_news_correction_has_its_own_availability_and_project_grant(
    project: str,
) -> None:
    from src.config.evidence import evidence_settings
    from src.evidence.store import EvidenceStore
    from src.nautilus_daily.okx import DEFAULT

    if not evidence_settings()[1]:
        pytest.skip("requires isolated PostgreSQL")
    store = EvidenceStore(*evidence_settings())
    start = 1767312000000
    end = start + 86400000
    series = dict(start=start, end=end, source="wire", coverage="complete")
    story = dict(
        id="wire-1",
        url="https://example.org/1",
        title=SUPPORT,
        published_at=start,
        available_at=start + 100,
    )
    original = store.publish_events(project, DEFAULT, series, "news", [story])
    correction = store.publish_events(
        project,
        DEFAULT,
        series,
        "news",
        [dict(story, title=COUNTER, published_at=end + 10, available_at=end + 20)],
        previous=original,
        reason="correction",
    )
    store.publish_events(
        project,
        DEFAULT,
        dict(series, source="feed", coverage="unavailable"),
        "news",
        [],
    )
    markets = [dict(instrument=DEFAULT["id"], start=start, end=end)]
    unrelated = evidence(project, [], QUESTION, [dict(markets[0], instrument="ETH-USDT-SWAP.OKX")])
    assert not unrelated["support"] and not unrelated["against"]
    # A damaged publication must not hide later accessible evidence.
    news = store.find(project, kind="news")
    broken = dict(news[0], id="0" * 64)
    with patch.object(EvidenceStore, "find", side_effect=[[broken, *news], []]):
        partial = evidence(project, [], QUESTION, markets)
    assert any("不可用" in msg for msg in partial["unknown"])
    assert partial["against"][0]["snapshot_id"] == correction
    result = evidence(project, [], QUESTION, markets)
    assert result["support"][0]["snapshot_id"] == original
    (item,) = result["against"]
    assert item["snapshot_id"] == correction and item["event_id"] == "wire-1"
    assert item["after_cutoff"] and item["available_at"] == "2026-01-03T00:00:00.020+00:00"
    assert any("feed" in msg and "unavailable" in msg for msg in result["unknown"])
    store.revoke(project, correction)
    assert not evidence(project, [], QUESTION, markets)["against"]


def test_only_local_model_may_rank_scrubbed_text(project: str, monkeypatch: pytest.MonkeyPatch) -> None:
    import json
    import httpx

    monkeypatch.delenv("VIBE_EVIDENCE_DSN", raising=False)
    monkeypatch.setenv("LANGCHAIN_PROVIDER", "ollama")
    monkeypatch.setenv("LANGCHAIN_MODEL_NAME", "qwen:latest")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    note, _ = get_store().save_note(
        project_id=project,
        source="user",
        subject="Research",
        content=SUPPORT + "\n账号:123 未成交",
        data_as_of="2026-01-02",
    )
    calls = []
    reply: dict[str, object] = {"content": '{"selected":[0]}'}
    metadata: dict = dict(model_info={"general.architecture": "qwen"}, details={"format": "gguf"})

    def respond(self, request, **kwargs):
        assert not self.trust_env and not self.follow_redirects
        calls.append(request.url.path)
        assert request.url.host == "127.0.0.1"
        payload = request.content.decode()
        assert all(token not in payload for token in ("账号", note.note_id, project, "tools"))
        if request.url.path == "/api/show":
            return httpx.Response(200, json=metadata, request=request)
        body = json.loads(payload)
        assert body["stream"] is False and body["options"]["temperature"] == 0
        assert not body["format"]["additionalProperties"]
        assert SUPPORT in body["messages"][1]["content"]
        return httpx.Response(200, json={"message": reply}, request=request)

    monkeypatch.setattr(httpx.Client, "send", respond)
    assert evidence(project, [], QUESTION, [])["selected"][0]["text"] == SUPPORT
    assert calls == ["/api/show", "/api/chat"]
    reply["tool_calls"] = [{"name": "ignored"}]
    assert not evidence(project, [], QUESTION, [])["selected"]
    del reply["tool_calls"]
    metadata["remote_host"] = "https://outside.invalid"
    assert not evidence(project, [], QUESTION, [])["selected"]
    assert calls[-1] == "/api/show"
    calls.clear()
    from src.experiments.research import local_selection

    assert not local_selection("订单号:123", [SUPPORT]) and not calls
    monkeypatch.setenv("LANGCHAIN_MODEL_NAME", "qwen:cloud")
    assert not local_selection(QUESTION, [SUPPORT]) and not calls
    monkeypatch.setenv("LANGCHAIN_MODEL_NAME", "qwen:latest")
    monkeypatch.setenv("OLLAMA_BASE_URL", "https://outside.invalid")
    assert not evidence(project, [], QUESTION, [])["selected"] and not calls


def test_notes_exclude_reports_and_private_or_overlong_observations(
    project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("VIBE_EVIDENCE_DSN", raising=False)
    projects = get_store()
    longest = SUPPORT.ljust(400, "。")
    for subject, text, date in [
        ("P3 · experiment", COUNTER, "2026-01-01"),
        ("User", COUNTER, "订单号:123"),
        ("User", longest + "。", "2026-01-01"),
        ("User", longest, "2026-01-01"),
    ]:
        projects.save_note(project_id=project, source="user", subject=subject, content=text, data_as_of=date)
    report = evidence(project, [], QUESTION, [])
    assert [r["text"] for r in report["support"]] == [longest]
    assert report["against"] == []
    assert "2 个笔记修订、0 份已发布材料" in report["scope"]


def test_same_side_model_choices_cannot_displace_counterevidence(project: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VIBE_EVIDENCE_DSN", raising=False)
    get_store().save_note(
        project_id=project,
        source="user",
        subject="Research",
        content="\n".join([SUPPORT, "挂单费率更低。", COUNTER]),
        data_as_of="2026-01-01",
    )
    with patch("src.experiments.research.local_selection", return_value=[0, 1]):
        report = evidence(project, [], QUESTION, [])
    assert len(report["against"]) == 1 and len(report["support"]) == 2
    assert not report["selected"]
