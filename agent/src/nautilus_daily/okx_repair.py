"""Rebuild a corrected OKX chain privately and resume interrupted publication."""

import argparse
import shutil
import tempfile
from datetime import date
from pathlib import Path

from . import exporter, okx_daily
from .contract import DAY, OKX_REPAIR, Record, digest, parse_record, read_binding, read_day, require
from .dispatch import _save


def resume(root: Path, registry: Path, series: str) -> Path:
    """The pointer is also a durable publication cursor. Re-export is idempotent."""
    active = exporter.active_registry(root, registry, series)
    if active == registry:
        return active
    pointer = registry / series / "current.json"
    selected = parse_record(pointer.read_bytes())
    if "since" in selected:
        day = date.fromisoformat(selected["since"])
        while day <= date.fromisoformat(selected["through"]):
            result = exporter.publish(root, series, day, registry=active, reason=OKX_REPAIR)
            require(result, "更正摘要尚未就绪")
            day += DAY
        _save(pointer, {"chain": active.name})
    return active


def _changes(state: Path, existing: list[Path]) -> Record:
    changes = {}
    for path in existing:
        prior = parse_record(path.read_bytes())["quotes"]
        quotes = okx_daily._quotes(state, date.fromisoformat(path.stem), prior)
        if quotes != prior:
            changes[path.stem] = quotes
    return changes


def _stage(args: argparse.Namespace, registry: Path, state: Path, target: Path, changes: Record) -> None:
    """Copy sealed inputs byte-for-byte except for the new quotes. Never edit an old run."""
    if target.exists():
        return
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        stage = Path(temp)
        new = okx_daily._private_state(args.root, stage, args.series, args.validation)
        shutil.copytree(state / "market", new / "market")
        if (state / "instrument.json").exists():
            shutil.copyfile(state / "instrument.json", new / "instrument.json")
        for name in ("quotes", "confirmations"):
            if (state / name).exists():
                shutil.copytree(state / name, new / name)
        for key, quotes in changes.items():
            path = new / "market" / f"{key}.json"
            _save(path, dict(parse_record(path.read_bytes()), quotes=quotes))
        day = args.first
        while day < date.fromisoformat(min(changes)):
            src = exporter.receipt_dir(args.root, registry, args.series, day)
            shutil.copytree(src, stage / args.series / str(day))
            day += DAY
        stage.rename(target)


def refresh(args: argparse.Namespace, registry: Path, state: Path) -> Path:
    """Repair the registered prefix before a missing new quote can block today's close."""
    existing = list((state / "market").glob("*.json"))
    if not existing or max(existing).stem > str(args.through):
        return registry
    from .okx_replay import check_history, digest as file_digest

    last = date.fromisoformat(max(existing).stem)
    okx_daily.process(args.root, registry, args.series, args.validation, args.first, last)
    binding = read_binding(args.root, args.series)
    latest = exporter._registered(args.root, binding, last, registry, None)
    inputs = {p.stem: file_digest(p) for p in existing}
    check_history(latest, args.first, inputs, **okx_daily._source(state))
    changes = _changes(state, existing)
    if not changes:
        return registry
    target = args.registry / args.series / digest(dict(inputs=inputs, changes=changes))
    exporter.require_private_inputs(args.root, target)
    _stage(args, registry, state, target, changes)
    day = date.fromisoformat(min(changes))
    while day <= last:
        okx_daily.process(args.root, target, args.series, args.validation, args.first, day)
        day += DAY
    pointer = target.parent / "current.json"
    _save(pointer, dict(chain=target.name, since=min(changes), through=str(last)))
    return resume(args.root, args.registry, args.series)


def manual_close(args: argparse.Namespace, registry: Path, state: Path) -> None:
    registry = refresh(args, registry, state)
    day = args.first
    while day <= args.through:
        okx_daily.process(args.root, registry, args.series, args.validation, args.first, day)
        # A signal may have blocked the first publication until a later UTC day.
        if _unpublished(args.root, args.series, day):
            result = exporter.publish(args.root, args.series, day, registry=registry, reason=OKX_REPAIR)
            require(result, "尚未收到完整日结，请稍后再试")
        day += DAY


def _unpublished(root: Path, series: str, day: date) -> bool:
    try:
        return read_day(root, read_binding(root, series), day)["status"] == "gap"
    except FileNotFoundError:
        return True
