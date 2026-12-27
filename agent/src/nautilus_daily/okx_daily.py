"""Capture hourly BBO and complete closed UTC days on the Nautilus producer host."""

import argparse
import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from urllib.error import HTTPError

from . import exporter, okx, okx_books, upstream
from .contract import DAY, Record, identifier, parse_record, read_binding, require, start
from .exporter import _commit, _registered, attempt_path, receipt_dir, require_private_inputs


def _private_state(root: Path, registry: Path, series: str, proof: Path) -> Path:
    state = registry / f".{identifier(series)}-okx"
    require_private_inputs(root, registry, proof, state, state / "quotes", state / "market", state / "runs")
    return state


def capture(state: Path, now: datetime) -> None:
    """Keep the first eligible quote. Later wakeups cannot replace it."""
    hour = int(now.replace(minute=0, second=0, microsecond=0).timestamp()) * 1000
    path = state / "quotes" / f"{hour}.json"
    if now.minute == 0 and not path.exists():
        _commit(path, {"quote": okx.quote(hour)})


def _archive(state: Path, day: date, opening: bool) -> Record:
    path = state / "quotes" / f"{day}.json"
    if path.exists():
        return parse_record(path.read_bytes())
    try:
        quotes = okx_books.history(day, opening=opening)
    except HTTPError as exc:
        if exc.code != 404:
            raise
        return {}  # The exchange has not published this day yet. Never cache a miss.
    require(quotes, "历史盘口归档无有效快照")
    if not opening:
        _commit(path, quotes)
    return quotes


def _signals(signals, feed: Record) -> list[int]:
    from .okx_replay import HOUR, MS, _candle, _hour_groups, aggregate

    warmup = {bar.ts: bar for bar in map(_candle, feed["warmup"])}
    hours = [*warmup.values(), *aggregate(map(_candle, feed["trades"]), HOUR)]
    daily = {bar.ts: bar for bar in _hour_groups(hours, 24)}
    four = {bar.ts: bar for bar in _hour_groups(hours, 4)}
    rates = {stamp * MS: Decimal(rate) for stamp, rate in feed["funding"]}
    decisions = []
    for bar in hours:
        if bar.ts in rates:
            signals.observe_rate(rates[bar.ts], bar.ts + MS)
        if bar.ts in daily:
            signals.daily(daily[bar.ts])
        if bar.ts in four:
            signals.four_hour(four[bar.ts])
        events = signals.hour(bar, active=bar.ts not in warmup)
        if any(e["kind"] == "signal" for e in events):
            decisions.append(bar.ts // MS)
    return decisions


def _decisions(state: Path, first: date, day: date, data: Record) -> list[int]:
    """Use the pinned strategy to preflight missing BBOs before spending the engine attempt."""
    from examples.backtest.perp_tranche.signals import Settings, Signals

    signals = Signals(okx.TICK, Settings())
    current = first
    while current < day:
        feed = parse_record((state / "market" / f"{current}.json").read_bytes())
        _signals(signals, feed)
        current += DAY
    return _signals(signals, data)


def _quotes(state: Path, day: date) -> Record:
    begin = int(start(day).timestamp()) * 1000
    quotes = {}
    archives = {}
    for hour in range(begin + okx.HOUR, begin + okx.DAY + 1, okx.HOUR):
        book = state / "quotes" / f"{hour}.json"
        if book.exists():
            quotes[str(hour)] = parse_record(book.read_bytes())["quote"]
            continue
        source = day if hour < begin + okx.DAY else day + DAY
        if source not in archives:
            archives[source] = _archive(state, source, source != day)
        if str(hour) in archives[source]:
            quotes[str(hour)] = archives[source][str(hour)]
    return quotes


def _prepare(state: Path, day: date, first: date) -> None:
    path = state / "market" / f"{day}.json"
    if path.exists():
        return
    quotes = _quotes(state, day)
    data = okx.snapshot(day, first)
    if len(quotes) < 24:
        for decision in _decisions(state, first, day, data):
            require(str(decision) in quotes, f"入场盘口尚未发布 {decision}")
    _commit(path, dict(data, quotes=quotes))


def process(root: Path, registry: Path, series: str, proof: Path, first: date, day: date) -> None:
    """Retry public acquisition separately from the once-only engine attempt."""
    require(first <= day < datetime.now(UTC).date(), "研究日不在已结束区间")
    state = _private_state(root, registry, series, proof)
    if any(receipt_dir(root, registry, series, day).glob("*.json")):
        return
    require(not attempt_path(registry, series, day).exists(), "已有研究尝试，请核对退出记录")
    from .okx_replay import PATH_ID, check_history, digest, validated

    validated(proof)
    previous = None
    if day > first:
        previous = _registered(root, read_binding(root, series), day - DAY, registry, None)
        days = (first + i * DAY for i in range((day - first).days))
        check_history(previous, first, {str(d): digest(state / "market" / f"{d}.json") for d in days})
    _prepare(state, day, first)
    status = upstream.main(
        [
            "--root",
            str(root),
            "--registry",
            str(registry),
            "--runs",
            str(state / "runs"),
            "--series",
            series,
            "--source",
            "okx-perp-v2",
            "--validation",
            str(proof),
            "--planned",
            start(day + DAY).isoformat(),
            "--bind-path",
            PATH_ID,
            "--",
            sys.executable,
            "-m",
            "src.nautilus_daily.okx_replay",
            str(state.resolve()),
            str(proof),
            str(first),
            str(previous or ""),
        ]
    )
    require(status == 0, f"{day} UTC 模拟失败，请核对原始运行")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--series", required=True)
    parser.add_argument("--validation", type=Path, required=True)
    parser.add_argument("--first", type=date.fromisoformat, required=True)
    parser.add_argument("--through", type=date.fromisoformat, help="Run once through this UTC day and publish it")
    args = parser.parse_args()
    state = _private_state(args.root, args.registry, args.series, args.validation)
    now = datetime.now(UTC)
    if args.through:
        require(args.first <= args.through < now.date(), "研究日不在已结束区间")
    else:
        if now.minute == 0:
            capture(state, now)
        # Let the exchange finalize settlement and the final trade and mark candles.
        if now.hour == 0 and now.minute < 5:
            return
    day = args.first
    through = args.through or now.date() - DAY
    while day <= through:
        process(args.root, args.registry, args.series, args.validation, args.first, day)
        day += DAY
    if args.through:
        result = exporter.publish(args.root, args.series, through, registry=args.registry)
        require(result, "尚未收到完整日结，请稍后再试")


if __name__ == "__main__":
    main()
