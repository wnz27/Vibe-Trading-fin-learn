"""Advance an enabled v2 export schedule using UTC, independent of launchd timing."""

import argparse
import fcntl
import json
import os
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .contract import (
    DAY,
    EXPORT_CUTOFF,
    RETRY_INTERVAL,
    Invalid,
    Record,
    identifier,
    read_binding,
    read_day,
    require,
    start,
)
from .exporter import publish, receipt_dir


OPEN = timedelta(minutes=10)
SCHEDULE_DIR = ".dispatch"


def _first(now: datetime) -> datetime:
    midnight = start(now.date())
    if now > midnight + EXPORT_CUTOFF:
        midnight += DAY
    return midnight + OPEN


def _save(path: Path, state: Record) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        try:
            output.write(json.dumps(state).encode())
            output.flush()
            os.fsync(output.fileno())
            os.replace(output.name, path)
        finally:
            Path(output.name).unlink(missing_ok=True)


def _settle(root: Path, binding: Record, registry: Path, planned: datetime, now: datetime) -> Path | None:
    day = planned.date() - DAY
    series = binding["series_id"]
    try:
        prior = read_day(root, binding, day)
    except FileNotFoundError:
        return publish(root, series, day, registry=registry, now=now)
    # Only explicit backfills may revise a day, including a published gap.
    return root / series / str(day) / f"{prior['revision']}.json"


def dispatch(
    root: Path,
    series: str,
    registry: Path,
    *,
    now: datetime | None = None,
    enable: bool = False,
) -> list[Path]:
    """Catch up every enabled UTC close.

    Args:
        root: Public summary directory.
        series: Operator-selected research series.
        registry: Private producer receipt directory.
        now: Timezone-aware clock for this invocation.
        enable: Initialize a new schedule if it does not exist.

    Returns:
        Paths of published or recovered daily summaries.
    """
    now = now or datetime.now(UTC)
    require(now.tzinfo is not None, "计划时刻须有时区")
    now = now.astimezone(UTC)
    directory = registry / SCHEDULE_DIR
    path = directory / f"{identifier(series)}.json"
    require(
        not directory.resolve().is_relative_to(root.resolve()) and not directory.is_symlink() and not path.is_symlink(),
        "调度状态须在发布区之外且不得链接",
    )
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path.with_suffix(".lock"), os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        return _advance(path, root, series, registry, now, enable)


def _advance(path: Path, root: Path, series: str, registry: Path, now: datetime, enable: bool) -> list[Path]:
    state: Record
    if path.exists():
        state = json.loads(path.read_bytes())
        require(state["root"] == str(root.resolve()), "发布位置已变更")
    else:
        require(enable, "请先启用导出计划")
        state = dict(root=str(root.resolve()), enabled_at=now.isoformat(), planned=_first(now).isoformat())
    planned = datetime.fromisoformat(state["planned"])
    try:
        binding = read_binding(root, series)
    except FileNotFoundError:
        require("binding" not in state, "已启用的序列绑定丢失")
        if not path.exists():
            _save(path, state)
        return []
    require(binding["mode"] == "simulation", "诊断只能手动演练")
    require(state.get("binding", binding) == binding, "已启用的序列绑定已变化")
    if "binding" not in state:
        # Skip dates before a source existed, but keep any receipts missed during sleep.
        while planned < _first(now):
            folder = receipt_dir(root, registry, series, planned.date() - DAY)
            if any(folder.glob("*.json")):
                break
            planned += DAY
        state.update(binding=binding, planned=planned.isoformat())
        _save(path, state)
    return _catch_up(path, root, registry, state, now)


def _catch_up(path: Path, root: Path, registry: Path, state: Record, now: datetime) -> list[Path]:
    planned = datetime.fromisoformat(state["planned"])
    results = []
    blocked = None
    while planned <= now:
        following = start(planned.date() + DAY) + OPEN
        try:
            result = _settle(root, state["binding"], registry, planned, now)
        except Invalid as exc:
            # Keep the first broken day due. Later days can still publish independently.
            if blocked is None:
                blocked = Invalid(f"{planned.date() - DAY} UTC · {exc}")
        else:
            if result is None:
                following = planned + ((now - planned) // RETRY_INTERVAL + 1) * RETRY_INTERVAL
            else:
                results.append(result)
        planned = following
        if blocked is None:
            state["planned"] = planned.isoformat()
            _save(path, state)
    if blocked is not None:
        raise blocked
    return results


def main(argv: list[str] | None = None) -> None:
    """Enable once and run periodically from the producer's Python environment."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--series", required=True)
    parser.add_argument("--enable", action="store_true")
    args = parser.parse_args(argv)
    try:
        paths = dispatch(args.root, args.series, args.registry, enable=args.enable)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print("\n".join(map(str, paths)) or "waiting")


if __name__ == "__main__":
    main()
