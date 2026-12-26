"""Read-only pre-market brief from dated observations, without model calls."""

import json
import os
import re
import sqlite3
import stat
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

MAX_BYTES = 256 * 1024


def _check(ok: object) -> None:
    if not ok:
        raise ValueError("快照字段无效")


def _symbol(value: str) -> str:
    _check(isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,23}", value.strip()))
    return value.strip().upper()


def validate_watchlist(watchlist: list[str]) -> list[str]:
    """Normalize explicitly selected instruments, preserving their order."""
    _check(isinstance(watchlist, list) and len(watchlist) <= 50)
    return list(dict.fromkeys(map(_symbol, watchlist)))


def _unique(pairs: list[tuple]) -> dict:
    values = dict(pairs)
    _check(len(values) == len(pairs))
    return values


def _snapshot(path: Path | None, gaps: list[str]) -> dict:
    if path is None:
        return {}
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            _check(stat.S_ISREG(os.fstat(fd).st_mode))
            raw = os.read(fd, MAX_BYTES + 1)
            _check(len(raw) <= MAX_BYTES)
        finally:
            os.close(fd)
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        _check(isinstance(data, dict))
        return data
    except (OSError, ValueError, RecursionError):
        gaps.append("盘前快照读取失败，请检查文件、格式和大小")
        return {}


def _start(as_of: datetime, weekend: bool = True) -> datetime:
    start = as_of - timedelta(days=1)
    while weekend and start.weekday() > 4:
        start -= timedelta(days=1)
    return start


def _origin(row: dict, as_of: datetime, *, weekend: bool = True) -> dict:
    observed = datetime.fromisoformat(row["as_of"])
    _check(observed.tzinfo is not None and _start(as_of, weekend) <= observed <= as_of)
    _check(re.fullmatch(r"[\w .-]{1,40}", row["source"]) and row["source"].strip())
    return dict(source=row["source"], as_of=observed.isoformat())


def _number(value: str) -> Decimal:
    _check(re.fullmatch(r"-?(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,12})?", value))
    return Decimal(value)


def _quote(row: dict) -> str:
    _check(_number(row["close"]) > 0 and re.fullmatch(r"[A-Z]{3,6}", row["currency"]))
    text = f"收盘 {row['close']} {row['currency']}"
    if "change_5d_pct" in row:
        _check(_number(row["change_5d_pct"]) >= -100)
        text += f" · 五日变化 {row['change_5d_pct']}%"
    if "volume_ratio" in row:
        _check(_number(row["volume_ratio"]) >= 0)
        text += f" · 成交量相对均值 {row['volume_ratio']} 倍"
    return text


def _quote_index(rows) -> dict[str, list[dict]]:
    index = defaultdict(list)
    if isinstance(rows, list):
        for row in rows:
            try:
                index[_symbol(row["symbol"])].append(row)
            except (TypeError, KeyError, ValueError):
                continue
    return index


def _quotes(rows, symbols, as_of, evidence, gaps):
    lines = []
    if not symbols:
        gaps.append("自选未配置")
    index = _quote_index(rows)
    for symbol in symbols:
        try:
            (row,) = index[symbol]
            origin = _origin(row, as_of)
            value = _quote(row)
            lines.append(f"- {symbol} · {value} · {origin['source']} · {origin['as_of']}")
            evidence.append(dict(kind="quote", symbol=symbol, **origin))
        except (TypeError, ValueError, KeyError):
            gaps.append(f"{symbol} 行情缺失、重复、过期或内容无效")
    return lines


def _weight(row: dict) -> dict:
    symbol = row["symbol"]
    venue, _, code = row["canonical_id"].partition(":")
    if code == symbol and venue not in {"CRYPTO", "UNRESOLVED"}:
        symbol = f"{symbol}.{venue}"
    percent = Decimal(str(row["weight"])) * 100
    return dict(symbol=symbol, weight_pct=f"{percent.normalize():f}")


def _portfolio() -> dict | None:
    """Use only the current selection's locally verified snapshot. Never refresh."""
    try:
        from src.portfolio import PortfolioService

        snapshot = PortfolioService().analysis_context()
        if not snapshot or not snapshot["complete"] or snapshot["totals"]["usd"] <= 0:
            return None
        _check(snapshot["fx"]["stale"] is False and not snapshot["fx"].get("unavailable_currencies"))
        _check(snapshot["account_allocation"])
        for account in snapshot["account_allocation"]:
            _check(account["environment"] in {"live", "import"} and account["status"] == "ok")
        return dict(
            source="Vibe Portfolio",
            as_of=snapshot["as_of"],
            complete=True,
            items=[_weight(row) for row in snapshot["holdings"]],
        )
    except (OSError, ImportError, sqlite3.Error, ValueError, KeyError, TypeError, ArithmeticError):
        return None


def _holdings(section, as_of, evidence, gaps):
    try:
        origin = _origin(section, as_of)
        items = section["items"]
        _check(section.get("environment", "import") in ("live", "import"))
        _check(section["complete"] is True and isinstance(items, list) and len(items) <= 50)
        positions = {}
        for row in items:
            code = _symbol(row["symbol"])
            _check(code not in positions)
            positions[code] = _number(row["weight_pct"])
    except (TypeError, ValueError, KeyError):
        gaps.append("持仓缺失、过期或不完整，跳过相关归因")
        return [], []
    evidence.append(dict(kind="holdings", **origin))
    lines = [f"{origin['source']} · {origin['as_of']}"]
    lines.extend(f"- {code} · 权重 {weight:f}%" for code, weight in positions.items())
    if not positions:
        lines.append("快照未列持仓")
    return lines, list(positions)


def _notices(items, selected, start, synced, gaps):
    relevant = []
    for row in items:
        try:
            code = _symbol(row["symbol"])
            if code not in selected:
                continue
            stamp = datetime.fromisoformat(row["published_at"])
            _check(stamp.tzinfo is not None and stamp <= synced)
            title = row["title"]
            _check(re.fullmatch(r"[\w ，。、：；（）《》【】%·“”.,():+%-]{1,160}", title) and title.strip())
            if start < stamp:
                relevant.append((stamp, code, title))
        except (TypeError, ValueError, KeyError):
            gaps.append("公告条目或发布时间无效，已跳过")
    lines = [
        f"- {code} · {title} · 发布 {stamp.isoformat()}" for stamp, code, title in sorted(relevant, reverse=True)[:5]
    ]
    if len(relevant) > len(lines):
        lines.append(f"另有 {len(relevant) - len(lines)} 条相关公告未列出，请查看原始快照。")
    return lines


def _announcements(section, selected, as_of, evidence, gaps, previous_sync):
    try:
        origin = _origin(section, as_of, weekend=False)
        items = section["items"]
        _check(isinstance(items, list))
    except (TypeError, ValueError, KeyError):
        gaps.append("公告快照缺失、过期或无效")
        return []
    evidence.append(dict(kind="announcements", **origin))
    synced = datetime.fromisoformat(origin["as_of"])
    start = previous_sync or _start(as_of)
    notices = _notices(items, selected, start, synced, gaps)
    return [f"{origin['source']} · 同步 {origin['as_of']}", *(notices or ["暂无可核验的相关条目"])]


def build_brief(
    *,
    as_of: datetime,
    watchlist: list[str],
    source: Path | None = None,
    include_portfolio: bool = False,
    previous_sync: datetime | None = None,
) -> dict:
    """Prepare Markdown and its evidence at the scheduled local cutoff.

    Args:
        as_of: Timezone-aware scheduled cutoff.
        watchlist: Selected instruments, or an empty list to use the snapshot.
        source: Local snapshot path.
        include_portfolio: Use Vibe's saved holdings instead of imported weights.
        previous_sync: Last filed announcement sync, excluded from this edition.

    Returns:
        Markdown, observation time, evidence and missing inputs.
    """
    if as_of.tzinfo is None:
        raise ValueError("盘前截止时间须含时区")
    evidence = []
    gaps = []
    snapshot = _snapshot(source, gaps)
    try:
        symbols = validate_watchlist(watchlist or snapshot.get("watchlist", []))
    except ValueError:
        gaps.append("自选代码无效")
        symbols = []
    lines = [f"# {as_of.date()} 盘前简报 · 待核实", f"计划截止 {as_of.isoformat()}", "", "## 自选行情"]
    lines.extend(_quotes(snapshot.get("quotes", []), symbols, as_of, evidence, gaps))
    section = _portfolio() if include_portfolio else snapshot.get("holdings")
    holdings, held = _holdings(section, as_of, evidence, gaps)
    lines += ["", "## 相关公告"]
    lines.extend(_announcements(snapshot.get("announcements"), set(symbols + held), as_of, evidence, gaps, previous_sync))
    lines += ["", "## 持仓快照", *holdings]
    gaps = list(dict.fromkeys(gaps))
    lines += ["", "## 数据缺口", *(["- " + gap for gap in gaps] or ["无"])]
    latest = max((r["as_of"] for r in evidence), key=datetime.fromisoformat, default="未知")
    return dict(content="\n".join(lines), data_as_of=latest, gaps=gaps, evidence=evidence)
