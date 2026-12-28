"""Isolated P4 executor. The P3 template and its archived source hashes stay unchanged."""

import json
import sys
from bisect import bisect_right
from dataclasses import replace
from decimal import Decimal
from operator import attrgetter
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path(__file__).resolve().parents[2]), sys.argv[1]]

from examples.backtest.perp_tranche.audit import persist
from examples.backtest.perp_tranche.catalog import USDT
from examples.backtest.perp_tranche.execution import Vault
from examples.backtest.perp_tranche.market import DAY, HOUR, MINUTE, MS
from examples.backtest.perp_tranche.replay import Trial, _Playback, result
from examples.backtest.perp_tranche.risk import LEVERAGE
from examples.backtest.perp_tranche.signals import Settings
from nautilus_trader.backtest import BacktestEngine, BacktestEngineConfig
from nautilus_trader.execution import MakerTakerFeeModel
from nautilus_trader.model import AccountType, Money, OmsType, StandardMarginModel

from src.evidence import catalog
from src.experiments import metrics, v2_runner, v2_template
from src.experiments.v2_strategy import Comparison, MinuteLatency, MinuteLiquidity
from src.nautilus_daily.contract import Invalid, digest, number, require
from src.validations import engine


class _Liquidity(MinuteLiquidity):
    """The venue exposes the last closed bar to the P3 fill model, never an open bar."""

    def __init__(self, strategy, bars):
        super().__init__(strategy)
        self.source = bars

    def _book(self, instrument, order, bid, ask):
        now = self.strategy.clock.timestamp_ns()
        stop = bisect_right(self.source, now, key=attrgetter("ts_init"))
        self.strategy.trial.tape.bars[MINUTE] = self.source[max(0, stop - 1) : stop]
        return super()._book(instrument, order, bid, ask)


class _Strategy(Comparison):
    """P3 schedules a quote timer at confirmation. Reveal prices when it fires."""

    def _decide(self, event):
        at = self.quote_due()
        if at is not None:
            self.trial.tape.quotes[event["ts"]] = (at, None, None, "OKX")
        super()._decide(event)

    def _enter(self, ts):
        self.quote = self.quote_at()
        super()._enter(ts)

    def on_funding_rate(self, funding_rate):
        self.trial.tape.raw_funding_ms[funding_rate.ts_init] = self.publication()
        super().on_funding_rate(funding_rate)


def _strategy(tape, start, end, parameters, arm, until):
    # The venue streams the immutable input. The strategy's copy has no candle,
    # price or rate history until the relevant exchange callback.
    view = replace(tape, bars={}, rates=[], marks=[], quotes={}, arrivals={}, raw_funding_ms={})
    settings = Settings(
        parts=parameters["parts"], **{k: Decimal(parameters[k]) for k in ("take", "impact", "volume", "body", "taker")}
    )
    vault = Vault(Decimal(parameters["capital"]), settings.parts)
    strategy = _Strategy(Trial(view, settings, vault, start, end, False))

    def quote_due():
        signal = strategy.clock.timestamp_ns()
        if signal in tape.quotes:
            return tape.quotes[signal][0]
        # A quote may still be pending in the unfinished hour at truncation.
        return until + 1 if until < end and signal + HOUR > until else None

    def quote_at():
        quote = tape.quotes[strategy.group]
        require(quote[0] == strategy.clock.timestamp_ns(), "盘口不可提前使用")
        return quote

    strategy.publication = lambda: tape.raw_funding_ms[strategy.clock.timestamp_ns()]
    strategy.quote_due = quote_due
    strategy.quote_at = quote_at
    strategy.arm = arm
    strategy.target = Decimal(parameters["budget"])
    strategy.delay = parameters["latency_ms"] * MS
    return strategy, settings, vault


def _play(tape, start, end, parameters, arm, until, checkpoint=None):
    strategy, settings, vault = _strategy(tape, start, end, parameters, arm, until)
    venue = BacktestEngine(BacktestEngineConfig(bypass_logging=True, run_analysis=False))
    try:
        liquidity = _Liquidity(strategy, tape.bars[MINUTE])
        liquidity.arrivals = None
        venue.add_venue(
            venue=tape.item.venue,
            oms_type=OmsType.NETTING,
            account_type=AccountType.MARGIN,
            starting_balances=[Money.from_decimal_exact(vault.unit, USDT)],
            base_currency=USDT,
            default_leverage=Decimal(LEVERAGE),
            margin_model=StandardMarginModel(),
            liquidation_enabled=True,
            latency_model=MinuteLatency(strategy),
            fee_model=MakerTakerFeeModel(Decimal(parameters["maker"]), settings.taker),
            fill_model=liquidity,
            modules=[vault],
            bar_adaptive_high_low_ordering=True,
            liquidity_consumption=True,
        )
        venue.add_instrument(tape.item)
        venue.add_strategy(strategy)
        playback = _Playback(venue, tape, strategy, liquidity, False)
        arrivals = {book.ts_init: (ts, book) for ts, book in tape.arrivals.items() if book.ts_init <= until}
        checkpoints = {until} if checkpoint is None else {checkpoint, until}
        before = None
        for ts in sorted(checkpoints | arrivals.keys()):
            playback._minutes(ts)
            if ts in arrivals:
                signal, book = arrivals[ts]
                if strategy.group == signal and strategy.active:
                    venue.add_data([book])
                    venue.run(streaming=True)
                    venue.clear_data()
            if checkpoint == ts:
                before = result(strategy)
        require(not strategy.gap, f"缺少信号盘口 {strategy.gap}")
        return result(strategy), strategy.marks, strategy.received, before
    finally:
        venue.dispose()


def _truncate(tape, cut):
    def closed(stream):
        return [item for item in stream if item.ts_init <= cut]

    return replace(
        tape,
        bars={k: closed(stream) for k, stream in tape.bars.items()},
        marks=closed(tape.marks),
        rates=closed(tape.rates),
        raw_funding_ms={ts: t for ts, t in tape.raw_funding_ms.items() if ts <= cut},
        quotes={ts: q for ts, q in tape.quotes.items() if q[0] <= cut},
        arrivals={ts: b for ts, b in tape.arrivals.items() if b.ts_init <= cut},
    )


def _business(run, marks, instrument, start, end):
    events = [dict(sequence=i, **e) for i, e in enumerate(v2_runner._events(run.events, instrument, start, end), 1)]
    minutes = []
    for ts, point in zip(range(start + MINUTE, end + 1, MINUTE), run.points, strict=True):
        require(ts == point.ts, "缺少分钟财富")
        mark, position = marks[ts]
        minutes.append(dict(time=ts // MS, wealth=point.wealth, mark=mark, position=position, floating=point.floating))
    return dict(events=events, minutes=minutes)


def _trace(path_id, instrument, start, cut, run, marks):
    row = _business(run, marks, instrument, start, cut)
    for minute, point in zip(row["minutes"], run.points, strict=True):
        minute.update(account=point.account, reserve=point.reserve, withdrawn=point.withdrawn)
    # Preserve native pending-order and group history with local aliases.
    identifiers = {"order": {}, "trade": {}}
    lifecycle = []
    for index, event in enumerate(run.events, 1):
        item = dict(event, time=event["ts"] // MS, sequence=index)
        for field, ids in identifiers.items():
            if field in item:
                item[field] = ids.setdefault(item[field], len(ids) + 1)
        if event["kind"].startswith("Order"):
            item.pop("reason", None)
        lifecycle.append(item)
    pending = {str(identifiers["order"][k]): v for k, v in run.terminal["pending"].items()}
    row.update(end=cut // MS, lifecycle=lifecycle, closing=dict(run.terminal, pending=pending))
    return dict(paths={path_id: row}, comparisons={})


def _compare(path_id, instrument, start, cut, original, replay):
    first = _trace(path_id, instrument, start, cut, *original)
    second = _trace(path_id, instrument, start, cut, *replay)
    change = metrics.difference(first, second)
    if change:
        change["event"] = "terminal" if change["field"].startswith("closing") else "minute"
        if change["sequence"] is not None:
            change["event"] = next(
                e["kind"]
                for record in (first, second)
                for section in ("events", "lifecycle")
                for e in record["paths"][path_id][section]
                if e["sequence"] == change["sequence"] and e["time"] == change["time"]
            )
    return change


def _authorize(folder: Path, inputs: dict, approval: dict) -> None:
    engine.check_claim(folder, ".permit", approval)
    arm, params = approval["arm"], approval["parameters"]
    binding, cutoff = approval["binding"], approval["cutoff"]
    require(
        all(binding.get(k) for k in ("run_id", "path_id", "freeze_id", "window", "scenario", "registration"))
        and (
            binding.get("stage") == "rolling"
            or binding.get("stage") == "final"
            and binding["scenario"] == "original"
            and cutoff is None
        ),
        "缺少登记或留出授权范围不符",
    )
    v2_template.validate(params)
    require(arm in ("A", "B") and set(inputs) == {"warmup", "book", "funding", "trade", "mark"}, "验证路径无效")
    require(
        not folder.exists()
        and approval == engine.proof(inputs, params, arm, v2_runner.installed_versions(), binding, cutoff),
        "独立 v2 或审批版本不符",
    )


def _period(inputs: dict, cutoff: int | None) -> tuple[int, int]:
    source = inputs["trade"]["identity"]
    rules = source["instrument"]
    begin, stop = (source["series"][k] for k in ("start", "end"))
    require(
        begin % (DAY // MS) == stop % (DAY // MS) == 0
        and rules["version"]
        and rules.get("valid_from", 0) <= begin < stop <= rules.get("valid_until", stop),
        "计分日或合约规则无效",
    )
    require(
        cutoff is None or type(cutoff) is int and begin < cutoff < stop and not cutoff % (MINUTE // MS),
        "预检时刻须为窗内完整分钟",
    )
    return begin, stop


def execute(objects: str, inputs: dict, archive: str, approval: dict) -> dict:
    """Validate every binding before opening the first protected Catalog object."""
    folder = Path(archive)
    _authorize(folder, inputs, approval)
    arm, params = approval["arm"], approval["parameters"]
    binding, cutoff = approval["binding"], approval["cutoff"]
    begin, stop = _period(inputs, cutoff)
    engine.claim(folder, ".started", approval)
    tape, start, end, received = v2_runner._inputs(objects, inputs, params)
    require(received == approval["received"], "实收与批准输入不符")
    observation = [number(b.close.as_decimal()) for b in tape.bars[DAY] if b.ts_init <= start]
    require(len(observation) == 90, "环境观察日缺失")
    cut = None if cutoff is None else cutoff * MS
    run, marks, observed, before = _play(tape, start, end, params, arm, end, cut)
    require(catalog.checksum(observed) == received["trade"], "实际成交线与快照不符")
    capital = Decimal(params["capital"])
    stats = persist(folder, run, capital, start, end)["development"]
    instrument = str(tape.item.id)
    path = dict(
        instrument=instrument,
        arm=arm,
        start=begin,
        end=stop,
        received=received,
        budget=params["budget"],
        capital=params["capital"],
        closing=dict(
            position=run.terminal["net"], **{k: stats[k] for k in ("wealth", "gross", "floating", "difference")}
        ),
        **_business(run, marks, instrument, start, end),
    )
    change = None
    if cut is not None:
        (folder / "checkpoint.json").write_text(json.dumps(before.terminal, default=number))
        prefix, earlier, partial, _ = _play(_truncate(tape, cut), start, end, params, arm, cut)
        require(partial == observed[: len(partial)] and len(partial) == (cut - start) // MINUTE, "预检读入不一致")
        persist(folder / "prefix", prefix, capital, start, cut)
        change = _compare(binding["path_id"], instrument, start, cut, (before, marks), (prefix, earlier))
    record = dict(path=path, observation=observation, prefix=change)
    (folder / "result.json").write_text(json.dumps(record, default=number))
    receipt = dict(approval, files=engine.files(folder, cutoff))
    (folder / "receipt.json").write_text(json.dumps(receipt))
    return {"seal": digest(receipt)}


if __name__ == "__main__":
    try:
        reply = execute(**json.load(sys.stdin))
    except Invalid as exc:
        reply = {"error": str(exc)}
    except Exception:
        reply = {"error": "独立 v2 验证中断，请核对冻结输入和原始账本"}
    print(json.dumps(reply))
