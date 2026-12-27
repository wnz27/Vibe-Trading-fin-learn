"""Version 1 of the read-only, UTC perpetual research handoff."""

import hashlib
import json
import os
import re
import stat
from collections.abc import Mapping
from contextlib import ExitStack
from pathlib import Path
from datetime import date, datetime, timezone, time, timedelta
from decimal import Decimal, localcontext
from typing import Any

Record = dict[str, Any]
SERIES_FILE = "series.json"
DAY = timedelta(days=1)
EXPORT_CUTOFF = timedelta(minutes=45)
READ_CUTOFF = EXPORT_CUTOFF + timedelta(minutes=1)
RETRY_INTERVAL = timedelta(minutes=5)
REVIEW_MINUTE = 15
MINUTE = 60_000_000_000
WIN_RATE_PLACES = 28
DIAGNOSTIC = "历史诊断模拟，盘口与交易规则含诊断假设，成交价格待核实。"
LEGACY = "原始诊断未封存产物哈希，无法验证历史文件是否被改动。"
BALANCE = ("account", "reserve", "withdrawn", "floating", "wealth")
COUNTS = ("signals", "submitted", "fills", "closed")
AMOUNTS = (
    "gross",
    "maker",
    "taker",
    "funding",
    "topup",
    "withdrawn",
    "wealth_delta",
    "difference",
)
METRICS = (
    *COUNTS,
    *AMOUNTS,
    "opening",
    "closing",
    "win_rate",
    "minute_count",
    "event_range",
    "run_id",
    "engine_version",
    "freeze_id",
    "data_as_of",
)


class Invalid(ValueError):
    """A safe, human-readable rejection without untrusted input values."""


def require(condition: object, message: str) -> None:
    """Reject invalid evidence using a fixed diagnostic."""
    if not condition:
        raise Invalid(message)


def digest(data: Mapping[str, Any]) -> str:
    """Hash a canonical JSON object."""
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def identifier(value: str) -> str:
    """Allow only simple, bounded identifiers as publication components."""
    require(
        isinstance(value, str)
        and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", value),
        "序列或来源标识无效",
    )
    return value


def start(day: date) -> datetime:
    """Return the UTC opening instant, excluded from daily flows."""
    return datetime.combine(day, time(), timezone.utc)


def number(value: Decimal) -> str:
    """Format exact balances without exponents or insignificant zeros."""
    if not value:
        return "0"
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def balanced(account: Decimal, reserve: Decimal, withdrawn: Decimal, wealth: Decimal) -> bool:
    """External reserves and cumulative withdrawals cannot be negative."""
    return min(reserve, withdrawn) >= 0 and account + reserve + withdrawn == wealth


def reconcile(data: Record) -> None:
    """Check wealth components, internal transfers and the exact daily attribution."""
    a, b = data["opening"], data["closing"]
    for state in (a, b):
        require(
            balanced(*(Decimal(state[k]) for k in ("account", "reserve", "withdrawn", "wealth"))),
            "财富分项对账不平",
        )
    require(
        Decimal(a["reserve"]) - Decimal(b["reserve"]) == Decimal(data["topup"])
        and Decimal(b["withdrawn"]) - Decimal(a["withdrawn"])
        == Decimal(data["withdrawn"]),
        "划转对账不平",
    )
    delta = Decimal(b["wealth"]) - Decimal(a["wealth"])
    expected = (
        Decimal(data["gross"])
        + Decimal(b["floating"])
        - Decimal(a["floating"])
        - Decimal(data["maker"])
        - Decimal(data["taker"])
        + Decimal(data["funding"])
    )
    require(
        delta == expected == Decimal(data["wealth_delta"])
        and Decimal(data["difference"]) == 0,
        "当日盈亏对账不平",
    )


def fingerprint(data: Record) -> str:
    """Identify evidence independently of transport and revision metadata."""
    return digest(
        {
            k: v
            for k, v in data.items()
            if k not in ("published_at", "revision", "supersedes", "reason")
        }
    )


BINDING = {
    "series_id",
    "source_task",
    "mode",
    "strategy_version",
    "symbol",
    "capital",
    "currency",
    "timezone",
    "path_id",
}
FIELDS = BINDING.union(
    METRICS,
    {
        "schema_version",
        "research_date",
        "revision",
        "supersedes",
        "reason",
        "period_start",
        "period_end",
        "published_at",
        "status",
        "warnings",
        "gaps",
    },
)
OKX_REPAIR = "补齐 OKX 历史盘口，重算连续账本"
REASONS = (
    OKX_REPAIR,
    "补齐缺失数据",
    "修正账本",
    "更正事件",
    "更新冻结记录",
    "更正覆盖范围",
    "更正来源",
)
PROVENANCE = ("run_id", "engine_version", "freeze_id")
GAP_FIELDS = {"gap_start", "gap_end", "affected"}
VALUATION = ["minute_count", "opening", "closing", "wealth_delta", "difference"]
ALL_IMPACTS = list(COUNTS + AMOUNTS) + ["win_rate", "opening", "closing"]
GAPS = (
    "运行、引擎或冻结标识无效",
    "原始产物与封存记录不符",
    "研究未成功结束",
    "冻结记录不一致",
    "事件覆盖不完整",
    "资金划转失败",
    "分钟点缺失、重复或乱序",
    "分钟财富不平",
    "缺少期初或完整分钟账本",
    "成交费用类型未知",
    "费用或划转金额无效",
    "来源或冻结策略不符",
    "研究区间未覆盖目标日",
    "缺少结束快照",
    "初始分配未核实",
    "原始审计对账不平",
    "事件缺失或乱序",
    "正式校验未通过",
    "未收到成功结束登记",
    "上游已尝试，结束登记未完成",
    "存在多个候选运行",
    "来源与结束登记不一致",
    "来源文件缺失或损坏",
    "财富分项对账不平",
    "划转对账不平",
    "当日盈亏对账不平",
    "运行标识不一致",
    "路径与冻结计划不符",
)


def _matches(value: Any, pattern: str) -> bool:
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def _amount(value: Any, name: str) -> Decimal:
    require(
        _matches(value, r"-?(?:0|[1-9][0-9]{0,23})(?:\.[0-9]{1,48})?"),
        f"{name} 须为十进制字符串",
    )
    return Decimal(value)


def validate_binding(binding: Record, series: str) -> None:
    """Validate all immutable dimensions of a single series."""
    require(
        set(binding) == BINDING and binding["series_id"] == identifier(series),
        "序列绑定不一致",
    )
    identifier(binding["source_task"])
    require(
        binding["timezone"] == "UTC"
        and binding["currency"] == "USDT"
        and binding["mode"] in ("simulation", "diagnostic"),
        "用途、币种或时区不符",
    )
    require(
        _matches(binding["strategy_version"], r"[a-f0-9]{64}")
        and _matches(binding["symbol"], r"[A-Z0-9]{2,16}USDT")
        and _amount(binding["capital"], "capital") > 0,
        "策略或情景无效",
    )
    require(
        identifier(binding["path_id"]).startswith(
            f"{binding['symbol']}-{binding['capital']}-"
        ),
        "模拟路径不符",
    )


def validate_provenance(data: Record) -> None:
    """Check the run and its immutable engine and freeze identifiers."""
    require(
        _matches(data["run_id"], r"run-[a-f0-9]{32}")
        and _matches(data["engine_version"], r"2\.[0-9]{1,6}\.[0-9]{1,6}(?:rc[0-9]+)?")
        and _matches(data["freeze_id"], r"[a-f0-9]{64}"),
        "运行、引擎或冻结标识无效",
    )


def _validate_revision(data: Record, revision: int) -> None:
    require(
        type(data["revision"]) is int and data["revision"] == revision,
        "修订号与文件名不符",
    )
    if revision == 1:
        require(data["supersedes"] is None and data["reason"] is None, "首版不能有前版")
    else:
        require(
            type(data["supersedes"]) is int
            and data["supersedes"] == revision - 1
            and data["reason"] in REASONS,
            "修订前版或更正原因无效",
        )


def _validate_publication(data: Record, day: date) -> None:
    require(
        _matches(
            data["published_at"],
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](?:\.[0-9]{1,9})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])",
        ),
        "发布时间或时区无效",
    )
    try:
        published = datetime.fromisoformat(data["published_at"])
    except (ValueError, TypeError):
        raise Invalid("发布时间或时区无效") from None
    require(published >= start(day + DAY), "发布时间早于日结")


def _validate_gap_times(data: Record) -> None:
    for field in ("gap_start", "gap_end"):
        require(
            _matches(
                data[field],
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-5][0-9]:00\+00:00",
            )
            and data[field][:10] in (data["research_date"], data["period_end"][:10])
            and data["period_start"] <= data[field] <= data["period_end"],
            "缺口时间无效",
        )
    require(data["gap_start"] <= data["gap_end"], "缺口时间无效")


def _validate_gap(data: Record) -> None:
    _validate_gap_times(data)
    require(
        data["affected"] in (VALUATION, ALL_IMPACTS)
        and all(data[k] is None for k in METRICS if k not in PROVENANCE)
        and isinstance(data["gaps"], list)
        and len(data["gaps"]) == 1
        and data["gaps"][0] in GAPS,
        "缺口原因或未知指标无效",
    )


def _validate_activity(data: Record) -> None:
    for key in COUNTS:
        require(
            type(data[key]) is int and 0 <= data[key] < 2**63, f"{key} 须为非负整数"
        )
    span = data["event_range"]
    activity = sum(data[k] for k in COUNTS[:3]) + _validate_flows(data)
    require(
        (span is None and not activity)
        or (
            isinstance(span, list)
            and len(span) == 2
            and all(type(i) is int for i in span)
            and 0 <= span[0] <= span[1] < 2**63
            and span[1] - span[0] + 1 >= activity
        ),
        "事件范围与活动不符",
    )


def _validate_win_rate(data: Record) -> None:
    closed = data["closed"]
    require(closed <= data["fills"], "胜率或样本无效")
    if not closed:
        require(data["win_rate"] is None, "胜率或样本无效")
        return
    rate = _amount(data["win_rate"], "win_rate")
    # The publisher rounds a whole number of winning trades to 28 decimal places.
    wins = round(rate * closed)
    require(
        0 <= rate <= 1 and round(Decimal(wins) / closed, WIN_RATE_PLACES) == rate,
        "胜率或样本无效",
    )


def _validate_balances(data: Record) -> None:
    for field in ("opening", "closing"):
        state = data[field]
        require(isinstance(state, dict) and set(state) == set(BALANCE), "账本字段错误")
        for key in BALANCE:
            _amount(state[key], key)


def _validate_flows(data: Record) -> int:
    """Count the minimum number of cash events separate from fills."""
    events = 0
    for key in AMOUNTS:
        amount = _amount(data[key], key)
        if key in ("maker", "taker", "topup", "withdrawn"):
            require(amount >= 0, "费用或划转金额无效")
        if not data["fills"] and key in ("maker", "taker", "gross"):
            require(not amount, "活动记录与账目不符")
        if amount and key in ("funding", "topup", "withdrawn"):
            events += 1
    return events


def _validate_header(data: Record, binding: Record, day: date, revision: int) -> None:
    require(
        type(data["schema_version"]) is int and data["schema_version"] == 1,
        "未知摘要版本",
    )
    require(all(data[k] == binding[k] for k in BINDING), "来源与项目绑定不符")
    require(
        data["research_date"] == day.isoformat()
        and data["period_start"] == start(day).isoformat()
        and data["period_end"] == start(day + DAY).isoformat(),
        "研究日或日界不符",
    )
    _validate_revision(data, revision)
    _validate_publication(data, day)
    require(
        (
            data["warnings"] in ([DIAGNOSTIC], [DIAGNOSTIC, LEGACY])
            if binding["mode"] == "diagnostic"
            else data["warnings"] == []
        ),
        "诊断警告不符",
    )


def validate(data: Record, binding: Record, day: date, revision: int) -> None:
    """Check the closed schema and exact financial identities before publication or filing."""
    gap = data.get("status") == "gap"
    require(
        set(data) == (FIELDS | GAP_FIELDS if gap else FIELDS),
        "摘要字段缺失或包含未授权字段",
    )
    _validate_header(data, binding, day, revision)
    if not gap or any(data[k] is not None for k in PROVENANCE):
        validate_provenance(data)
    if gap:
        _validate_gap(data)
        return
    require(data["status"] == "complete" and data["gaps"] == [], "质量状态无效")
    require(data["data_as_of"] == data["period_end"], "截止时间未覆盖研究日")
    require(
        type(data["minute_count"]) is int and data["minute_count"] == 1440,
        "分钟覆盖不足",
    )
    validate_metrics(data)


def validate_metrics(data: Record) -> None:
    """Reject invalid daily totals before publication and again on receipt."""
    _validate_activity(data)
    _validate_balances(data)
    with localcontext() as ctx:
        ctx.prec = 96
        _validate_win_rate(data)
        reconcile(data)


def _unique(pairs: list[tuple[str, Any]]) -> Record:
    result = dict(pairs)
    require(len(result) == len(pairs), "JSON 字段重复")
    return result


def parse_record(raw: bytes | str) -> Record:
    """Require an unambiguous JSON object at both ends of the handoff."""
    try:
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        result = json.loads(text, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise Invalid("摘要 JSON 解析失败") from None
    require(isinstance(result, dict), "摘要须为 JSON 对象")
    return result


def _open(
    stack: ExitStack, name: str, directory: int | None = None, *, file: bool = False
) -> int:
    # Directory descriptors pin each component against symlink swaps.
    flags = os.O_RDONLY | os.O_NOFOLLOW | (os.O_NONBLOCK if file else os.O_DIRECTORY)
    try:
        fd = os.open(name, flags, dir_fd=directory)
    except FileNotFoundError:
        raise
    except OSError:
        raise Invalid("读取失败，请检查发布区权限、文件类型或越界链接") from None
    stack.callback(os.close, fd)
    return fd


def _read(fd: int, name: str) -> Record:
    with ExitStack() as stack:
        source = _open(stack, name, fd, file=True)
        info = os.fstat(source)
        require(
            stat.S_ISREG(info.st_mode) and info.st_size <= 65536,
            "摘要文件类型或大小无效",
        )
        return parse_record(os.read(source, 65537))


def read_binding(root: Path, series: str) -> Record:
    """Load a dedicated, operator-published descriptor."""
    with ExitStack() as stack:
        parent = _open(stack, str(root))
        result = _read(_open(stack, identifier(series), parent), SERIES_FILE)
    validate_binding(result, series)
    return result


def read_day(
    root: Path,
    binding: Record,
    day: date,
    known: dict[int, str] | None = None,
    *,
    revision: int | None = None,
) -> Record:
    """Return the selected or latest revision only after verifying the entire chain."""
    with ExitStack() as stack:
        parent = _open(stack, str(root))
        series = _open(stack, identifier(binding["series_id"]), parent)
        folder = _open(stack, day.isoformat(), series)
        names = [n for n in os.listdir(folder) if re.fullmatch(r"[0-9]+\.json", n)]
        if not names:
            raise FileNotFoundError
        require(
            all(re.fullmatch(r"[1-9][0-9]{0,8}\.json", n) for n in names),
            "修订文件名无效",
        )
        require(max(int(n[:-5]) for n in names) == len(names), "修订链不连续")
        selected = len(names) if revision is None else revision
        require(type(selected) is int and 1 <= selected <= len(names), "指定摘要修订不存在")
        result: Record = {}
        for seq in range(1, len(names) + 1):
            data = _read(folder, f"{seq}.json")
            validate(data, binding, day, seq)
            if seq == selected:
                result = data
            if known is not None:
                revision_hash = digest(
                    {k: v for k, v in data.items() if k != "published_at"}
                )
                require(
                    known.setdefault(seq, revision_hash) == revision_hash,
                    "同修订内容冲突",
                )
        return result
