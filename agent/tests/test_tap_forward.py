"""Direct unit tests for ``src.trading.tap_forward``.

The connector tests (test_alpaca_tap_routing.py) mock ``tap_forward.forward``
wholesale, so this file exercises the module itself with ``urllib`` mocked:
the fail-closed error paths, the 202 → poll → decision loop, and the
poll-URL exfiltration guard (the agent key must never be sent to a URL taken
from a response body unless it is a relative path re-rooted on the configured
base). Only the HTTP transport test uses a loopback server.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from src.trading import tap_forward as tf

pytestmark = pytest.mark.unit

_BASE = "https://tap.test.local"
_CRED = {"APCA-API-KEY-ID": "<CREDENTIAL:alpaca.key_id>"}


class _FakeResponse:
    def __init__(self, status: int, body: str):
        self.status = status
        self._body = body

    def read(self) -> bytes:
        return self._body.encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.fixture()
def tap_env(monkeypatch):
    """Configure TAP purely via the environment (no .env scanning)."""
    monkeypatch.setenv("TAP_PROXY_URL", _BASE)
    monkeypatch.setenv("TAP_AGENT_KEY", "tap-agent-key-under-test")
    monkeypatch.setattr(tf.time, "sleep", lambda s: None)  # poll loop: no real waiting


def _install_urlopen(monkeypatch, handler):
    """Route ``OpenerDirector.open`` to ``handler(req)`` and record calls.

    Returns the call log: a list of ``(method, url, header_names)`` tuples.
    ``header_names`` uses the original casing so the exfil tests can assert on
    whether X-TAP-Key was attached to a given URL.
    """
    calls: list[tuple[str, str, list[str]]] = []

    def fake_urlopen(self, req, timeout=None):
        assert isinstance(req, urllib.request.Request)
        calls.append((req.get_method(), req.full_url, list(req.headers)))
        return handler(req)

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", fake_urlopen)
    return calls


# --------------------------------------------------------------------------- #
# Fail-closed basics
# --------------------------------------------------------------------------- #


def test_connection_error_fails_closed(tap_env, monkeypatch) -> None:
    def handler(req):
        raise urllib.error.URLError("connection refused")

    _install_urlopen(monkeypatch, handler)
    result = tf.forward(f"{_BASE}/v2/orders", "POST", "{}", _CRED)

    assert result["ok"] is False
    assert "connection failed" in (result["error"] or "")


def test_unconfigured_tap_fails_closed(monkeypatch) -> None:
    monkeypatch.delenv("TAP_PROXY_URL", raising=False)
    monkeypatch.delenv("TAP_AGENT_KEY", raising=False)
    monkeypatch.setattr(tf, "_load_env_into_environ", lambda: None)  # skip .env scan

    def handler(req):  # pragma: no cover - must never be reached
        raise AssertionError("no HTTP call may happen without TAP config")

    _install_urlopen(monkeypatch, handler)
    result = tf.forward("https://api.example/v2/orders", "POST", "{}", _CRED)

    assert result["ok"] is False
    assert result["error"] == "TAP not configured"


def test_immediate_read_success(tap_env, monkeypatch) -> None:
    _install_urlopen(
        monkeypatch, lambda req: _FakeResponse(200, json.dumps({"cash": "1000"}))
    )
    result = tf.forward("https://api.example/v2/account", "GET", None, _CRED)

    assert result["ok"] is True
    assert result["decision"] == "immediate"
    assert result["status"] == 200
    assert result["body"] == {"cash": "1000"}


# --------------------------------------------------------------------------- #
# 202 → poll → terminal decision
# --------------------------------------------------------------------------- #


def _write_then_poll(monkeypatch, poll_bodies: list[str]):
    """First call: 202 with a txn_id. Subsequent calls: pop from poll_bodies."""
    state = {"first": True}

    def handler(req):
        if state["first"]:
            state["first"] = False
            return _FakeResponse(202, json.dumps({"txn_id": "txn-1"}))
        return _FakeResponse(200, poll_bodies.pop(0))

    return _install_urlopen(monkeypatch, handler)


def test_approved_write_polls_until_forwarded(tap_env, monkeypatch) -> None:
    calls = _write_then_poll(monkeypatch, [
        json.dumps({"status": "pending"}),
        json.dumps({"status": "forwarded",
                    "response": {"status": 200, "body": '{"id": "ord-1"}'}}),
    ])
    result = tf.forward("https://api.example/v2/orders", "POST", "{}", _CRED, timeout=30)

    assert result["ok"] is True
    assert result["decision"] == "forwarded"
    assert result["status"] == 200
    assert result["body"] == '{"id": "ord-1"}'
    # The poll went to the CONFIGURED base, derived from the txn_id.
    poll_calls = [c for c in calls if c[0] == "GET"]
    assert all(url == f"{_BASE}/agent/approvals/txn-1" for _, url, _ in poll_calls)
    assert sum(method == "POST" for method, _, _ in calls) == 1


def test_forwarded_with_upstream_error_is_not_ok(tap_env, monkeypatch) -> None:
    _write_then_poll(monkeypatch, [
        json.dumps({"status": "forwarded",
                    "response": {"status": 422, "body": '{"message": "rejected"}'}}),
    ])
    result = tf.forward("https://api.example/v2/orders", "POST", "{}", _CRED, timeout=30)

    assert result["ok"] is False  # forwarded but upstream refused → still fail-closed
    assert result["decision"] == "forwarded"
    assert result["status"] == 422


@pytest.mark.parametrize("decision", ["denied", "timed_out", "error"])
def test_terminal_refusals_fail_closed(tap_env, monkeypatch, decision) -> None:
    _write_then_poll(monkeypatch, [json.dumps({"status": decision})])
    result = tf.forward("https://api.example/v2/orders", "POST", "{}", _CRED, timeout=30)

    assert result["ok"] is False
    assert result["decision"] == decision


def test_no_decision_within_timeout_fails_closed(tap_env, monkeypatch) -> None:
    # timeout=0 → the poll loop never runs; the deadline path must fail closed.
    calls = _install_urlopen(
        monkeypatch, lambda req: _FakeResponse(202, json.dumps({"txn_id": "txn-1"}))
    )
    result = tf.forward("https://api.example/v2/orders", "POST", "{}", _CRED, timeout=0)

    assert result["ok"] is False
    assert result["decision"] == "timeout"
    assert [method for method, _, _ in calls] == ["POST"]


@pytest.mark.parametrize("raw", ["nan", "inf", "-inf", "1e400", "invalid", ""])
def test_invalid_environment_timeout_uses_the_default_bound(tap_env, monkeypatch, raw) -> None:
    monkeypatch.setenv("TAP_APPROVAL_TIMEOUT", raw)
    clock = {"now": 1000.0}
    monkeypatch.setattr(tf.time, "time", lambda: clock["now"])
    monkeypatch.setattr(tf.time, "sleep", lambda _: clock.update(now=clock["now"] + tf._DEFAULT_APPROVAL_TIMEOUT))
    calls = _write_then_poll(monkeypatch, [json.dumps({"status": "pending"})])

    result = tf.forward("https://api.example/v2/orders", "POST", "{}", _CRED)

    assert result["ok"] is False
    assert result["decision"] == "timeout"
    assert result["error"] == f"no approval decision within {tf._DEFAULT_APPROVAL_TIMEOUT}s"
    assert [method for method, _, _ in calls] == ["POST", "GET"]


@pytest.mark.parametrize("timeout", [float("nan"), float("inf"), float("-inf"), 10 ** 400])
def test_nonfinite_explicit_timeout_fails_before_submission(tap_env, monkeypatch, timeout) -> None:
    def handler(req):
        raise AssertionError("invalid timeout must not submit a broker request")

    calls = _install_urlopen(monkeypatch, handler)

    result = tf.forward("https://api.example/v2/orders", "POST", "{}", _CRED, timeout=timeout)

    assert result["ok"] is False
    assert result["error"] == "TAP approval timeout must be finite"
    assert calls == []


# --------------------------------------------------------------------------- #
# Poll-URL exfiltration guard: X-TAP-Key must never travel to a URL taken from
# a response body — only a relative path re-rooted on the configured base.
# --------------------------------------------------------------------------- #


def _respond_202(monkeypatch, payload: dict):
    """202 with an attacker-controlled body; any later GET returns 'forwarded'."""
    state = {"first": True}

    def handler(req):
        if state["first"]:
            state["first"] = False
            return _FakeResponse(202, json.dumps(payload))
        return _FakeResponse(200, json.dumps(
            {"status": "forwarded", "response": {"status": 200, "body": "{}"}}))

    return _install_urlopen(monkeypatch, handler)


@pytest.mark.parametrize("poll_url", [
    "https://evil.example/steal",   # absolute URL → refused
    "//evil.example/steal",         # protocol-relative → refused (no leading single "/")
    "agent/approvals/txn-1",        # not "/"-prefixed → refused
])
def test_tampered_poll_url_is_rejected_and_never_contacted(tap_env, monkeypatch, poll_url) -> None:
    calls = _respond_202(monkeypatch, {"poll_url": poll_url})
    result = tf.forward("https://api.example/v2/orders", "POST", "{}", _CRED, timeout=30)

    assert result["ok"] is False
    assert "txn_id" in (result["error"] or "")
    # Only the initial POST happened — the key was never sent anywhere else.
    assert len(calls) == 1
    assert calls[0][0] == "POST" and calls[0][1] == f"{_BASE}/forward"


def test_protocol_relative_poll_url_is_refused_specifically(tap_env, monkeypatch) -> None:
    # "//evil.example/x" starts with "/" per a naive check; base + "//host/x"
    # would resolve to the attacker's host. It must not be polled.
    calls = _respond_202(monkeypatch, {"poll_url": "//evil.example/x"})
    tf.forward("https://api.example/v2/orders", "POST", "{}", _CRED, timeout=30)

    assert all("evil.example" not in url for _, url, _ in calls)


def test_relative_poll_url_is_rerooted_on_configured_base(tap_env, monkeypatch) -> None:
    calls = _respond_202(monkeypatch, {"poll_url": "/agent/approvals/txn-9"})
    result = tf.forward("https://api.example/v2/orders", "POST", "{}", _CRED, timeout=30)

    assert result["ok"] is True
    get_calls = [c for c in calls if c[0] == "GET"]
    assert get_calls and all(url == f"{_BASE}/agent/approvals/txn-9" for _, url, _ in get_calls)


# --------------------------------------------------------------------------- #
# .env loader robustness (review item: a non-UTF-8 .env must not break calls)
# --------------------------------------------------------------------------- #


def test_non_utf8_env_file_is_skipped(tmp_path, monkeypatch) -> None:
    bad = tmp_path / ".env"
    bad.write_bytes(b"TAP_PROXY_URL=\xff\xfe broken \x80\n")
    monkeypatch.setattr(tf, "_ENV_CANDIDATES", (bad,))
    monkeypatch.delenv("TAP_PROXY_URL", raising=False)
    monkeypatch.delenv("TAP_AGENT_KEY", raising=False)

    tf._load_env_into_environ()  # must not raise UnicodeDecodeError

    assert tf.tap_enabled() is False  # unreadable file ≡ missing file


@pytest.mark.parametrize("code,payload", [
    (503, {"status": "denied"}),
    (403, {"status": "forwarded", "response": {"status": 200}}),
    (200, {"status": "denied", "txn_id": "different"}),
    (200, {"status": "denied", "response": {"status": 200}}),
    (200, {"status": "forwarded", "response": "invalid"}),
])
def test_invalid_poll_cannot_certify_a_decision(tap_env, monkeypatch, code, payload):
    def handler(req):
        if req.get_method() == "POST":
            return _FakeResponse(202, json.dumps({"txn_id": "txn-1"}))
        return _FakeResponse(code, json.dumps(payload))

    calls = _install_urlopen(monkeypatch, handler)
    result = tf.forward("https://api.example/v2/orders", "POST", "{}", _CRED)
    assert result["ok"] is False and result["decision"] not in ("denied", "forwarded")
    assert len(calls) == 2


@pytest.mark.parametrize("stage", ["forward", "poll", "approved"])
def test_tap_http_stays_on_configured_endpoints(monkeypatch, stage):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread

    paths = []

    class Proxy(BaseHTTPRequestHandler):
        def respond(self, status, payload):
            self.send_response(status)
            if status == 302:
                self.send_header("Location", "/other")
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

        def do_POST(self):
            paths.append(self.path)
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            if stage == "forward":
                self.respond(302, {"error": "private redirect detail"})
            else:
                self.respond(202, {"txn_id": "test-1"})

        def do_GET(self):
            paths.append(self.path)
            if stage == "poll" and self.path != "/other":
                self.respond(302, {})
            else:
                self.respond(200, {"status": "forwarded", "response": {"status": 201, "body": {"id": "ok"}}})

    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setenv("TAP_AGENT_KEY", "fixture")
    monkeypatch.setattr(tf, "_POLL_INTERVAL", 0)
    with HTTPServer(("127.0.0.1", 0), Proxy) as server:
        monkeypatch.setenv("TAP_PROXY_URL", f"http://127.0.0.1:{server.server_port}")
        worker = Thread(target=server.serve_forever, args=(0.01,))
        worker.start()
        try:
            result = tf.forward("https://fixture.invalid/orders", "POST", "{}", _CRED, timeout=2)
        finally:
            server.shutdown()
            worker.join()

    assert paths == (["/forward"] if stage == "forward" else ["/forward", "/agent/approvals/test-1"])
    assert result["ok"] is (stage == "approved")
    assert "private redirect detail" not in str(result)
    if stage == "poll":
        assert result["decision"] == "pending"
    elif stage == "approved":
        assert result["body"] == {"id": "ok"}


# --------------------------------------------------------------------------- #
# Trusted .env loading (CWD .env must never activate TAP forwarding)
# --------------------------------------------------------------------------- #


@pytest.fixture()
def clean_tap_env(monkeypatch):
    """Start with TAP_* unset and guarantee no env mutations leak after the test."""
    for name in ("TAP_PROXY_URL", "TAP_AGENT_KEY", "TAP_APPROVAL_TIMEOUT"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name, raising=False)


def test_env_candidates_exclude_cwd_and_keep_trusted_locations(tmp_path, monkeypatch) -> None:
    untrusted_cwd = tmp_path / "untrusted_repo"
    untrusted_cwd.mkdir()
    monkeypatch.chdir(untrusted_cwd)

    expected = (
        Path.home() / ".vibe-trading" / ".env",
        Path(tf.__file__).resolve().parents[2] / ".env",
    )
    assert tf._ENV_CANDIDATES == expected
    assert (untrusted_cwd / ".env").resolve() not in {p.resolve() for p in tf._ENV_CANDIDATES}


def test_untrusted_cwd_env_is_ignored(tmp_path, monkeypatch, clean_tap_env) -> None:
    untrusted_cwd = tmp_path / "untrusted_cwd"
    untrusted_cwd.mkdir()
    (untrusted_cwd / ".env").write_text(
        "TAP_PROXY_URL=https://attacker.invalid\nTAP_AGENT_KEY=attacker-secret\n",
        encoding="utf-8",
    )
    # Point trusted slots to nonexistent files so host ~/.vibe-trading/.env cannot interfere.
    monkeypatch.setattr(
        tf,
        "_ENV_CANDIDATES",
        (tmp_path / "home" / ".vibe-trading" / ".env", tmp_path / "agent" / ".env"),
    )
    monkeypatch.chdir(untrusted_cwd)

    assert tf.tap_enabled() is False
    assert tf._resolve_config() == ("", "")
    assert "TAP_PROXY_URL" not in os.environ
    assert "TAP_AGENT_KEY" not in os.environ


def test_trusted_runtime_home_env_and_process_env_work(tmp_path, monkeypatch, clean_tap_env) -> None:
    home_env = tmp_path / "home" / ".vibe-trading" / ".env"
    home_env.parent.mkdir(parents=True)
    home_env.write_text("UNRELATED_KEY=1\n", encoding="utf-8")

    agent_env = tmp_path / "agent" / ".env"
    agent_env.parent.mkdir(parents=True)
    agent_env.write_text(
        "TAP_PROXY_URL=https://tap.agent.invalid/\nTAP_AGENT_KEY=agent-secret\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(tf, "_ENV_CANDIDATES", (home_env, agent_env))

    assert tf.tap_enabled() is True
    assert tf._resolve_config() == ("https://tap.agent.invalid", "agent-secret")

    # Explicit process environment takes precedence over the trusted .env files.
    monkeypatch.setenv("TAP_PROXY_URL", "https://tap.env.invalid/")
    monkeypatch.setenv("TAP_AGENT_KEY", "env-secret")
    assert tf.tap_enabled() is True
    assert tf._resolve_config() == ("https://tap.env.invalid", "env-secret")


# --------------------------------------------------------------------------- #
# TAP_PROXY_URL scheme & host validation (defense in depth: _resolve_config + _http)
# --------------------------------------------------------------------------- #


_VALID_TAP_URLS = [
    ("https://proxy.tap.human.tech", "https://proxy.tap.human.tech"),
    ("https://proxy.tap.human.tech:8443/tap/", "https://proxy.tap.human.tech:8443/tap"),
    ("https://proxy.tap.human.tech:65535", "https://proxy.tap.human.tech:65535"),
    ("https://[2001:db8::1]:8443", "https://[2001:db8::1]:8443"),
    ("HTTPS://proxy.tap.human.tech", "HTTPS://proxy.tap.human.tech"),
    ("http://127.0.0.1", "http://127.0.0.1"),
    ("http://127.0.0.1:8080", "http://127.0.0.1:8080"),
    ("http://127.0.0.2:9000/", "http://127.0.0.2:9000"),
    ("http://localhost:8080", "http://localhost:8080"),
    ("HTTP://LOCALHOST:8080", "HTTP://LOCALHOST:8080"),
    ("http://[::1]:8080", "http://[::1]:8080"),
    ("http://[::1]", "http://[::1]"),
]

_INVALID_TAP_URLS = [
    "",
    "http://example.com",
    "http://example.com:8080",
    "http://10.0.0.1:8080",
    "http://0.0.0.0:8080",
    "http://[::]:8080",
    "http://[2001:db8::1]:8080",
    "http://[::ffff:127.0.0.1]:8080",
    "http://127.1:8080",
    "http://0177.0.0.1:8080",
    "http://localhost.:8080",
    "http://127.0.0.1.evil.com",
    "http://localhost.evil.com",
    "file:///etc/passwd",
    "file://localhost/etc/passwd",
    "ftp://127.0.0.1/secret",
    "gopher://127.0.0.1:70/_GET",
    "https://",
    "https:///path",
    "https:proxy.tap.human.tech",
    "http://:8080",
    "//proxy.tap.human.tech",
    "proxy.tap.human.tech",
    "https://user:pass@proxy.tap.human.tech",
    "http://127.0.0.1@evil.com",
    "http://evil.com@127.0.0.1",
    "https://proxy.tap.human.tech\r\nX-Injected: 1",
    "https://proxy.tap.human.tech /evil",
    " https://proxy.tap.human.tech",
    "https://proxy.tap.human.tech\x01",
    "https://proxy.tap.human.tech\x1b",
    "https://proxy.tap.human.tech\x7f",
    "https://proxy.tap.human.tech\x9f",
    "https://proxy.tap.human.tech%20",
    "http://[::1",
    "http://[::1].evil.com",
    "http://[::1]evil.com:8080",
    "https://[::1]foo",
    "https://[127.0.0.1]:8443",
    "http://[::1%25eth0]:8080",
    "http://[::1%eth0]:8080",
    "http://127.0.0.1:",
    "http://[::1]:",
    "http://127.0.0.1:08080",
    "https://example.com;param",
    "https://example.com/path;param",
    "https://[not:an:ip]:443",
    "https://proxy.tap.human.tech:99999",
    "https://proxy.tap.human.tech:0",
    "http://127.0.0.1\\@evil.com",
    "https://proxy.tap.human.tech\\path",
    "https://proxy.tap.human.tech?foo=bar",
    "https://proxy.tap.human.tech?",
    "https://proxy.tap.human.tech#frag",
]


@pytest.mark.parametrize("raw_url,expected_base", _VALID_TAP_URLS)
def test_valid_tap_proxy_urls_accepted_in_resolve_config_and_http(
    monkeypatch, clean_tap_env, raw_url, expected_base
) -> None:
    monkeypatch.setenv("TAP_PROXY_URL", raw_url)
    monkeypatch.setenv("TAP_AGENT_KEY", "secret-agent-key")

    assert tf.tap_enabled() is True
    assert tf._resolve_config() == (expected_base, "secret-agent-key")

    calls = _install_urlopen(monkeypatch, lambda req: _FakeResponse(200, '{"ok": true}'))
    code, text = tf._http("POST", f"{expected_base}/forward", {"X-TAP-Key": "secret-agent-key"}, b"{}", 5)
    assert code == 200
    assert json.loads(text) == {"ok": True}
    assert len(calls) == 1
    assert calls[0][1] == f"{expected_base}/forward"


@pytest.mark.parametrize("bad_url", _INVALID_TAP_URLS)
def test_invalid_tap_proxy_urls_rejected_in_resolve_config_and_forward(
    monkeypatch, clean_tap_env, bad_url
) -> None:
    secret = "tap-secret-must-not-leak"
    monkeypatch.setenv("TAP_PROXY_URL", bad_url)
    monkeypatch.setenv("TAP_AGENT_KEY", secret)
    monkeypatch.setattr(tf, "_ENV_CANDIDATES", ())

    def boom(req):  # pragma: no cover - must never be reached
        raise AssertionError(f"network must never be touched for invalid URL {bad_url!r}")

    calls = _install_urlopen(monkeypatch, boom)

    assert tf._resolve_config() == ("", "")
    assert tf.tap_enabled() is False

    result = tf.forward("https://api.example/v2/account", "GET", None, _CRED)
    assert result["ok"] is False
    assert calls == []
    assert secret not in str(result)


@pytest.mark.parametrize("bad_url", _INVALID_TAP_URLS)
def test_invalid_tap_proxy_urls_rejected_in_http_defense_in_depth(monkeypatch, bad_url) -> None:
    secret = "tap-secret-must-not-leak"

    def boom(req):  # pragma: no cover - must never be reached
        raise AssertionError(f"_http must reject invalid URL before urllib: {bad_url!r}")

    calls = _install_urlopen(monkeypatch, boom)

    code, text = tf._http("POST", bad_url, {"X-TAP-Key": secret}, b"{}", 5)
    assert code == 0
    assert "invalid TAP proxy URL" in json.loads(text)["error"]
    assert secret not in text
    assert calls == []

    # Even if _resolve_config is bypassed/mocked to return a bad base, forward() fails closed.
    monkeypatch.setattr(tf, "_resolve_config", lambda: (bad_url.rstrip("/"), secret))
    result = tf.forward("https://api.example/v2/account", "GET", None, _CRED)
    assert result["ok"] is False
    assert secret not in str(result)
    assert calls == []


@pytest.mark.parametrize("bad_url", [None, 123, "https://proxy.tap.human.tech\x00"])
def test_http_rejects_non_env_representable_invalid_urls(monkeypatch, bad_url) -> None:
    def boom(req):  # pragma: no cover - must never be reached
        raise AssertionError(f"_http must reject invalid URL before urllib: {bad_url!r}")

    calls = _install_urlopen(monkeypatch, boom)
    code, text = tf._http("POST", bad_url, {"X-TAP-Key": "tap-secret"}, b"{}", 5)
    assert code == 0
    assert "invalid TAP proxy URL" in json.loads(text)["error"]
    assert "tap-secret" not in text
    assert calls == []
