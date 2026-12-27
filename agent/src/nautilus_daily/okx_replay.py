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
from examples.backtest.perp_tranche.catalog import PERIODS, contract, native_bar
from examples.backtest.perp_tranche.market import DAY, HOUR, MINUTE, MS, Candle, aggregate
from examples.backtest.perp_tranche.replay import Tape, replay
from examples.backtest.perp_tranche.risk import MAKER, Rules
from examples.backtest.perp_tranche.signals import Settings
from nautilus_trader.model import CryptoPerpetual, FundingRateUpdate, MarkPriceUpdate, Price

from . import okx
from .contract import DAY as ONE_DAY
from .contract import Record, parse_record, require, start

PLAN = dict(symbol="BTCUSDT", capital=50000, path="okx-default")
PATH_ID = "{symbol}-{capital}-{path}".format(**PLAN)
RULES = Rules(
    okx.TICK,
    okx.STEP,
    Decimal(okx.FILTERS["minSz"]) * okx.CONTRACT,
    Decimal(0),
    Decimal(okx.FILTERS["maxMktSz"]) * okx.CONTRACT,
)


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
            sum(b.volume for b in group),
        )


def _append(tape: Tape, data: Record) -> None:
    item = tape.item
    minutes = list(map(_candle, data["trades"]))
    hours = list(map(_candle, data["warmup"])) + list(aggregate(minutes, HOUR))
    frames = {HOUR: hours, MINUTE: minutes, 4 * HOUR: _hour_groups(hours, 4), DAY: _hour_groups(hours, 24)}
    for period, candles in frames.items():
        tape.bars[period].extend(native_bar(item, bar, period) for bar in candles)
    for stamp, _, _, _, price, _ in data["marks"]:
        tape.marks.append(MarkPriceUpdate(item.id, Price.from_str(price), stamp * MS, stamp * MS))
    rates = data["funding"]
    if tape.rates:
        require(tape.rates[-1].rate == Decimal(rates[0][1]), "跨日资金费率不一致")
        rates = rates[1:]
    for stamp, rate in rates:
        ts = stamp * MS
        tape.rates.append(FundingRateUpdate(item.id, Decimal(rate), ts, ts, interval=480))
        tape.raw_funding_ms[ts] = stamp
    for hour, (stamp, *quote) in data["quotes"].items():
        tape.quotes[int(hour) * MS] = (stamp * MS, *quote)


def _load(directory: Path, first: date, day: date) -> tuple[Tape, Record]:
    # Reuse v2 linear margin and precision, with the venue and native symbol of this feed.
    spec = contract(PLAN["symbol"], RULES).to_dict()
    spec.update(id=f"{okx.INSTRUMENT}.OKX", raw_symbol=okx.INSTRUMENT)
    item = CryptoPerpetual.from_dict(spec)
    tape = Tape(item, RULES, {p: [] for p in PERIODS}, [], [], {}, {})
    inputs = {}
    for offset in range((day - first).days + 1):
        key = str(first + offset * ONE_DAY)
        raw = (directory / f"{key}.json").read_bytes()
        data = parse_record(raw)
        require(data["day"] == key, "行情日期不匹配")
        inputs[key] = hashlib.sha256(raw).hexdigest()
        _append(tape, data)
    return tape, inputs


def assumptions(first: date) -> Record:
    return dict(
        venue=okx.INSTRUMENT,
        maker=str(MAKER),
        first=str(first),
        feed=digest(Path(okx.__file__)),
        producer=digest(Path(__file__)),
    )


def check_history(previous: Path, first: date, inputs: Record) -> None:
    frozen = parse_record((previous / "freeze.json").read_bytes())
    require(frozen["assumptions"] == assumptions(first), "日更假设变化，请另建序列")
    require(frozen["inputs"] == inputs, "历史行情已变化")


def _prefix(previous: Path, current: Path) -> None:
    for name, opener in [("events.jsonl", open), ("wealth.csv.gz", gzip.open)]:
        with opener(previous / PATH_ID / name, "rb") as old, opener(current / PATH_ID / name, "rb") as new:
            require(all(line == new.readline() for line in old), "历史事件或财富已变化")


def produce(state: Path, proof: Path, first: date, day: date, previous: Path | None) -> None:
    run = state / "runs" / f"run-{uuid4().hex}"
    run.mkdir(parents=True)
    print(run, flush=True)
    warmup = int(start(first).timestamp()) * 10**9
    end = int(start(day + ONE_DAY).timestamp()) * 10**9
    meta = dict(validated(proof), start=warmup - 90 * DAY, warmup=warmup, end=end, split=warmup + 245 * DAY)
    tape, inputs = _load(state / "market", first, day)
    if previous:
        check_history(previous, first, {k: v for k, v in inputs.items() if k != str(day)})
    settings = Settings()
    freeze = run / "freeze.json"
    save(
        freeze,
        dict(
            meta,
            inputs=inputs,
            assumptions=assumptions(first),
            symbols={"BTCUSDT": dict(rules=asdict(RULES))},
            plans=[dict(PLAN, settings=asdict(settings))],
        ),
    )
    capital = Decimal(PLAN["capital"])
    # The last observed hour is not a forced exit. Keep its decision for the next day.
    result = replay(tape, settings, capital, warmup, end + DAY, until=end)
    folder = run / PATH_ID
    persist(folder, result, capital, warmup, end)
    if previous:
        _prefix(previous, run)
    artifacts = {f"{PATH_ID}/{p.name}": digest(p) for p in folder.iterdir()}
    (run / "report.html").write_text(
        f"<!doctype html><meta charset=utf-8><title>{day} UTC</title><h1>{PATH_ID} · OKX simulation</h1>"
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
            paths=[dict(PLAN, id=PATH_ID)],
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
