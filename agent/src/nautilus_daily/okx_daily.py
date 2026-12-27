"""Capture hourly BBO and complete closed UTC days on the Nautilus producer host."""

import argparse
import sys
from datetime import UTC, date, datetime
from pathlib import Path

from . import exporter, okx, upstream
from .contract import DAY, identifier, parse_record, read_binding, require, start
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


def _prepare(state: Path, day: date, first: date) -> None:
    path = state / "market" / f"{day}.json"
    if path.exists():
        return
    data = okx.snapshot(day, first)
    begin = int(start(day).timestamp()) * 1000
    quotes = {}
    for hour in range(begin + okx.HOUR, begin + okx.DAY + 1, okx.HOUR):
        book = state / "quotes" / f"{hour}.json"
        if book.exists():
            quotes[str(hour)] = parse_record(book.read_bytes())["quote"]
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
