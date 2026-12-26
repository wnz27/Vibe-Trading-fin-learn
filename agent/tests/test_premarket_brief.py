"""Scheduled pre-market briefs use only the inputs visible at their cutoff."""

import json
from datetime import datetime

import pytest

from src.premarket import build_brief

CUTOFF = datetime.fromisoformat("2026-12-28T08:30:00+08:00")
CLOSE = "2026-12-25T15:00:00+08:00"
SYNC = "2026-12-28T08:15:00+08:00"
SYMBOL = "600519.SH"


@pytest.fixture
def render(tmp_path):
    def make(snapshot, watchlist=None, **kwargs):
        source = tmp_path / "morning.json"
        source.write_text(json.dumps(snapshot), encoding="utf-8")
        return build_brief(as_of=CUTOFF, source=source, watchlist=watchlist or [], **kwargs)

    return make


def test_monday_watchlist_uses_friday_close_and_preserves_provenance(render):
    brief = render(
        {
            "watchlist": [SYMBOL],
            "quotes": [
                {
                    "symbol": SYMBOL,
                    "close": "1234.56",
                    "currency": "CNY",
                    "source": "SSE",
                    "as_of": CLOSE,
                    "change_5d_pct": "-3.2",
                    "volume_ratio": "1.8",
                }
            ],
        }
    )
    for value in (SYMBOL, CLOSE, "1234.56 CNY", "SSE", "-3.2%", "1.8"):
        assert value in brief["content"]
    assert brief["data_as_of"] == CLOSE
    assert any("公告" in gap for gap in brief["gaps"])
    assert brief["evidence"][0]["source"] == "SSE"
    assert brief["evidence"][0]["as_of"] == CLOSE


@pytest.mark.parametrize("when", ["2026-12-24T09:00:00+08:00", "2026-12-28T08:30:01+08:00", "2026-12-28"])
def test_invalid_cutoff_or_old_quote_is_never_a_current_value(render, when):
    brief = render(
        {
            "quotes": [{"symbol": SYMBOL, "close": "9876.1", "currency": "CNY", "source": "SSE", "as_of": when}],
        },
        [SYMBOL],
    )
    assert "9876.1" not in str(brief)
    assert any(SYMBOL in gap for gap in brief["gaps"])
    assert brief["data_as_of"] == "未知" and not brief["evidence"]


def test_no_inputs_do_not_invent_securities_or_activity():
    brief = build_brief(as_of=CUTOFF, watchlist=[])
    assert brief["data_as_of"] == "未知" and brief["evidence"] == []
    assert all(word in brief["content"] for word in ["自选", "公告", "持仓", "缺口"])
    assert "无新增公告" not in brief["content"]


@pytest.mark.parametrize(
    "corrupt",
    [b"{", b"[]", b'{"watchlist":[],"watchlist":[]}', b"{}" + b" " * 262144],
    ids=["truncated", "array", "duplicate", "oversized"],
)
def test_input_errors_become_local_gaps(tmp_path, corrupt):
    source = tmp_path / "private-snapshot.json"
    source.write_bytes(corrupt)
    report = build_brief(as_of=CUTOFF, watchlist=[SYMBOL], source=source)
    assert report["gaps"] and report["data_as_of"] == "未知"
    assert "private-snapshot" not in str(report)
    assert any("读取" in reason for reason in report["gaps"])


@pytest.mark.parametrize(
    "damage",
    [
        {"close": "NaN"},
        {"volume_ratio": "-1"},
        {"source": "<html>"},
        {"change_5d_pct": False},
        {"currency": "CNY\n## fake"},
        {"close": "0"},
        {"close": "1e200"},
    ],
)
def test_selection_and_quote_validation_are_per_symbol(render, damage):
    row = dict(symbol=SYMBOL, close="1234.56", currency="CNY", source="SSE", as_of=CLOSE)
    other = dict(row, symbol="600000.SH", close="55.5")
    report = render(
        {
            "watchlist": ["600111.SH"],
            "quotes": [dict(row, **damage), other, dict(row, symbol="600111.SH")],
        },
        [SYMBOL, other["symbol"]],
    )
    assert "600111.SH" not in str(report)
    assert "55.5 CNY" in report["content"]
    assert [e["symbol"] for e in report["evidence"]] == ["600000.SH"]
    assert any(SYMBOL in reason for reason in report["gaps"])


def test_rejects_ambiguous_cutoff_and_does_not_display_untrusted_codes(render):
    with pytest.raises(ValueError):
        build_brief(as_of=CUTOFF.replace(tzinfo=None), watchlist=[])
    report = render({"watchlist": ["[bad](file:///private/bad)"]})
    assert "private" not in str(report)
    assert any("自选" in reason for reason in report["gaps"])


def test_watchlist_validation_before_scheduling():
    from src.premarket import validate_watchlist

    assert validate_watchlist([]) == []
    assert validate_watchlist([" aapl.us ", "AAPL.US", "BTCUSDT"]) == ["AAPL.US", "BTCUSDT"]
    for symbols in ([""], ["bad##"], ["x" * 25], ["A"] * 51, [False], "AAPL.US"):
        with pytest.raises(ValueError):
            validate_watchlist(symbols)


@pytest.fixture
def holdings():
    return dict(
        source="导入",
        as_of=SYNC,
        complete=True,
        items=[dict(symbol="AAPL.US", weight_pct="10.25", account="private-account", quantity="123456")],
    )


def test_local_holdings_display_only_weights_without_account_data(render, holdings):
    report = render({"holdings": holdings})
    assert all(s in report["content"] for s in ("AAPL.US", "10.25%", "导入", SYNC))
    assert not any(s in str(report) for s in ("private-account", "123456"))
    assert not any("持仓" in reason for reason in report["gaps"])
    assert report["data_as_of"] == SYNC


@pytest.mark.parametrize(
    "change",
    [
        dict(as_of="2026-12-24T23:59:59+08:00"),
        dict(complete=False),
        dict(complete=1),
        dict(as_of="2026-12-28T08:31:00+08:00"),
        dict(items=[dict(symbol="AAPL.US", weight_pct="inf")]),
    ],
)
def test_skip_stale_partial_or_invalid_holdings_in_full(render, holdings, change):
    report = render({"holdings": dict(holdings, **change)})
    assert "10.25" not in str(report) and "AAPL.US" not in str(report)
    assert any("持仓" in gap for gap in report["gaps"])
    assert "归因" in report["content"] and report["data_as_of"] == "未知"


@pytest.fixture
def notices():
    return dict(
        source="SSE",
        as_of=SYNC,
        items=[
            dict(symbol=SYMBOL, title="调整分红方案", published_at="2026-12-25T20:00:00+08:00"),
            dict(symbol="AAPL.US", title="季度业绩公告", published_at="2026-12-28T07:00:00+08:00"),
            dict(symbol="UNKNOWN", title="无关证券", published_at=SYNC),
            dict(symbol=SYMBOL, title="更早公告", published_at="2026-12-23T17:59:00+08:00"),
        ],
    )


def test_announcement_titles_match_watchlist_or_valid_holdings_and_have_dates(render, holdings, notices):
    report = render(
        {
            "watchlist": [SYMBOL],
            "quotes": [dict(symbol=SYMBOL, source="SSE", as_of=CLOSE, close="12.2", currency="CNY")],
            "announcements": notices,
            "holdings": holdings,
        }
    )
    assert report["gaps"] == []
    assert report["data_as_of"] == SYNC
    text = report["content"]
    assert "无关证券" not in text and "更早公告" not in text
    assert text.index("季度业绩公告") < text.index("调整分红方案")
    assert all(r["published_at"] in text for r in notices["items"][:2])
    assert "公告" in text and "SSE" in text


@pytest.mark.parametrize(
    "fault",
    [
        {"published_at": "2026-12-28T08:20:00+08:00"},
        {"published_at": "2026-12-28T08:35:00+08:00"},
        {"title": "![私有](file:///private/sensitive)"},
        {"title": "伪造\n## 标题"},
    ],
)
def test_future_or_non_text_notice_is_a_visible_gap(render, notices, fault):
    notices["items"] = [dict(notices["items"][0], **fault)]
    report = render({"announcements": notices}, [SYMBOL])
    assert any("公告" in reason for reason in report["gaps"])
    assert all(value not in str(report) for value in ("调整分红", "私有", "伪造", "无新增"))


def test_outdated_feed_does_not_claim_no_notices(render, notices):
    notices["as_of"] = CLOSE
    report = render({"announcements": notices}, [SYMBOL])
    assert any("公告" in reason and "过期" in reason for reason in report["gaps"])
    assert "调整分红" not in str(report)


@pytest.fixture
def portfolio_context(monkeypatch):
    from src.portfolio import PortfolioService

    context = dict(
        as_of=SYNC,
        complete=True,
        fx={"stale": False},
        totals={"usd": 27891},
        account_allocation=[dict(environment="live", status="ok", broker_alias="private-name")],
        holdings=[dict(symbol="AAPL", canonical_id="US:AAPL", weight=0.125, market_value_usd=3486.375)],
    )
    monkeypatch.setattr(PortfolioService, "analysis_context", lambda self: context)
    monkeypatch.setattr(PortfolioService, "refresh", lambda self: pytest.fail("no connector refresh"))
    return context


def test_portfolio_opt_in_projects_only_read_only_validated_weights(render, portfolio_context, notices):
    assert "AAPL" not in str(render({"announcements": notices}))
    report = render({"announcements": notices}, include_portfolio=True)
    assert all(x in report["content"] for x in ("Vibe Portfolio", "12.5%", "AAPL.US", "季度业绩公告"))
    assert all(x not in str(report) for x in ("27891", "3486.375", "private-name"))


@pytest.mark.parametrize(
    "damage",
    [
        dict(complete=False),
        dict(as_of="2026-12-01T08:00:00+08:00"),
        dict(fx={"stale": True}),
        dict(account_allocation=[dict(environment="paper", status="ok")]),
        dict(holdings=[dict(symbol="AAPL", canonical_id="US:AAPL", weight=None)]),
        dict(totals={"usd": 0}),
    ],
)
def test_unusable_portfolio_does_not_fall_back_to_a_different_source(render, holdings, portfolio_context, damage):
    portfolio_context.update(damage)
    report = render({"holdings": holdings}, include_portfolio=True)
    assert "AAPL" not in str(report)
    assert any("持仓" in gap for gap in report["gaps"])


def test_quote_and_watchlist_use_the_same_symbol_identity(render):
    quote = dict(symbol="aapl.us", source="NASDAQ", as_of=SYNC, close="100.0", currency="USD")
    report = render({"quotes": [quote]}, ["aapl.us"])
    assert "100.0 USD" in report["content"]
    ambiguous = render({"quotes": [quote, dict(quote, symbol="AAPL.US")]}, ["aapl.us"])
    assert "100.0 USD" not in ambiguous["content"]
    assert any("AAPL.US" in reason for reason in ambiguous["gaps"])


def test_local_simulation_does_not_enter_owner_holdings(render, holdings):
    report = render({"holdings": dict(holdings, environment="paper")})
    assert "10.25%" not in report["content"]
    assert any("持仓" in reason for reason in report["gaps"])


def test_missing_or_linked_snapshot_stays_a_gap(tmp_path):
    link = tmp_path / "snapshot.json"
    assert build_brief(as_of=CUTOFF, source=link, watchlist=[])["gaps"]
    another = tmp_path / "unrelated.json"
    another.write_text(json.dumps({"watchlist": ["OTHER.US"]}))
    link.symlink_to(another)
    assert "OTHER.US" not in str(build_brief(as_of=CUTOFF, source=link, watchlist=[]))


def test_documented_maximum_snapshot_preserves_the_last_instrument(tmp_path, holdings):
    symbols = [f"{600000 + i}.SH" for i in range(50)]
    holdings["items"] = [dict(symbol=code, weight_pct="2") for code in symbols]
    quotes = [dict(symbol=code, source="SSE", as_of=CLOSE, close="10", currency="CNY") for code in symbols]
    source = tmp_path / "full.json"
    data = json.dumps(dict(watchlist=symbols, holdings=holdings, quotes=quotes))
    source.write_bytes(data.encode().ljust(256 * 1024))
    brief = build_brief(as_of=CUTOFF, source=source, watchlist=[])
    assert "600049.SH · 收盘 10 CNY" in brief["content"]
    assert "600049.SH · 权重 2%" in brief["content"]


def test_prior_cutoff_quote_and_exactly_synchronized_notice_are_not_lost_or_repeated(render):
    previous = "2026-12-25T00:30:00Z"  # Previous weekday, 08:30 in Shanghai.
    quote = dict(symbol=SYMBOL, as_of=previous, source="SSE", close="0.84", currency="CNY", volume_ratio="0")
    feed = dict(
        source="SSE",
        as_of=CUTOFF.isoformat(),
        items=[
            dict(symbol=SYMBOL, title="上期已收录", published_at=previous),
            dict(symbol=SYMBOL, title="本次同步发布", published_at=CUTOFF.isoformat()),
        ],
    )
    report = render({"quotes": [None, quote], "announcements": feed}, [SYMBOL])
    assert "0.84 CNY" in report["content"] and "均值 0 倍" in report["content"]
    assert "上期已收录" not in report["content"] and "本次同步发布" in report["content"]
    assert report["data_as_of"] == CUTOFF.isoformat()


def test_empty_but_complete_holdings_differ_from_an_unavailable_snapshot(render, holdings):
    report = render({"holdings": dict(holdings, items=[])})
    assert "快照未列持仓" in report["content"]
    assert not any("持仓" in reason for reason in report["gaps"])


def test_small_spot_balance_keeps_its_original_code_and_weight(render, portfolio_context):
    portfolio_context.update(totals={"usd": 0.75}, holdings=[dict(symbol="BTC", canonical_id="CRYPTO:BTC", weight=1)])
    report = render({}, include_portfolio=True)
    assert "BTC · 权重 100%" in report["content"]
    assert "BTC.CRYPTO" not in report["content"]


def test_non_ascii_quote_cannot_alias_a_watchlist_code(render) -> None:
    quote = dict(symbol="MſFT", source="NASDAQ", as_of=SYNC, close="99", currency="USD")
    report = render({"quotes": [quote, dict(quote, symbol="AAPL", close="123")]}, ["MSFT", "AAPL"])
    assert "99 USD" not in report["content"]
    assert "123 USD" in report["content"]
    assert any("MSFT" in reason for reason in report["gaps"])


def test_announcement_limit_discloses_omitted_count(render, notices) -> None:
    notices["items"] = [
        dict(symbol=SYMBOL, title=f"公告第{i}项", published_at=f"2026-12-28T07:0{i}:00+08:00")
        for i in range(7)
    ]
    text = render({"announcements": notices}, [SYMBOL])["content"]
    assert "公告第1项" not in text and "公告第2项" in text
    assert "另有 2 条" in text
    notices["items"] = notices["items"][:5]
    assert "另有" not in render({"announcements": notices}, [SYMBOL])["content"]
