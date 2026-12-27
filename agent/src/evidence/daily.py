"""Read-only evidence bridge from a verified, private P1 run to the project index."""

import hashlib
from collections.abc import Iterator
from datetime import date
from decimal import Decimal, localcontext
from pathlib import Path
from typing import TYPE_CHECKING

from .catalog import checksum as catalog_checksum

if TYPE_CHECKING:
    from .store import EvidenceStore

from src.nautilus_daily import exporter, okx
from src.nautilus_daily.contract import (
    DAY,
    Record,
    digest,
    number,
    parse_record,
    read_binding,
    read_day,
    require,
    start,
)


def _rows(day: Record, key: str, period: int) -> Iterator[Record]:
    bars = day[key]
    mark = key == "marks"
    raw = [None] * len(bars) if mark else day["contracts"][key]
    available = day.get("available_at", {}).get(key, [None] * len(bars))
    for (stamp, o, high, low, close, volume), qty, at in zip(bars, raw, available, strict=True):
        yield dict(
            time=stamp - period,
            open=o,
            high=high,
            low=low,
            close=close,
            raw_volume=qty,
            volume=None if mark else volume,
            confirmed=True,
            available_at=at,
        )


def market_streams(days: list[Record]) -> Iterator[tuple[str, Record, list[Record]]]:
    """Restore opening timestamps from the original P1 close-stamped observations."""
    first = date.fromisoformat(days[0]["day"])
    begin = int(start(first).timestamp()) * 1000
    end = begin + len(days) * okx.DAY
    for purpose, key, interval in (("trade", "trades", "1m"), ("mark", "marks", "1m"), ("warmup", "warmup", "1h")):
        mark = purpose == "mark"
        warmup = purpose == "warmup"
        period = okx.HOUR if warmup else 60000
        series: Record = dict(
            start=begin - 90 * okx.DAY if warmup else begin,
            end=begin if warmup else end,
            interval=interval,
            price_type="mark" if mark else "trade",
            adjustment="na",
            source="OKX",
        )
        rows = [row for day in days for row in _rows(day, key, period)]
        require(len(rows) == (series["end"] - series["start"]) // period, "缺少完整行情")
        yield purpose, series, rows


def _portfolio(folder: Path, begin: int, end: int) -> tuple[list, list]:
    fills = []
    net = "0"
    positions = [dict(time=begin, quantity=net)]
    boundary = begin + okx.DAY
    with (folder / "events.jsonl").open(encoding="utf-8") as events:
        for line in events:
            event = parse_record(line)
            if event["kind"] != "fill":
                continue
            stamp = event["ts"] // 1_000_000
            require(begin < stamp <= end, "模拟成交越界")
            while boundary < stamp:
                positions.append(dict(time=boundary, quantity=net))
                boundary += okx.DAY
            before, net = net, number(Decimal(event["net"]))
            fills.append(dict(sequence=event["sequence"], time=stamp, price=event["price"], before=before, after=net))
    while boundary <= end:
        positions.append(dict(time=boundary, quantity=net))
        boundary += okx.DAY
    require(Decimal(net) == Decimal(parse_record((folder / "terminal.json").read_bytes())["net"]), "持仓不一致")
    return fills, positions


def _verified_inputs(run: Path, frozen: Record, instrument: Record) -> list[Record]:
    """A summary may cover a prefix, but the input digests cover the entire replay."""
    first = date.fromisoformat(frozen["assumptions"]["first"])
    count = len(frozen["inputs"])
    begin = int(start(first).timestamp()) * 10**9
    require(
        count and frozen["warmup"] == begin and frozen["end"] == begin + count * okx.DAY * 1_000_000,
        "冻结区间不一致",
    )
    days = []
    for offset in range(count):
        key = str(first + offset * DAY)
        raw = (run.parent.parent / "market" / f"{key}.json").read_bytes()
        require(hashlib.sha256(raw).hexdigest() == frozen["inputs"].get(key), "历史行情已变化")
        data = parse_record(raw)
        require(data["day"] == key and okx.definition(data["instrument"]) == instrument, "标的或日期不符")
        days.append(data)
    return days


def publish_run(
    store: "EvidenceStore",
    project_id: str,
    root: Path,
    registry: Path,
    series: str,
    day: date,
    *,
    revision: int | None = None,
) -> str:
    """Publish only after private hashes, original summary and callback receipt all agree."""
    binding = read_binding(root, series)
    summary = read_day(root, binding, day, revision=revision)
    require(
        binding["source_task"] == "okx-perp-v2" and binding["mode"] == "simulation" and summary["status"] == "complete",
        "仅支持已核验的 OKX 模拟日账",
    )
    lookup = exporter._registered if revision is None else exporter.registered_revision
    run = lookup(root, binding, day, registry, summary["run_id"])
    with localcontext() as ctx:
        ctx.prec = 96
        expected = exporter._summary(binding, day, run, {"warnings": []})
    require(all(summary[k] == v for k, v in expected.items()), "原摘要与运行不一致")
    frozen = parse_record((run / "freeze.json").read_bytes())
    require(frozen.get("catalog") and frozen["assumptions"].get("instrument"), "未关联：没有冻结输入或引擎读入凭据")
    instrument = frozen["assumptions"]["instrument"]
    days = _verified_inputs(run, frozen, instrument)
    begin, end = frozen["warmup"] // 1_000_000, frozen["end"] // 1_000_000
    folder = run / binding["path_id"]
    raw = (folder / "received.json").read_bytes()
    info = parse_record((run / "run.json").read_bytes())
    artifact = info["artifacts"].get(f"{folder.name}/received.json")
    require(artifact == hashlib.sha256(raw).hexdigest(), "引擎读入凭据损坏")
    received = parse_record(raw)["bars"]
    require(catalog_checksum(received) == frozen["catalog"]["trade"], "冻结行情与引擎实际读入不一致")
    fills, positions = _portfolio(folder, begin, end)

    inputs = []
    for purpose, query, rows in market_streams(days):
        key = store.publish_market(project_id, instrument, query, rows)
        metadata = store.get(project_id, key)["metadata"]
        require(not metadata["gaps"] and metadata["checksum"] == frozen["catalog"][purpose], "发布行情与冻结行情不符")
        inputs.append(
            dict(
                snapshot_id=key, purpose=purpose, start=query["start"], end=query["end"], checksum=metadata["checksum"]
            )
        )

    # Funding includes the initial boundary. BBOs are keyed by the hourly decision,
    # and the observation itself is eligible only at its actual arrival time.
    rates = {t: rate for data in days for t, rate in data["funding"]}
    funding = [dict(time=t, rate=rate, available_at=t + 1) for t, rate in rates.items()]
    books = [
        dict(time=int(t), available_at=at, bid=format(Decimal(bid), "f"), ask=format(Decimal(ask), "f"))
        for data in days
        for t, (at, bid, ask, _) in data["quotes"].items()
    ]
    for kind, observations in (("funding", funding), ("book", sorted(books, key=lambda b: b["time"]))):
        query = dict(start=begin, end=end + 1, source="OKX")
        key = store.publish_aux(project_id, instrument, query, kind, observations)
        inputs.append(
            dict(snapshot_id=key, purpose=kind, start=begin, end=end + 1, checksum=digest({"rows": observations}))
        )
    (plan,) = frozen["plans"]
    receipt = dict(
        run_id=summary["run_id"],
        path_id=binding["path_id"],
        freeze_id=summary["freeze_id"],
        engine=summary["engine_version"],
        strategy_version=binding["strategy_version"],
        parameters=dict(plan["settings"], capital=plan["capital"]),
        inputs=inputs,
        engine_bars=received,
        fills=fills,
        positions=positions,
    )
    return store.register_run(project_id, summary, receipt)


def main() -> None:
    """Publish an operator-selected, already closed day in the Vibe interpreter."""
    import argparse

    from src.config.evidence import evidence_settings
    from src.evidence.store import EvidenceStore
    from src.projects.shared import get_store

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--registry", required=True, type=Path)
    parser.add_argument("--series", required=True)
    parser.add_argument("--date", required=True, type=date.fromisoformat)
    parser.add_argument("--revision", type=int, help="Exact P1 summary revision (defaults to latest)")
    args = parser.parse_args()
    project = get_store().get_project(args.project)
    require(project and project.status == "active", "项目失效或已归档")
    store = EvidenceStore(*evidence_settings())
    print(publish_run(store, args.project, args.root, args.registry, args.series, args.date, revision=args.revision))


if __name__ == "__main__":
    main()
