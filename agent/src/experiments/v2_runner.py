"""One isolated development path. The Vibe process must never import this file."""

import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Literal

if __name__ == "__main__":
    # -IB ignores the project environment. Only the operator's fixed v2 checkout
    # and the local, trusted adapter package are needed here.
    sys.path[:0] = [str(Path(__file__).resolve().parents[2]), sys.argv[1]]

from examples.backtest.perp_tranche.__main__ import version
from examples.backtest.perp_tranche.archive import digest as file_hash
from examples.backtest.perp_tranche.audit import persist, summary
from examples.backtest.perp_tranche.catalog import candle, native_bar
from examples.backtest.perp_tranche.market import DAY, HOUR, MINUTE, MS, aggregate
from examples.backtest.perp_tranche.replay import Costs, Tape
from examples.backtest.perp_tranche.risk import LEVERAGE, MAINTENANCE, Rules
from examples.backtest.perp_tranche.signals import Settings
from nautilus_trader import _libnautilus
from nautilus_trader.model import CryptoPerpetual, FundingRateUpdate, MarkPriceUpdate, Price, Quantity, QuoteTick

from src.evidence import catalog, v2_catalog
from src.experiments import v2_strategy, v2_template
from src.nautilus_daily import contract, okx_replay
from src.nautilus_daily.contract import Invalid, Record, digest, number, require


def installed_versions() -> dict[str, str]:
    """Bind the actually loaded native binary, checkout, locks and adapter code."""
    info = version()
    return dict(
        engine=info["engine"],
        git=info["git"],
        sources=digest(info["sources"]),
        lock=digest(info["lock"]),
        runtime=sys.version.split()[0],
        native=file_hash(Path(_libnautilus.__file__)),
        template=file_hash(Path(v2_template.__file__)),
        strategy=file_hash(Path(v2_strategy.__file__)),
        runner=file_hash(Path(__file__)),
        adapter=digest(
            {m.__name__: file_hash(Path(str(m.__file__))) for m in (catalog, v2_catalog, contract, okx_replay)}
        ),
    )


class FrozenTape(Tape):
    """Separate P2's first visible instant from the exchange settlement instant."""

    def rate_visibility(self, ts: int, settings: Settings) -> int:
        """Return the publication instant for a settlement, in UTC nanoseconds."""
        return self.raw_funding_ms[ts] * MS


def _open_stream(objects, data, purpose, instrument, start, end):
    identity, metadata = data["identity"], data["metadata"]
    require(
        digest(identity) == data["id"] and identity["instrument"] == instrument and identity["kind"] == data["kind"],
        f"{purpose} 输入身份不一致",
    )
    path = Path(objects) / data["id"]
    series = identity["series"]
    begin = start - 90 * DAY if purpose == "warmup" else start
    until = start if purpose == "warmup" else end
    aux = purpose in {"book", "funding"}
    require(
        series["source"] == "OKX" and series["start"] == begin // MS and series["end"] == until // MS + int(aux),
        f"{purpose} 覆盖区间不一致",
    )
    if aux:
        rows = json.loads((path / "records.json").read_bytes())
        check = digest({"rows": rows})
        require(
            data["kind"] == purpose and check == identity["checksum"] == metadata["records_checksum"],
            f"{purpose} 记录损坏",
        )
        return rows, check, None
    return _load_bars(path, data, purpose, begin, until)


def _availability(purpose, begin, until, period, bars, details):
    for ts, bar, detail in zip(range(begin, until, period), bars, details, strict=True):
        require(
            bar.ts_event == ts == detail["time"] * MS
            and bar.ts_init == ts + period == detail["close_time"] * MS
            and detail["available_at"] * MS == bar.ts_init,
            f"{purpose} 未及时可用 {ts // MS}",
        )


def _load_bars(path, data, purpose, begin, until):
    identity, metadata = data["identity"], data["metadata"]
    instrument, series = identity["instrument"], identity["series"]
    period = HOUR if purpose == "warmup" else MINUTE
    require(
        data["kind"] == "catalog"
        and not metadata["gaps"]
        and metadata["identity_checksum"] == catalog.checksum([instrument, series])
        and series["interval"] == ("1m" if period == MINUTE else "1h")
        and series["price_type"] == ("mark" if purpose == "mark" else "trade"),
        f"{purpose} 行情缺口",
    )
    details = json.loads(catalog.verify_files(path, metadata))
    native, bars = v2_catalog.load(path, instrument, series)
    _availability(purpose, begin, until, period, bars, details)
    check = catalog.checksum([v2_catalog.values(b, purpose == "mark") for b in bars])
    require(check == metadata["checksum"], f"{purpose} 回放读入校验失败")
    return bars, check, native


def _inputs(objects, inputs, parameters):
    instrument = inputs["trade"]["identity"]["instrument"]
    require(instrument["id"] in {"BTC-USDT-SWAP.OKX", "ETH-USDT-SWAP.OKX"}, "仅支持 OKX BTC 、ETH 永续")
    window = inputs["trade"]["identity"]["series"]
    start, end = window["start"] * MS, window["end"] * MS
    require(start % DAY == 0 and start < end <= start + 245 * DAY and end % MINUTE == 0, "开发区间无效")
    streams, received = {}, {}
    for purpose in ("trade", "warmup", "mark", "book", "funding"):
        streams[purpose], received[purpose], native = _open_stream(
            objects, inputs[purpose], purpose, instrument, start, end
        )
        if purpose == "trade":
            spec = native.to_dict()
    spec.update(margin_init=str(Decimal(1) / LEVERAGE), margin_maint=str(MAINTENANCE))
    item = CryptoPerpetual.from_dict(spec)
    rules = Rules(
        Decimal(instrument["price_step"]),
        Decimal(instrument["size_step"]),
        Decimal(instrument["min_size"]),
        Decimal(0),
        Decimal(instrument["max_size"]),
    )
    tape = FrozenTape(
        item,
        rules,
        {MINUTE: streams["trade"]},
        [],
        [],
        {},
        {},
        costs=Costs(participation=Decimal(parameters["participation"])),
    )
    # Ignore a truncated trailing hour for indicators, not for fills or wealth.
    complete = (end - start) // HOUR * 60
    hours = aggregate(map(candle, streams["trade"][:complete]), HOUR)
    tape.bars[HOUR] = streams["warmup"] + [native_bar(item, b, HOUR) for b in hours]
    all_hours = list(map(candle, tape.bars[HOUR]))
    for period in (DAY, 4 * HOUR):
        tape.bars[period] = [
            native_bar(item, b, period)
            for b in okx_replay._hour_groups(all_hours, period // HOUR)
            if b.ts % period == 0
        ]
    tape.marks = [MarkPriceUpdate(item.id, b.close, b.ts_init, b.ts_init) for b in streams["mark"]]
    for ts, row in zip(range(start, end + 1, 8 * HOUR), streams["funding"], strict=True):
        require(ts // MS == row["time"] <= row["available_at"] < (ts + HOUR) // MS, f"资金费不可用 {ts // MS}")
        tape.rates.append(FundingRateUpdate(item.id, Decimal(row["rate"]), ts, ts, interval=480))
        tape.raw_funding_ms[ts] = row["available_at"]
    _quotes(tape, item, rules, streams["book"])
    return tape, start, end, received


def _quotes(tape, item, rules, rows):
    tape.arrivals = {}
    for row in rows:
        observed, at = row["time"] * MS, row["available_at"] * MS
        ts = observed // HOUR * HOUR
        bid, ask = Decimal(row["bid"]), Decimal(row["ask"])
        require(
            observed <= at and 0 < bid < ask and not bid % rules.tick and not ask % rules.tick,
            f"盘口无效 {observed // MS}",
        )
        if at >= ts + HOUR or (ts in tape.quotes and at >= tape.quotes[ts][0]):
            continue
        tape.quotes[ts] = (at, row["bid"], row["ask"], "OKX")
        # Native BBO refresh only sets the post-only crossing check before arrival.
        # Its mandatory one-step sizes are never used by the entry fill model.
        step = Quantity.from_decimal_dp(rules.step, item.size_precision)
        tape.arrivals[ts] = QuoteTick(
            item.id,
            Price.from_decimal_dp(bid, item.price_precision),
            Price.from_decimal_dp(ask, item.price_precision),
            step,
            step,
            at,
            at,
        )


STATUS = {
    "OrderAccepted": "accept",
    "OrderUpdated": "update",
    "OrderTriggered": "trigger",
    "OrderRejected": "reject",
    "OrderDenied": "reject",
    "OrderCanceled": "cancel",
}


class _OrderEvents:
    """Map native order transitions onto stable per-path identifiers and quantities."""

    def __init__(self):
        self.orders = {}
        self.trades = {}
        self.remaining = {}
        self.position = Decimal(0)
        self.expired = set()
        self.exiting = {}

    def _reason(self, e, kind, entry):
        if kind == "reject":
            return "post_only" if "POST_ONLY" in e["reason"].upper() else "venue_rejection"
        if entry:
            return "expired" if e["group"] in self.expired else "remainder"
        return "protection_canceled"

    def translate(self, e, kind):
        kind = STATUS.get(kind, kind)
        role, key = e["role"], e["order"]
        entry = role.startswith("entry")
        info = dict(
            order_id=self.orders.setdefault(key, f"o{len(self.orders) + 1}"),
            leg="entry" if entry else "exit",
            action=role,
            tier=int(role[-1]) if entry else 0,
        )
        if kind == "submit":
            self.remaining[key] = info["quantity"] = e["qty"]
            if role == "cleanup":
                info["reason"] = self.exiting[e["group"]]
            if e.get("price") is not None:
                info["price"] = e["price"]
        elif kind == "update":
            self.remaining[key] = e["leaves"]
            info.update(quantity=e["total"], price=e["level"])
        elif kind == "fill":
            self.remaining[key] -= e["qty"]
            info.update(
                quantity=e["qty"],
                price=e["price"],
                role=e["liquidity"].lower(),
                trade_id=self.trades.setdefault(e["trade"], f"t{len(self.trades) + 1}"),
                before=self.position,
                after=e["net"],
                gross=e["gross"],
                fee=e["fee"],
                average=e["average"],
            )
            self.position = e["net"]
        elif kind in ("reject", "cancel"):
            info.update(quantity=self.remaining[key], reason=self._reason(e, kind, entry))
        return kind, info


def _signal(e, instrument, groups):
    ts, kind = e["ts"], e["kind"]
    direction = "long" if e["side"] == 1 else "short"
    info = dict(direction=direction, price=e["price"], anchor=e["anchor"] // MS)
    if kind != "pulse":
        info.update(atr=e["atr"], filter_rate=e["filter_rate"], filter_visible_at=e["filter_visible_ns"] // MS)
        if kind == "signal":
            info["signal_id"] = f"{instrument}:{direction}:{ts // MS}"
            groups[ts] = dict(signal_id=info["signal_id"], direction=direction)
        else:
            info["reason"], kind = kind, "filter"
    return kind, info


def _other_event(e, kind):
    if kind == "rate":
        return kind, dict(rate=e["rate"], available_at=e["visible_ns"] // MS)
    if kind == "funding" and e["net"]:
        return kind, dict(position=e["net"], mark=e["mark"], rate=e["rate"], amount=e["amount"])
    if kind in ("topup", "withdraw"):
        return "transfer", dict(amount=e["amount"], reason=kind)
    if kind in ("plan", "quote", "skip", "protect"):
        info = {k: v for k, v in e.items() if k not in ("kind", "ts", "group")}
        if kind == "plan":
            info["tiers"] = info.pop("legs")
            info["unused"] = info.pop("loss")
        if kind == "protect":
            info["quantity"] = info.pop("qty")
        return kind, info
    return kind, None


def _translate(e, instrument, groups, orders):
    kind = e["kind"]
    if kind == "expire":
        orders.expired.add(e["group"])
    elif kind in {"timeout", "protection_failed", "remainder"}:
        orders.exiting[e["group"]] = kind
    elif "side" in e:
        return _signal(e, instrument, groups)
    elif kind in STATUS or kind in ("submit", "arrive", "fill"):
        return orders.translate(e, kind)
    else:
        return _other_event(e, kind)
    return kind, None


def _events(raw, instrument, start, end):
    """Publish stable business references instead of native order and trade IDs."""
    groups, orders = {}, _OrderEvents()
    for e in raw:
        ts = e["ts"]
        if not start < ts <= end:
            continue
        kind, info = _translate(e, instrument, groups, orders)
        if info is None:
            continue
        if kind != "rate":
            info.update(groups.get(e.get("group"), {}))
        yield dict(time=ts // MS, kind=kind, **info)


def execute(
    objects: str | Path,
    inputs: dict[str, Record],
    parameters: Record,
    arm: Literal["A", "B"],
    versions: dict[str, str],
    archive: str | Path | None = None,
    binding: dict[str, str] | None = None,
) -> Record:
    """Replay one arm and reconcile its ledger before publishing any events.

    Args:
        objects: Local P2 snapshot directory.
        inputs: Frozen manifests keyed by input purpose.
        parameters: Approved strategy settings.
        arm: Passive ladder (A) or market IOC (B).
        versions: Expected engine, dependency and source fingerprints.
        archive: New private directory for native ledger files and the receipt.
        binding: Run, path and freeze identifiers for that receipt.

    Returns:
        Sanitized events, minute wealth, closing balances and input checksums.

    Raises:
        Invalid: A version, input, execution or reconciliation check fails.
    """
    require(versions == installed_versions(), "独立 v2 引擎或模板版本已变更")
    v2_template.validate(parameters)
    require(arm in ("A", "B"), "未知对照组")
    tape, start, end, received = _inputs(objects, inputs, parameters)
    result, observed, marks = v2_strategy.replay(tape, start, end, parameters, arm)
    require(catalog.checksum(observed) == received["trade"], "实际成交线与快照不一致")
    totals = summary(result.events, result.points, start, end, Decimal(parameters["capital"]), Decimal(0))
    require(not totals["difference"] and not totals["counts"]["transfer_failed"], f"对账差额 {totals['difference']}")
    instrument = str(tape.item.id)
    events = [dict(sequence=i, **e) for i, e in enumerate(_events(result.events, instrument, start, end), 1)]
    minutes = []
    for ts, point in zip(range(start + MINUTE, end + 1, MINUTE), result.points, strict=True):
        require(ts == point.ts, "缺少分钟财富")
        mark, position = marks[ts]
        minutes.append(dict(time=ts // MS, wealth=point.wealth, mark=mark, position=position, floating=point.floating))
    closing = dict(
        position=result.terminal["net"], **{k: totals[k] for k in ("gross", "floating", "wealth", "difference")}
    )
    path = dict(
        instrument=instrument,
        arm=arm,
        start=start // MS,
        end=end // MS,
        budget=parameters["budget"],
        capital=parameters["capital"],
        received=received,
        events=events,
        minutes=minutes,
        closing=closing,
    )
    public = json.loads(json.dumps(path, default=number))
    if archive:
        folder = Path(archive)
        persist(folder, result, Decimal(parameters["capital"]), start, end)
        proof = dict(
            binding=binding,
            versions=versions,
            parameters=parameters,
            received=received,
            result=digest(public),
            arm=arm,
            files={f.name: file_hash(f) for f in folder.iterdir()},
        )
        (folder / "receipt.json").write_text(json.dumps(proof))
    return public


if __name__ == "__main__":
    try:
        request = json.load(sys.stdin)
        payload = execute(**request) if request else installed_versions()
    except Invalid as exc:
        payload = {"error": str(exc)}
    except Exception:
        payload = {"error": "独立 v2 回放失败，请检查冻结输入与运行环境"}
    print(json.dumps(payload, separators=(",", ":")))
