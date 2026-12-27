"""Nautilus review consent at the provider boundary, without network access."""

import json
from datetime import timedelta
from unittest.mock import patch

import pytest

from src.kernel.contracts import LLMResponse
from src.nautilus_daily.exporter import publish
from src.nautilus_daily.report import authorized_model, explain
from src.nautilus_daily.service import enable, preview, replay_day

from .test_nautilus_daily import FIRST, SERIES, project as project, replay as replay


@pytest.fixture
def model(monkeypatch):
    monkeypatch.setenv("LANGCHAIN_PROVIDER", "openai")
    monkeypatch.setenv("LANGCHAIN_MODEL_NAME", "offline")
    monkeypatch.setenv("OPENAI_API_KEY", "offline-test")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://offline.invalid/v1")
    pin, _ = authorized_model()
    assert "offline.invalid" not in pin and "offline-test" not in pin
    data = {
        "opening": {"floating": "0"},
        "closing": {"floating": "2"},
        "submitted": 1,
        "fills": 1,
        "gross": "0",
        "funding": "0",
        "maker": "1",
        "taker": "0",
        "topup": "0",
        "withdrawn": "0",
        "wealth_delta": "1",
        "run_id": "private-source",
    }
    return data, pin


@pytest.mark.parametrize("key", ["OPENAI_BASE_URL", "LANGCHAIN_MODEL_NAME"])
def test_model_or_endpoint_change_requires_new_consent(model, monkeypatch, key):
    monkeypatch.setenv(
        key, "https://other.invalid/v1" if key.endswith("URL") else "other"
    )
    with patch("src.providers.chat.ChatLLM") as client:
        choices, error = explain(*model)
        assert not choices and "授权" in error
        client.assert_not_called()


def test_without_consent_no_data_reaches_client(model):
    data, _ = model
    with patch("src.providers.chat.ChatLLM") as client:
        assert explain(data, "") == ([], "未授权模型解释")
        client.assert_not_called()


@pytest.mark.parametrize(
    "key,value",
    [
        ("LANGCHAIN_PROVIDER", "unknown-provider"),
        ("LANGCHAIN_PROVIDER", "claude-cli"),
        ("LANGCHAIN_MODEL_NAME", "  "),
        ("OPENAI_BASE_URL", "not-a-provider-url"),
        ("OPENAI_API_KEY", "xxx"),
    ],
)
def test_unusable_connection_cannot_be_authorized(model, monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    with pytest.raises(ValueError):
        authorized_model()


@pytest.mark.parametrize("funding,flow,delta", [("0.5", "收取", "0"), ("-0.5", "支付", "-1")])
def test_only_redacted_facts_reach_pinned_client_without_tools_or_retries(model, funding, flow, delta):
    data, _ = model
    data.update(topup="2", funding=funding, wealth_delta=delta)
    data["opening"].update(owner="private-opening", floating="1.5")
    data["closing"]["order"] = "private-closing"
    with patch("src.providers.chat.ChatLLM") as client:
        chat = client.return_value.chat
        chat.return_value = LLMResponse(content='["floating"]')
        assert explain(*model) == (["floating"], "")
        config = client.call_args.kwargs["snapshot"]
        assert (
            config.model == "offline"
            and config.base_url == "https://offline.invalid/v1"
        )
        assert config.options.max_retries == 0
        assert config.options.timeout_seconds == 45
        assert chat.call_args.kwargs == {"timeout": 45}
        (messages,) = chat.call_args.args
        prompt = messages[0]["content"]
        assert "private-" not in prompt
        facts = json.loads(prompt[prompt.index("{"):])["facts"]
        assert facts["wealth_delta"] == delta
        assert facts["opening"] == {"floating": "1.5"}
        assert facts["closing"] == {"floating": "2"}
        assert f"{flow}资金费 0.5 USDT" in prompt and "补份 2 " in prompt
        assert "浮盈变化为 0.5 USDT" in prompt
        client.return_value.close.assert_called_once()


def test_unrequested_tool_response_is_not_a_review(model):
    with patch("src.providers.chat.ChatLLM") as client:
        client.return_value.chat.return_value = LLMResponse(
            content='["execution"]', tool_calls=[{}]
        )
        choices, error = explain(*model)
        assert not choices and error


@pytest.mark.parametrize(
    "response",
    [
        LLMResponse(content='["execution"]', finish_reason="length"),
        LLMResponse(content='["execution"]', finish_reason="tool_calls"),
        LLMResponse(content='["execution"]', content_filter_triggered=True),
        LLMResponse(content='["execution", "execution"]'),
        LLMResponse(content='["execution", "floating", "fees", "funding"]'),
        LLMResponse(content='[["execution"]]'),
        LLMResponse(content="[]"),
    ],
)
def test_only_complete_text_with_supported_choices_is_accepted(model, response):
    data, _ = model
    data["funding"] = "1"
    with patch("src.providers.chat.ChatLLM") as client:
        client.return_value.chat.return_value = response
        choices, error = explain(*model)
        assert not choices and error


def test_non_text_json_is_not_a_review(model):
    with patch("src.providers.chat.ChatLLM") as client:
        reply = client.return_value.chat.return_value
        reply.has_tool_calls = reply.content_filter_triggered = False
        reply.finish_reason = "stop"
        reply.content = b'["execution"]'
        choices, error = explain(*model)
        assert not choices and error


def test_anthropic_end_turn_can_select_three_explanations(model, monkeypatch):
    monkeypatch.setenv("LANGCHAIN_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://anthropic.invalid")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "offline-test")
    pin, _ = authorized_model()
    data, _ = model
    choices = ["execution", "floating", "fees"]
    with patch("src.providers.chat.ChatLLM") as client:
        client.return_value.chat.return_value = LLMResponse(content=json.dumps(choices), finish_reason="end_turn")
        assert explain(data, pin) == (choices, "")


def test_review_distinguishes_evidence_from_follow_up_questions(project, replay):
    store, pid = project
    root, run = replay
    job = enable(preview(pid, SERIES, explain=True))
    publish(root, SERIES, FIRST, run=run)
    result = replay_day(job.id, FIRST)
    note, _ = store.filed_revision(result["project_revision"])
    header, _, body = note.content.partition("## 数据质量")
    facts, _, questions = body.partition("## 待验证问题")
    assert "历史诊断模拟" in header and "数据截止 2025-04-09T00:00:00+00:00" in header
    assert "诊断假设" in facts and "逐笔成交 3 次" in facts
    assert "核实每笔成交" in questions and "补充解释" not in questions
    assert "事件 598–649" in questions

    missing = FIRST + timedelta(days=3)
    publish(root, SERIES, missing, run=run)
    result = replay_day(job.id, missing)
    gap, _ = store.filed_revision(result["project_revision"])
    assert "胜率及盈亏归因无法核实" in gap.content
    assert "事件 未知" in gap.content


def test_daily_pin_requires_saved_credentials_instead_of_an_ambient_key(model, monkeypatch, tmp_path):
    from src.nautilus_daily.report import saved_pin
    from src.providers import settings

    path = tmp_path / ".env"
    store = settings.SettingsStore(path=path)
    monkeypatch.setattr(settings, "SettingsStore", lambda: store)
    assert saved_pin() == ""
    path.write_text("LANGCHAIN_PROVIDER=openai\nLANGCHAIN_MODEL_NAME=offline\nOPENAI_BASE_URL=https://offline.invalid/v1\n")
    assert saved_pin() == ""
    path.write_text(path.read_text() + "OPENAI_API_KEY=offline-test\n")
    assert saved_pin() == model[1]


def test_zero_fills_review_checks_actual_exposure_instead_of_nonexistent_trades(model):
    from src.nautilus_daily.report import _activity_lines

    facts, _ = model
    facts.update(fills=0, submitted=0, signals=0, closed=0, win_rate=None, difference="0", minute_count=1440)
    for key in ("opening", "closing"):
        facts[key].update(account="100", reserve="0", withdrawn="0", wealth="100")
    entry = dict(research_date="2026-12-26", choices=["execution"], error="")
    text = "\n".join(_activity_lines(facts, entry))
    assert "核实每笔成交" not in text
    assert "跨日持仓" in text and "资金费" in text
