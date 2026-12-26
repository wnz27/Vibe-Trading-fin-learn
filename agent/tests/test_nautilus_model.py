"""Nautilus review consent at the provider boundary, without network access."""

from unittest.mock import patch

import pytest

from src.kernel.contracts import LLMResponse
from src.nautilus_daily.report import authorized_model, explain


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


def test_only_redacted_facts_reach_pinned_client_without_tools_or_retries(model):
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
        assert "wealth_delta" in messages[0]["content"]
        assert "private-source" not in messages[0]["content"]
        client.return_value.close.assert_called_once()


def test_unrequested_tool_response_is_not_a_review(model):
    with patch("src.providers.chat.ChatLLM") as client:
        client.return_value.chat.return_value = LLMResponse(
            content='["execution"]', tool_calls=[{}]
        )
        choices, error = explain(*model)
        assert not choices and error
