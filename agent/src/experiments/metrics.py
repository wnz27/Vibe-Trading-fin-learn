"""P3 entry comparisons. Only matched signals can support the hypothesis."""

from decimal import Decimal, localcontext
from itertools import zip_longest

from src.nautilus_daily.contract import number, require

from .verification import Ledger, Order, inspect


def _ratio(numerator: Decimal | int, denominator: Decimal | int, factor: int = 1) -> str | None:
    if not denominator:
        return None
    return number(Decimal(numerator) * factor / denominator)


def _orders(orders: list[Order]) -> dict:
    fills = [f for o in orders for f in o.fills]
    amount = sum((Decimal(f["quantity"]) * Decimal(f["price"]) for f in fills), Decimal(0))

    quantity = sum((Decimal(f["quantity"]) for f in fills), Decimal(0))
    planned = quantity + sum(o.remaining for o in orders)
    maker = sum((Decimal(f["fee"]) for f in fills if f["role"] == "maker"), Decimal(0))
    taker = sum((Decimal(f["fee"]) for f in fills if f["role"] == "taker"), Decimal(0))
    filled = sum(bool(o.fills) for o in orders)
    canceled = [o for o in orders if o.status == "cancel"]
    pending = [o for o in orders if o.status == "pending"]
    return dict(
        submitted=len(orders),
        rejected=sum(o.status == "reject" for o in orders),
        canceled=len(canceled),
        canceled_quantity=number(sum((o.remaining for o in canceled), Decimal(0))),
        pending=len(pending),
        pending_quantity=number(sum((o.remaining for o in pending), Decimal(0))),
        full=sum(o.status == "full" for o in orders),
        partial=sum(bool(o.fills) and bool(o.remaining) for o in orders),
        unfilled=len(orders) - filled,
        unfilled_quantity=number(planned - quantity),
        filled_orders=filled,
        fill_rate=_ratio(filled, len(orders), 100),
        planned=number(planned),
        quantity=number(quantity),
        completion=_ratio(quantity, planned, 100),
        fills=len(fills),
        notional=number(amount),
        vwap=_ratio(amount, quantity),
        maker=number(maker),
        taker=number(taker),
        fees=number(maker + taker),
        fee_per_10000=_ratio(maker + taker, amount, 10000),
    )


def _summary(ledger: Ledger, included: list[str] | None) -> dict:
    entries = [o for key in (ledger.signals if included is None else included) for o in ledger.entries[key]]
    row = _orders(entries)
    unused = rounding = Decimal(0)
    for order in entries:
        item = order.submission
        price = Decimal(item["price"])
        allocation = Decimal(ledger.path["budget"]) / len(ledger.entries[item["signal_id"]])
        unused += allocation - price * Decimal(item["quantity"])
        rounding += allocation / price - Decimal(item["quantity"])
    row.update(unused_budget=number(unused), rounding_quantity=number(rounding))
    if ledger.path["arm"] == "A":
        for i in (1, 2, 3):
            tier = _orders([o for o in entries if o.submission["tier"] == i])
            row.update({f"tier{i}_{k}": v for k, v in tier.items()})
    if included is None:
        row.update({f"exit_{k}": v for k, v in _orders(ledger.exits).items()})
        closing = ledger.path["closing"]
        row.update(
            candidates=len(ledger.signals),
            skipped=len(ledger.skipped),
            downgraded=sum(ledger.path["arm"] == "A" and len(orders) in (1, 2) for orders in ledger.entries.values()),
            opening=ledger.path["capital"],
            closing=closing["wealth"],
            gross=closing["gross"],
            floating=closing["floating"],
            funding=number(ledger.funding),
            wealth_delta=number(Decimal(closing["wealth"]) - Decimal(ledger.path["capital"])),
            difference=closing["difference"],
        )
    return row


def _table(a: Ledger, b: Ledger, included: list[str] | None = None) -> dict:
    left, right = _summary(a, included), _summary(b, included)
    delta: dict = {}
    for key, value in left.items():
        other = right.get(key)
        if value is None or other is None:
            delta[key] = None
        elif isinstance(value, int):
            delta[key] = value - other
        else:
            delta[key] = number(Decimal(value) - Decimal(other))
    return dict(A=left, B=right, delta=delta)


def _verdict(a: dict, b: dict) -> tuple[str, list[str]]:
    reasons = []
    if Decimal(a["quantity"]) * Decimal(b["planned"]) < Decimal(b["quantity"]) * Decimal(a["planned"]):
        reasons.append("A 的目标数量完成率低于 B")
    priced = Decimal(a["notional"]) and Decimal(b["notional"])
    if priced and Decimal(a["fees"]) * Decimal(b["notional"]) >= Decimal(b["fees"]) * Decimal(a["notional"]):
        reasons.append("A 的每万元入场手续费未低于 B")
    if reasons:
        return "本批样本不支持", reasons
    if not priced:
        return "证据不足", ["无配对样本" if not Decimal(a["planned"]) else "缺少入场成交金额"]
    return "本批配对样本支持", []


def _first(a: list[dict], b: list[dict]) -> dict:
    for x, y in zip_longest(a, b):
        if x and y and dict(x, sequence=y["sequence"]) == y:
            continue
        arm, event = ("A", x) if not y or x and x["time"] <= y["time"] else ("B", y)
        return dict(first_time=event["time"], first_sequence=event["sequence"], first_arm=arm)
    return {}


def _order_anomalies(order: Order, passive: bool):
    if passive:
        for fill in order.fills:
            if fill["role"] == "taker":
                yield fill, "挂单意外吃单"
    if order.terminal and (order.status == "reject" or order.fills):
        yield order.terminal, "拒单" if order.status == "reject" else "部分成交后撤余"


def _anomalies(a: Ledger, b: Ledger) -> list[dict]:
    rows = []
    for key in a.signals:
        first = _first(a.by_signal[key], b.by_signal[key])

        def add(event: dict, reason: str) -> None:
            rows.append(
                dict(
                    signal_id=key,
                    arm=side.path["arm"],
                    reason=reason,
                    time=event["time"],
                    sequence=event["sequence"],
                    **first,
                )
            )

        for side, other in ((a, b), (b, a)):
            if key in side.skipped and key not in other.skipped:
                add(side.skipped[key], "同信号单侧跳过")
            for order in side.entries[key]:
                for event, reason in _order_anomalies(order, side is a):
                    add(event, reason)
    return sorted(rows, key=lambda row: (row["time"], row["sequence"]))


def _samples(a: Ledger, b: Ledger) -> tuple[list[str], list[dict]]:
    included, excluded = [], []
    for key in a.signals:
        reasons = []
        for arm, ledger, expected in (("A", a, 3), ("B", b, 1)):
            orders = ledger.entries[key]
            if not orders:
                reasons.append(
                    f"{arm} 跳过 {ledger.skipped[key]['reason']}" if key in ledger.skipped else f"{arm} 未提交"
                )
            elif len(orders) != expected:
                reasons.append(f"{arm} 降为 {len(orders)} 档")
            if any(order.status == "pending" for order in orders):
                reasons.append(f"{arm} 期末未决")
        if reasons:
            excluded.append(dict(signal_id=key, reasons=reasons))
        else:
            included.append(key)
    return included, excluded


def verify(path: dict) -> None:
    """Reject invalid or private ledger fields before publishing a path."""
    inspect(path)


def compare(a: dict, b: dict) -> dict:
    """Compare paired entries, keeping wealth and funding on the full path."""
    with localcontext() as ctx:
        ctx.prec = 96
        left, right = inspect(a), inspect(b)
        require(
            a["arm"] == "A"
            and b["arm"] == "B"
            and all(a[k] == b[k] for k in ("instrument", "start", "end", "capital", "budget", "received")),
            "两组输入或预算不同",
        )
        candidates = {"pulse", "signal", "filter"}
        require(
            not _first(
                [e for e in a["events"] if e["kind"] in candidates],
                [e for e in b["events"] if e["kind"] in candidates],
            ),
            "两组候选信号不同",
        )
        included, excluded = _samples(left, right)
        paired = _table(left, right, included)
        verdict, reasons = _verdict(paired["A"], paired["B"])
        return dict(
            instrument=a["instrument"],
            whole=_table(left, right),
            paired=paired,
            included=included,
            excluded=excluded,
            anomalies=_anomalies(left, right),
            verdict=verdict,
            reasons=reasons,
        )


def _business(events: list[dict]):
    identifiers: dict[tuple[str, str], int] = {}
    for event in events:
        row = event.copy()
        for key in ("order_id", "trade_id"):
            if key in row:
                row[key] = identifiers.setdefault((key, row[key]), len(identifiers) + 1)
        yield row


_MISSING = object()


def _change(left, right, field="") -> dict:
    """Locate a differing leaf without returning an entire ledger."""
    if isinstance(left, dict) and isinstance(right, dict):
        for key in sorted(left.keys() | right.keys()):
            if left.get(key, _MISSING) != right.get(key, _MISSING):
                return _change(left.get(key, _MISSING), right.get(key, _MISSING), f"{field}.{key}" if field else key)
    return _sequence_or_leaf(left, right, field)


def _sequence_or_leaf(left, right, field: str) -> dict:
    if isinstance(left, list) and isinstance(right, list):
        for index, (x, y) in enumerate(zip_longest(left, right, fillvalue=_MISSING)):
            if x != y:
                return _change(x, y, f"{field}[{index}]")
    return _leaf(left, right, field)


def _leaf(left, right, field: str) -> dict:
    if left is _MISSING or right is _MISSING:
        if left is None or right is None:
            return dict(field=field, original=left is not _MISSING, replay=right is not _MISSING)
        left = None if left is _MISSING else left
        right = None if right is _MISSING else right
    if isinstance(left, (dict, list)) or isinstance(right, (dict, list)):
        left, right = left is not None, right is not None
    return dict(field=field, original=left, replay=right)


def _row_change(left, right) -> dict:
    if left is not None and right is not None:
        return _change(left, right)
    if "kind" in (left or right):
        return _leaf((left or {}).get("kind"), (right or {}).get("kind"), "row")
    return _leaf(left, right, "row")


def _path_changes(key: str, a: dict, b: dict):
    for name in ("instrument", "arm", "start", "end", "budget", "capital", "received", "freeze_id"):
        if a.get(name) != b.get(name):
            yield dict(path_id=key, time=a["start"], sequence=None, **_change(a.get(name), b.get(name), name))
            return
    for left, right in (
        (_business(a["events"]), _business(b["events"])),
        (a["minutes"], b["minutes"]),
        (a.get("lifecycle", ()), b.get("lifecycle", ())),
    ):
        for x, y in zip_longest(left, right):
            if x != y:
                first = x or y
                yield dict(path_id=key, time=first["time"], sequence=first.get("sequence"), **_row_change(x, y))
                break
    if a["closing"] != b["closing"]:
        yield dict(path_id=key, time=a["end"], sequence=None, **_change(a["closing"], b["closing"], "closing"))


def difference(original: dict, replay: dict) -> dict | None:
    """Compare every business event, minute, final state and matched sample."""
    changes = []
    for key in sorted(original["paths"].keys() | replay["paths"].keys()):
        a, b = original["paths"].get(key), replay["paths"].get(key)
        if not a or not b:
            return dict(path_id=key, time=None, sequence=None, field="path", original=bool(a), replay=bool(b))
        changes.extend(_path_changes(key, a, b))
    if changes:
        return min(changes, key=lambda d: (d["time"], d["sequence"] if d["sequence"] is not None else float("inf")))
    for base in sorted(original["comparisons"].keys() | replay["comparisons"].keys()):
        left, right = original["comparisons"].get(base), replay["comparisons"].get(base)
        if left != right:
            return dict(path_id=base, time=None, sequence=None, **_change(left, right))
    return None
