"""Run an explicitly supplied v2 producer once and register its completed UTC day."""

import argparse
import fcntl
import os
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from .contract import DAY, Invalid, identifier, read_binding, require
from .exporter import attempt_path, register


def _preflight(args: argparse.Namespace) -> None:
    """Refuse a mismatched task before spending an upstream run."""
    root = args.root.resolve()
    series = identifier(args.series)
    source = identifier(args.source)
    require(args.validation.is_file(), "缺少原始校验文件")
    require(
        all(not p.resolve().is_relative_to(root) for p in (args.registry, args.runs, args.validation)),
        "原始运行、校验文件和登记须在发布区之外",
    )
    if args.bind_path is not None:
        identifier(args.bind_path)
    try:
        binding = read_binding(args.root, series)
    except FileNotFoundError:
        require(args.bind_path is not None, "首次登记须指定 --bind-path")
        return
    require(
        binding["source_task"] == source
        and binding["mode"] == "simulation"
        and args.bind_path in (None, binding["path_id"]),
        "来源或正式路径与现有绑定不符",
    )


def _produce(command: list[str], runs: Path, day: date) -> tuple[int, Path]:
    # v2 prints the new directory before starting the run. Later output is progress.
    existing = set(runs.glob("run-*"))
    env = dict(os.environ, NAUTILUS_RESEARCH_DATE=day.isoformat())
    with subprocess.Popen(command, env=env, stdout=subprocess.PIPE, text=True) as child:
        assert child.stdout is not None
        first = child.stdout.readline()
        print(first, end="", flush=True)
        for line in child.stdout:
            sys.stdout.write(line)
    run = Path(first.rstrip("\n"))
    if child.returncode == 0:
        require(
            run.parent == runs and run not in existing and not run.is_symlink(),
            "须由上游输出本次新建的运行目录",
        )
    return child.returncode, run


def _produce_once(args: argparse.Namespace, day: date) -> tuple[int, Path]:
    # A lost exit or failed registration cannot prove that the run is safe to repeat.
    marker = attempt_path(args.registry, args.series, day)
    try:
        fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise Invalid("当日已尝试启动，请核实原始退出记录并人工恢复登记") from None
    try:
        os.fsync(fd)
        directory = os.open(args.registry, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        code, run = _produce(args.command[1:], args.runs.resolve(), day)
        if code:
            os.write(fd, b"failed")
            os.fsync(fd)
        return code, run
    finally:
        os.close(fd)


def _run(args: argparse.Namespace, day: date) -> int:
    _preflight(args)
    args.registry.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(args.registry / f".{args.series}.lock", os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        folder = args.registry / args.series / str(day)
        require(not any(folder.glob("*.json")), "当日已有成功结束登记，请勿重复启动")
        code, run = _produce_once(args, day)
        if code:
            return code if code > 0 else 128 - code
        register(
            args.root,
            args.series,
            day,
            args.registry,
            run,
            args.validation,
            exit_code=code,
            source=args.source,
            bind_path=args.bind_path,
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run on the producer host only, in place of its normal command."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--series", required=True)
    parser.add_argument("--source", required=True)
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--validation", type=Path, required=True)
    parser.add_argument("--planned", type=datetime.fromisoformat, required=True)
    parser.add_argument("--bind-path", help="Bind a first formal run after validation")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if args.command[:1] != ["--"] or len(args.command) < 2:
        parser.error("expected -- followed by the producer command")
    if args.planned.tzinfo is None:
        parser.error("--planned requires an explicit timezone")
    try:
        day = args.planned.astimezone(timezone.utc).date() - DAY
        require(day < datetime.now(timezone.utc).date(), "研究日尚未结束")
        return _run(args, day)
    except (OSError, ValueError, OverflowError, KeyError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
