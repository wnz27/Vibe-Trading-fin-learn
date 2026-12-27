"""Validate the independent v2 receipt before publishing any business fields."""

import re
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, Decimal, DecimalException, localcontext

from src.nautilus_daily.contract import number, require

PATH = set("instrument arm start end budget capital received events minutes closing".split())
INPUTS = {"trade", "mark", "warmup", "funding", "book"}
MINUTE = {"time", "wealth", "mark", "position", "floating"}
CLOSING = {"wealth", "position", "gross", "floating", "difference"}
ORDER = set("order_id leg action tier quantity price reason".split())
SIGNAL = set("price atr anchor filter_rate filter_visible_at reason".split())
FIELDS = {
    "pulse": SIGNAL,
    "signal": SIGNAL,
    "filter": SIGNAL,
    "quote": {"bid", "ask"},
    "plan": {"tiers", "budget", "unused", "reason"},
    "skip": {"reason"},
    **{k: ORDER for k in ("submit", "arrive", "accept", "update", "trigger", "reject", "cancel")},
    "fill": ORDER | set("trade_id role fee gross before after average".split()),
    "funding": {"position", "mark", "rate", "amount"},
    "rate": {"rate", "available_at"},
    "transfer": {"amount", "reason"},
    "protect": {"quantity", "stop", "take", "average"},
}
CODES = {
    "signal_id": r"(?:BTC|ETH)-USDT-SWAP\.OKX:(?:long|short):[0-9]{1,16}",
    "direction": "long|short",
    "order_id": "o[0-9]+",
    "trade_id": "t[0-9]+",
    "role": "maker|taker",
    "leg": "entry|exit",
    "action": "entry[123]|take|stop|cleanup|liquidation",
    "reason": (
        "broken|expired|duplicate|daily|wick|funding_filter|topup|withdraw|end|halted|busy|"
        "insufficient_margin|contract_limits|approved|venue_rejection|remainder|"
        "post_only|protection_canceled|timeout|protection_failed"
    ),
}


@dataclass
class Order:
    submission: dict
    remaining: Decimal
    fills: list[dict] = field(default_factory=list)
    terminal: dict | None = None

    @property
    def status(self) -> str:
        if self.terminal:
            return self.terminal["kind"]
        return "pending" if self.remaining else "full"


@dataclass
class Ledger:
    path: dict
    signals: dict[str, dict] = field(default_factory=dict)
    by_signal: dict[str, list[dict]] = field(default_factory=lambda: defaultdict(list))
    skipped: dict[str, dict] = field(default_factory=dict)
    entries: dict[str, list[Order]] = field(default_factory=lambda: defaultdict(list))
    exits: list[Order] = field(default_factory=list)
    funding: Decimal = Decimal(0)
    position: Decimal = Decimal(0)
    average: Decimal = Decimal(0)
    gross: Decimal = Decimal(0)
    fees: Decimal = Decimal(0)


def _decimal(value: str) -> Decimal:
    require(
        isinstance(value, str) and re.fullmatch(r"-?[0-9]{1,24}(?:\.[0-9]{1,48})?", value),
        "十进制数缺失或无效",
    )
    return Decimal(value)


def _header(path: dict) -> None:
    require(
        PATH <= path.keys() <= PATH | {"run_id", "path_id", "freeze_id"},
        "路径字段缺失或未脱敏",
    )
    for key in ("run_id", "path_id", "freeze_id"):
        if key in path:
            require(re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", path[key]), "路径标识无效")
    require(
        path["instrument"] in ("BTC-USDT-SWAP.OKX", "ETH-USDT-SWAP.OKX") and path["arm"] in ("A", "B"),
        "合约或路径不符",
    )
    require(
        path["received"].keys() == INPUTS and all(re.fullmatch("[0-9a-f]{64}", v) for v in path["received"].values()),
        "实收输入凭据缺失",
    )
    require(_decimal(path["capital"]) > 0 and _decimal(path["budget"]) > 0, "资金或预算无效")
    require(
        isinstance(path["events"], list) and isinstance(path["minutes"], list),
        "账本须为有序列表",
    )
    start, end = path["start"], path["end"]
    require(
        type(start) is int
        and type(end) is int
        and start < end
        and start % 60000 == end % 60000 == 0
        and len(path["minutes"]) * 60000 == end - start,
        "分钟点缺失或区间无效",
    )


def _fields(event: dict, seq: int, previous: int, end: int) -> None:
    kind = event["kind"]
    require(
        kind in FIELDS and event.keys() <= FIELDS[kind] | {"sequence", "kind", "time", "signal_id", "direction"},
        "事件字段未脱敏",
    )
    require(
        type(event["sequence"]) is int
        and event["sequence"] == seq
        and type(event["time"]) is int
        and previous <= event["time"] <= end,
        "事件缺失、重复或乱序",
    )
    if kind in ("quote", "funding", "rate", "protect", "transfer"):
        require(FIELDS[kind] <= event.keys(), "事件缺少核验字段")
    if kind in ("signal", "filter"):
        require(
            event.get("filter_visible_at", 0) <= event["time"]
            and Decimal(event["price"]) > 0
            and Decimal(event["atr"]) >= 0,
            "信号提前或缺少指标",
        )
    for key, value in event.items():
        if key in CODES:
            require(re.fullmatch(CODES[key], value), "事件类型或标识不符")
        elif key in ("tier", "tiers", "available_at", "filter_visible_at", "anchor"):
            require(type(value) is int, "档位或时刻无效")
        elif key not in ("kind", "sequence", "time"):
            _decimal(value)


def _order(ledger: Ledger, orders: dict[str, Order], event: dict) -> None:
    kind, key = event["kind"], event["order_id"]
    if kind == "submit":
        signal = event["signal_id"]
        require(
            key not in orders and signal in ledger.signals and Decimal(event["quantity"]) > 0,
            "重复或缺少对应信号的委托",
        )
        order = orders[key] = Order(event, Decimal(event["quantity"]))
        if event["leg"] == "entry":
            require(
                Decimal(event["price"]) > 0 and event["tier"] == len(ledger.entries[signal]) + 1,
                "入场价格或档位不符",
            )
            ledger.entries[signal].append(order)
        else:
            ledger.exits.append(order)
        return
    order = orders[key]
    original = order.submission
    require(
        all(event[k] == original[k] for k in ("signal_id", "leg", "tier", "action") if k in event),
        "委托关联不符",
    )
    if kind == "update":
        require(original["leg"] == "exit", "入场委托不可追价")
        order.remaining = Decimal(event["quantity"]) - sum(Decimal(f["quantity"]) for f in order.fills)
    if kind in ("cancel", "reject", "fill"):
        require(order.status == "pending", "已结束的委托不可再成交或撤余")
    if kind == "cancel":
        require(Decimal(event["quantity"]) == order.remaining, "撤余数量不符")
    if kind in ("cancel", "reject"):
        order.terminal = event
    if kind == "fill":
        quantity = Decimal(event["quantity"])
        require(
            0 < quantity <= order.remaining
            and Decimal(event["price"]) > 0
            and event["role"] in ("maker", "taker")
            and Decimal(event["fee"]) >= 0,
            "成交数量、角色或费用不符",
        )
        long = ledger.signals[original["signal_id"]]["direction"] == "long"
        change = quantity if long == (original["leg"] == "entry") else -quantity
        require(
            ledger.position == Decimal(event["before"]) and ledger.position + change == Decimal(event["after"]),
            "成交前后仓位不符",
        )
        if original["leg"] == "entry":
            basis = ledger.average * abs(ledger.position) + quantity * Decimal(event["price"])
            ledger.average = Decimal(event["average"]) if "average" in event else basis / abs(ledger.position + change)
        order.remaining -= quantity
        order.fills.append(event)
        ledger.position += change
        ledger.fees += Decimal(event["fee"])
        ledger.gross += Decimal(event["gross"])


def _events(ledger: Ledger):
    path = ledger.path
    previous = path["start"] + 1
    orders: dict[str, Order] = {}
    fills: dict[str, dict] = {}
    plans: dict[str, dict] = {}
    quoted: set[str] = set()
    for seq, event in enumerate(path["events"], 1):
        _fields(event, seq, previous, path["end"])
        # Pause before applying this event. The caller advances only through the
        # current minute close, preserving sequence within a shared timestamp.
        yield event
        previous = event["time"]
        kind = event["kind"]
        key = event.get("signal_id", "")
        if key:
            ledger.by_signal[key].append(event)
        if kind == "signal":
            require(
                key == f'{path["instrument"]}:{event["direction"]}:{previous}' and key not in ledger.signals,
                "信号标识无效或重复",
            )
            ledger.signals[key] = event
        elif kind == "quote":
            require(
                key in ledger.signals and key not in quoted and 0 < Decimal(event["bid"]) < Decimal(event["ask"]),
                "报价或信号不符",
            )
            quoted.add(key)
        elif kind == "skip":
            require(
                key in ledger.signals and key not in ledger.skipped and event["reason"],
                "缺少跳过原因或对应信号",
            )
            ledger.skipped[key] = event
        elif kind == "plan":
            require(
                key in quoted and key not in plans and Decimal(event["budget"]) == Decimal(path["budget"]),
                "入场预算或计划不符",
            )
            plans[key] = event
        elif "order_id" in FIELDS[kind]:
            if kind == "fill":
                trade = event["trade_id"]
                if trade in fills:
                    require(dict(fills[trade], sequence=seq) == event, "重复成交内容冲突")
                    continue
                fills[trade] = event
            _order(ledger, orders, event)
        elif kind == "funding":
            amount = (-ledger.position * Decimal(event["mark"]) * Decimal(event["rate"])).quantize(
                Decimal("1e-8"), rounding=ROUND_HALF_EVEN
            )
            require(
                Decimal(event["amount"]) == amount and Decimal(event["position"]) == ledger.position,
                "资金费或结算仓位不符",
            )
            ledger.funding += amount
    for key in ledger.signals:
        entries = ledger.entries[key]
        require(entries or key in ledger.skipped, "信号缺少提交或跳过决定")
        if entries:
            plan = plans[key]
            require(
                key not in ledger.skipped and len(entries) == plan["tiers"] <= (3 if path["arm"] == "A" else 1),
                "入场档数不符",
            )
            used = sum(Decimal(o.submission["price"]) * Decimal(o.submission["quantity"]) for o in entries)
            require(
                Decimal(plan["budget"]) - used == Decimal(plan["unused"]) >= 0,
                "入场预算对账不平",
            )


def _audit(path: dict) -> Ledger:
    _header(path)
    ledger = Ledger(path)
    events = _events(ledger)
    event = next(events, None)
    capital = Decimal(path["capital"])
    for i, row in enumerate(path["minutes"], 1):
        ts = path["start"] + i * 60000
        require(
            row.keys() == MINUTE and row["time"] == ts and _decimal(row["mark"]) > 0,
            "分钟字段缺失、乱序或未脱敏",
        )
        settled = False
        prior_position = ledger.position
        while event and event["time"] <= ts:
            if event["kind"] == "funding":
                require(
                    not settled
                    and event["time"] == ts
                    and ts % 28_800_000 == 0
                    and Decimal(event["mark"]) == Decimal(row["mark"]),
                    "资金费重复或结算标记价不符",
                )
                settled = True
            event = next(events, None)
        require(_decimal(row["position"]) == ledger.position, "分钟持仓不符")
        if ts % 28_800_000 == 0 and prior_position and ledger.position:
            require(settled, "持仓缺少资金费结算")
        floating = (ledger.position * (Decimal(row["mark"]) - ledger.average)).quantize(
            Decimal("1e-16"), rounding=ROUND_HALF_EVEN
        )
        require(_decimal(row["floating"]) == floating, "标记估值与浮盈不符")
        diff = _decimal(row["wealth"]) - (capital + ledger.gross + floating - ledger.fees + ledger.funding)
        require(not diff, f"分钟 {ts} 财富对账差额 {number(diff)}")
    end = path["closing"]
    require(
        end.keys() == CLOSING
        and _decimal(end["gross"]) == ledger.gross
        and _decimal(end["position"]) == ledger.position
        and _decimal(end["floating"]) == Decimal(row["floating"]),
        "期末持仓或盈亏不符",
    )
    diff = _decimal(end["wealth"]) - Decimal(row["wealth"])
    require(
        not diff and not _decimal(end["difference"]),
        f'期末财富对账差额 {number(diff or _decimal(end["difference"]))}',
    )
    return ledger


def inspect(path: dict) -> Ledger:
    """Validate path schema, event consistency and exact wealth changes."""
    try:
        with localcontext() as ctx:
            ctx.prec = 96
            return _audit(path)
    except (KeyError, TypeError, AttributeError, DecimalException) as exc:
        raise ValueError("缺少必要事件、账本或身份字段") from exc
