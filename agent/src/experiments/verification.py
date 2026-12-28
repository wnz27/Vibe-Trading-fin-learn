"""Validate the independent v2 receipt before publishing any business fields."""

import re
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, Decimal, DecimalException, localcontext

from src.nautilus_daily.contract import Invalid, number, require

MINUTE_MS = 60_000
SETTLEMENT_MS = 8 * 60 * MINUTE_MS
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
    arrival: int | None = None

    @property
    def status(self) -> str:
        if self.terminal:
            return self.terminal["kind"]
        return "pending" if self.remaining else "full"


@dataclass
class Ledger:
    path: dict
    orders: dict[str, Order] = field(default_factory=dict)
    quotes: set[str] = field(default_factory=set)
    plans: dict[str, dict] = field(default_factory=dict)
    trades: dict[str, dict] = field(default_factory=dict)
    signals: dict[str, dict] = field(default_factory=dict)
    by_signal: dict[str, list[dict]] = field(default_factory=lambda: defaultdict(list))
    skipped: dict[str, dict] = field(default_factory=dict)
    entries: dict[str, list[Order]] = field(default_factory=lambda: defaultdict(list))
    exits: list[Order] = field(default_factory=list)
    funding: Decimal = Decimal(0)
    position: Decimal = Decimal(0)
    average: Decimal = Decimal(0)
    basis: Decimal = Decimal(0)
    realized: Decimal = Decimal(0)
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
    _window(path)


def _window(path: dict) -> None:
    start, end = path["start"], path["end"]
    require(
        type(start) is int
        and type(end) is int
        and start < end
        and start % MINUTE_MS == end % MINUTE_MS == 0
        and len(path["minutes"]) * MINUTE_MS == end - start,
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
    _values(event)
    if kind in ("pulse", "signal", "filter"):
        _indicators(event)


def _indicators(event: dict) -> None:
    if "anchor" in event:
        require(event["anchor"] <= event["time"], "脉冲晚于信号")
    if event["kind"] != "pulse":
        require(
            event.get("filter_visible_at", event["time"]) <= event["time"]
            and Decimal(event["price"]) > 0
            and Decimal(event["atr"]) >= 0,
            "信号提前或缺少指标",
        )


def _values(event: dict) -> None:
    for key, value in event.items():
        if key in CODES:
            require(re.fullmatch(CODES[key], value), "事件类型或标识不符")
        elif key in ("tier", "tiers", "available_at", "filter_visible_at", "anchor"):
            require(type(value) is int, "档位或时刻无效")
        elif key not in ("kind", "sequence", "time"):
            _decimal(value)


def _submit(ledger: Ledger, event: dict) -> None:
    key, signal = event["order_id"], event["signal_id"]
    quantity = Decimal(event["quantity"])
    require(key not in ledger.orders and signal in ledger.signals and quantity > 0, "重复或缺少对应信号的委托")
    order = ledger.orders[key] = Order(event, quantity)
    if event["leg"] == "exit":
        ledger.exits.append(order)
        return
    require(signal in ledger.plans, "提交前缺少入场计划")
    entries = ledger.entries[signal]
    require(Decimal(event["price"]) > 0 and event["tier"] == len(entries) + 1, "入场价格或档位不符")
    entries.append(order)


def _entry(ledger: Ledger, order: Order, event: dict) -> None:
    if order.arrival is None:
        raise Invalid("成交前缺少委托到达记录")
    first = (order.arrival + MINUTE_MS - 1) // MINUTE_MS * MINUTE_MS + MINUTE_MS
    ts = event["time"]
    require(ts % MINUTE_MS == 0 and ts >= first, "成交未等待首根完整分钟线")
    if ledger.path["arm"] == "B":
        require(ts == first, "主动入场只能撮合一次")
    require(not Decimal(event["gross"]), "入场不得确认已实现盈亏")
    ledger.basis += Decimal(event["quantity"]) * Decimal(event["price"])
    ledger.average = ledger.basis / abs(Decimal(event["after"]))


def _exit(ledger: Ledger, event: dict, change: Decimal) -> None:
    quantity, held = abs(change), abs(ledger.position)
    require(quantity <= held and change.is_signed() != ledger.position.is_signed(), "退出数量超过实际持仓")
    closing = quantity == held
    cost = ledger.basis if closing else ledger.basis * quantity / held
    ledger.basis -= cost
    prior = _money(ledger.realized)
    gain = Decimal(event["price"]) * quantity - cost
    ledger.realized += -gain if ledger.position.is_signed() else gain
    require(Decimal(event["gross"]) == _money(ledger.realized) - prior, "退出已实现盈亏与持仓成本不符")
    if closing:
        ledger.realized = Decimal()


def _money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("1e-16"), rounding=ROUND_HALF_EVEN)


def _fill(ledger: Ledger, order: Order, event: dict) -> None:
    quantity = Decimal(event["quantity"])
    require("role" in event, "缺少成交角色")
    require(
        0 < quantity <= order.remaining and Decimal(event["price"]) > 0 and Decimal(event["fee"]) >= 0,
        "成交数量、价格或费用不符",
    )
    original = order.submission
    long = ledger.signals[original["signal_id"]]["direction"] == "long"
    entry = original["leg"] == "entry"
    change = quantity if long == entry else -quantity
    require(
        ledger.position == Decimal(event["before"]) and ledger.position + change == Decimal(event["after"]),
        "成交前后仓位不符",
    )
    # Match v2's cost allocation precision. Only round cumulative realized P&L.
    with localcontext() as ctx:
        ctx.prec = 28
        if entry:
            _entry(ledger, order, event)
        else:
            _exit(ledger, event, change)
    if "average" in event:
        require(Decimal(event["average"]) == ledger.average, "成交均价与持仓成本不符")
    order.remaining -= quantity
    order.fills.append(event)
    ledger.position += change
    ledger.fees += Decimal(event["fee"])
    ledger.gross += Decimal(event["gross"])


def _update(order: Order, event: dict) -> None:
    require(order.submission["leg"] == "exit" and order.status == "pending", "仅未结退出委托可更新")
    order.remaining = Decimal(event["quantity"]) - sum(Decimal(f["quantity"]) for f in order.fills)
    require(order.remaining >= 0, "更新数量低于已成交量")


def _order(ledger: Ledger, event: dict) -> None:
    kind = event["kind"]
    order = ledger.orders[event["order_id"]]
    original = order.submission
    require(all(event[k] == original[k] for k in ("signal_id", "leg", "tier", "action") if k in event), "委托关联不符")
    if kind == "arrive":
        require(order.arrival is None and order.status == "pending", "重复或已结束委托的到达记录")
        order.arrival = event["time"]
    elif kind == "update":
        _update(order, event)
    elif kind in ("cancel", "reject", "fill"):
        require(order.status == "pending", "已结束的委托不可再成交或撤余")
        if kind == "fill":
            _fill(ledger, order, event)
        else:
            if kind == "cancel":
                require(Decimal(event["quantity"]) == order.remaining, "撤余数量不符")
            order.terminal = event


def _quote(ledger: Ledger, event: dict, key: str) -> None:
    require(
        key in ledger.signals and key not in ledger.quotes and 0 < Decimal(event["bid"]) < Decimal(event["ask"]),
        "报价或信号不符",
    )
    ledger.quotes.add(key)


def _decision(ledger: Ledger, event: dict, key: str) -> None:
    kind = event["kind"]
    if kind == "signal":
        require(
            key == f"{ledger.path['instrument']}:{event['direction']}:{event['time']}" and key not in ledger.signals,
            "信号标识无效或重复",
        )
        ledger.signals[key] = event
    elif kind == "quote":
        _quote(ledger, event, key)
    elif kind == "skip":
        require(key in ledger.signals and key not in ledger.skipped and event["reason"], "缺少跳过原因或对应信号")
        ledger.skipped[key] = event
    else:
        require(
            key in ledger.quotes
            and key not in ledger.plans
            and Decimal(event["budget"]) == Decimal(ledger.path["budget"]),
            "入场预算或计划不符",
        )
        ledger.plans[key] = event


def _apply(ledger: Ledger, event: dict) -> None:
    kind = event["kind"]
    if kind == "fill":
        trade = event["trade_id"]
        prior = ledger.trades.setdefault(trade, event)
        if prior is not event:
            require(dict(prior, sequence=event["sequence"]) == event, "重复成交内容冲突")
            return
    key = event.get("signal_id", "")
    if key:
        ledger.by_signal[key].append(event)
    if kind in ("signal", "quote", "skip", "plan"):
        _decision(ledger, event, key)
    elif kind == "submit":
        _submit(ledger, event)
    elif "order_id" in FIELDS[kind]:
        _order(ledger, event)


def _complete(ledger: Ledger) -> None:
    for key in ledger.signals:
        entries = ledger.entries[key]
        require(entries or key in ledger.skipped, "信号缺少提交或跳过决定")
        require(bool(entries) == (key in ledger.plans), "入场计划与提交记录不符")
        if entries:
            plan = ledger.plans[key]
            require(
                key not in ledger.skipped and len(entries) == plan["tiers"] <= (3 if ledger.path["arm"] == "A" else 1),
                "入场档数不符",
            )
            used = sum(Decimal(o.submission["price"]) * Decimal(o.submission["quantity"]) for o in entries)
            require(
                Decimal(plan["budget"]) - used == Decimal(plan["unused"]) >= 0,
                "入场预算对账不平",
            )


def _settle(ledger: Ledger, event: dict, row: dict) -> None:
    require(
        event["time"] == row["time"]
        and row["time"] % SETTLEMENT_MS == 0
        and Decimal(event["mark"]) == Decimal(row["mark"]),
        "资金费结算时点或标记价不符",
    )
    amount = (-ledger.position * Decimal(event["mark"]) * Decimal(event["rate"])).quantize(
        Decimal("1e-8"), rounding=ROUND_HALF_EVEN
    )
    require(
        Decimal(event["amount"]) == amount and Decimal(event["position"]) == ledger.position, "资金费或结算仓位不符"
    )
    ledger.funding += amount


def _minute(ledger: Ledger, row: dict, events: list[dict]) -> None:
    # At a shared timestamp settlement precedes any fills, including a final exit.
    ts = row["time"]
    pending = ts % SETTLEMENT_MS == 0
    for event in events:
        if event["kind"] == "funding":
            require(pending and ledger.position, "重复或空仓资金费结算")
            _settle(ledger, event, row)
            pending = False
        else:
            if event["kind"] == "fill" and event["time"] == ts and pending:
                require(not ledger.position, "成交前缺少资金费结算")
                pending = False
            _apply(ledger, event)
    if pending:
        require(not ledger.position, "持仓缺少资金费结算")


def _audit(path: dict) -> Ledger:
    _header(path)
    ledger = Ledger(path)
    events = iter(path["events"])
    event = next(events, None)
    seq = 0
    previous = path["start"] + 1
    capital = Decimal(path["capital"])
    for i, row in enumerate(path["minutes"], 1):
        ts = path["start"] + i * MINUTE_MS
        require(row.keys() == MINUTE and row["time"] == ts and _decimal(row["mark"]) > 0, "分钟字段缺失、乱序或未脱敏")
        batch = []
        while event is not None and event["time"] <= ts:
            seq += 1
            _fields(event, seq, previous, path["end"])
            previous = event["time"]
            batch.append(event)
            event = next(events, None)
        _minute(ledger, row, batch)
        require(_decimal(row["position"]) == ledger.position, "分钟持仓不符")
        floating = _money(ledger.position * (Decimal(row["mark"]) - ledger.average))
        require(_decimal(row["floating"]) == floating, "标记估值与浮盈不符")
        diff = _decimal(row["wealth"]) - (capital + ledger.gross + floating - ledger.fees + ledger.funding)
        require(not diff, f"分钟 {ts} 财富对账差额 {number(diff)}")
    require(seq == len(path["events"]), "事件超出开发区间")
    _complete(ledger)
    _closing(ledger, row)
    return ledger


def _closing(ledger: Ledger, row: dict) -> None:
    end = ledger.path["closing"]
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
        f"期末财富对账差额 {number(diff or _decimal(end['difference']))}",
    )


def inspect(path: dict) -> Ledger:
    """Validate path schema, event consistency and exact wealth changes."""
    try:
        with localcontext() as ctx:
            ctx.prec = 96
            return _audit(path)
    except (KeyError, TypeError, AttributeError, DecimalException) as exc:
        raise ValueError("缺少必要事件、账本或身份字段") from exc
