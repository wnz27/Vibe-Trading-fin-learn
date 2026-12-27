"""Run only in the separate Nautilus v2 checkout. No account or live execution client."""

import gzip
import hashlib
import os
import sys
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from examples.backtest.perp_tranche.__main__ import version
from examples.backtest.perp_tranche.archive import digest, save
from examples.backtest.perp_tranche.audit import persist
from examples.backtest.perp_tranche.catalog import PERIODS, candle, native_bar
from examples.backtest.perp_tranche.execution import Short
from examples.backtest.perp_tranche.market import DAY, HOUR, MINUTE, MS, Candle, aggregate
from examples.backtest.perp_tranche.replay import Tape, replay
from examples.backtest.perp_tranche.risk import LEVERAGE, MAINTENANCE, MAKER, Rules
from examples.backtest.perp_tranche.signals import Settings
from nautilus_trader.model import CryptoPerpetual, FundingRateUpdate, MarkPriceUpdate

from src.evidence import catalog, daily, v2_catalog

from . import okx
from .contract import DAY as ONE_DAY
from .contract import Record, parse_record, require, start
from .okx_daily import _source


def _plan(instrument: Record) -> Record:
    return dict(symbol=instrument["base"] + instrument["quote"], capital=50000, path="okx-default")


def path_id(instrument: Record) -> str:
    return "{symbol}-{capital}-{path}".format(**_plan(instrument))


def validated(proof: Path) -> Record:
    raw = proof.read_bytes()
    record = parse_record(raw)
    current = version()
    require(record["status"] == "passed" and record["cases"], "缺少通过的上游校验")
    require(all(case["passed"] is True for case in record["cases"]), "上游场景失败")
    require(all(record[k] == current[k] for k in ("engine", "sources", "lock")), "上游版本已变化")
    return dict(current, validation=hashlib.sha256(raw).hexdigest())


def _candle(row: list) -> Candle:
    return Candle(row[0] * MS, *map(Decimal, row[1:]))


def _hour_groups(hours: list[Candle], size: int):
    for i in range(0, len(hours), size):
        group = hours[i : i + size]
        yield Candle(
            group[-1].ts,
            group[0].open,
            max(b.high for b in group),
            min(b.low for b in group),
            group[-1].close,
            sum((b.volume for b in group), Decimal(0)),
        )


def _append_aux(tape: Tape, data: Record) -> None:
    item = tape.item
    rates = data["funding"]
    if tape.rates:
        require(tape.rates[-1].rate == Decimal(rates[0][1]), "跨日资金费率不一致")
        rates = rates[1:]
    assert tape.raw_funding_ms is not None
    for stamp, rate in rates:
        ts = stamp * MS
        tape.rates.append(FundingRateUpdate(item.id, Decimal(rate), ts, ts, interval=480))
        tape.raw_funding_ms[ts] = stamp
    for hour, (stamp, *quote) in data["quotes"].items():
        tape.quotes[int(hour) * MS] = (stamp * MS, *quote)


def _load(run: Path, directory: Path, first: date, day: date, instrument: Record) -> tuple[Tape, Record, Record]:
    days, inputs = [], {}
    for offset in range((day - first).days + 1):
        key = str(first + offset * ONE_DAY)
        raw = (directory / f"{key}.json").read_bytes()
        data = parse_record(raw)
        require(data["day"] == key and okx.definition(data["instrument"]) == instrument, "行情日期或标的不匹配")
        inputs[key] = hashlib.sha256(raw).hexdigest()
        days.append(data)

    streams, checksums = {}, {}
    for purpose, series, rows in daily.market_streams(days):
        path = run / purpose
        path.mkdir()
        metadata = catalog.publish(path, instrument, series, rows, native=v2_catalog.run)
        require(not metadata["gaps"], "回放输入有缺口")
        checksums[purpose] = metadata["checksum"]
        native, streams[purpose] = v2_catalog.load(path, instrument, series)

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
    tape = Tape(item, rules, {p: [] for p in PERIODS}, [], [], {}, {})
    tape.bars[MINUTE] = streams["trade"]
    hours = list(aggregate(map(candle, tape.bars[MINUTE]), HOUR))
    tape.bars[HOUR] = streams["warmup"] + [native_bar(item, bar, HOUR) for bar in hours]
    all_hours = list(map(candle, tape.bars[HOUR]))
    for period in (4 * HOUR, DAY):
        tape.bars[period] = [native_bar(item, bar, period) for bar in _hour_groups(all_hours, period // HOUR)]
    tape.marks = [MarkPriceUpdate(item.id, b.close, b.ts_init, b.ts_init) for b in streams["mark"]]
    for data in days:
        _append_aux(tape, data)
    return tape, inputs, checksums


def _record_replay(tape: Tape, settings: Settings, capital: Decimal, warmup: int, end: int):
    # v2 only permits its original Short strategy for formal replay. Observe the
    # subscribed callback in this one-run subprocess without replacing its logic.
    original = Short.on_bar
    received = []

    def on_bar(strategy, bar):
        original(strategy, bar)
        if strategy.frames[bar.bar_type] == MINUTE:
            received.append(v2_catalog.values(bar))

    Short.on_bar = on_bar
    try:
        result = replay(tape, settings, capital, warmup, end + DAY, until=end)
    finally:
        Short.on_bar = original
    require(received == [v2_catalog.values(bar) for bar in tape.bars[MINUTE]], "引擎接收行情不一致")
    return result, received


def assumptions(first: date, instrument: Record) -> Record:
    return dict(
        venue=instrument["symbol"],
        instrument=instrument,
        maker=str(MAKER),
        first=str(first),
        feed=digest(Path(okx.__file__)),
        producer=digest(Path(__file__)),
        catalog_sources={module.__name__: digest(Path(module.__file__)) for module in (catalog, v2_catalog, daily)},
    )


def check_history(previous: Path, first: date, inputs: Record, instrument: Record = okx.DEFAULT) -> None:
    frozen = parse_record((previous / "freeze.json").read_bytes())
    require(frozen["assumptions"] == assumptions(first, instrument), "日更假设变化，请另建序列")
    require(frozen["inputs"] == inputs, "历史行情已变化")


def _prefix(previous: Path, current: Path, path: str) -> None:
    for name, opener in [("events.jsonl", open), ("wealth.csv.gz", gzip.open)]:
        with opener(previous / path / name, "rb") as old, opener(current / path / name, "rb") as new:
            require(all(line == new.readline() for line in old), "历史事件或财富已变化")


def produce(state: Path, proof: Path, first: date, day: date, previous: Path | None) -> None:
    run = state / "runs" / f"run-{uuid4().hex}"
    run.mkdir(parents=True)
    print(run, flush=True)
    warmup = int(start(first).timestamp()) * 10**9
    end = int(start(day + ONE_DAY).timestamp()) * 10**9
    meta = dict(validated(proof), start=warmup - 90 * DAY, warmup=warmup, end=end, split=warmup + 245 * DAY)
    instrument = _source(state).get("instrument", okx.DEFAULT)
    plan = _plan(instrument)
    path = path_id(instrument)
    tape, inputs, checksums = _load(run, state / "market", first, day, instrument)
    if previous:
        check_history(previous, first, {k: v for k, v in inputs.items() if k != str(day)}, instrument)
    settings = Settings()
    freeze = run / "freeze.json"
    save(
        freeze,
        dict(
            meta,
            inputs=inputs,
            assumptions=assumptions(first, instrument),
            symbols={plan["symbol"]: dict(rules=asdict(tape.rules))},
            catalog=checksums,
            plans=[dict(plan, settings=asdict(settings))],
        ),
    )
    capital = Decimal(plan["capital"])
    # The last observed hour is not a forced exit. Keep its decision for the next day.
    result, received = _record_replay(tape, settings, capital, warmup, end)
    folder = run / path
    persist(folder, result, capital, warmup, end)
    save(folder / "received.json", {"bars": received})
    if previous:
        _prefix(previous, run, path)
    artifacts = {f"{path}/{p.name}": digest(p) for p in folder.iterdir()}
    (run / "report.html").write_text(
        f"<!doctype html><meta charset=utf-8><title>{day} UTC</title><h1>{path} · OKX simulation</h1>"
        f"<p>{first} through {day} UTC · {len(result.points)} minutes · "
        f"closing wealth {result.points[-1][-1]} USDT · difference 0 USDT</p>"
    )
    require(validated(proof)["validation"] == meta["validation"], "校验记录已变化")
    save(
        run / "run.json",
        dict(
            meta,
            run_id=run.name,
            freeze=digest(freeze),
            diagnostic=False,
            status="passed",
            paths=[dict(plan, id=path)],
            artifacts=artifacts,
        ),
    )


if __name__ == "__main__":
    _, state, proof, first, previous = sys.argv
    produce(
        Path(state),
        Path(proof),
        date.fromisoformat(first),
        date.fromisoformat(os.environ["NAUTILUS_RESEARCH_DATE"]),
        Path(previous) if previous else None,
    )
