"""Standalone v2 publisher for saved perp_tranche runs. Never starts a strategy."""

import csv
import gzip
import hashlib
import json
import os
import re
import tempfile
from collections import Counter, defaultdict
from collections.abc import Iterator
from datetime import date, datetime, timezone
from decimal import Decimal, localcontext
from pathlib import Path

from .contract import (
    ALL_IMPACTS,
    EXPORT_CUTOFF,
    SERIES_FILE,
    VALUATION,
    WIN_RATE_PLACES,
    BALANCE,
    DAY,
    DIAGNOSTIC,
    LEGACY,
    MINUTE,
    METRICS,
    OKX_REPAIR,
    Invalid,
    Record,
    balanced,
    digest,
    fingerprint,
    identifier,
    number,
    parse_record,
    require,
    start,
    validate,
    read_binding,
    GAPS,
    read_day,
    validate_binding,
    validate_metrics,
    validate_provenance,
)


def _commit(file: Path, data: Record) -> None:
    require(
        not file.parent.is_symlink() and not file.parent.parent.is_symlink(),
        "发布目录不接受链接",
    )
    file.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=file.parent, suffix=".tmp", mode="w", encoding="utf-8"
    ) as tmp:
        json.dump(data, tmp, ensure_ascii=False, allow_nan=False)
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name, file)


class _MinuteGap(Invalid):
    def __init__(self, message: str, first: int, last: int):
        super().__init__(message)
        self.first = datetime.fromtimestamp(first // 10**9, timezone.utc).isoformat()
        self.last = datetime.fromtimestamp(last // 10**9, timezone.utc).isoformat()


def _verify_artifacts(run: Path, path: Record, info: Record) -> None:
    # Early diagnostic archives predate the v2 artifact manifest.
    if "artifacts" not in info and info["diagnostic"]:
        return
    names = ["events.jsonl", "wealth.csv.gz", "terminal.json", "metrics.json"]
    if path.get("prefix_events") is not None:
        names.append("prefix.json")
    for name in names:
        key = f'{path["id"]}/{name}'
        with (run / key).open("rb") as file:
            actual = hashlib.file_digest(file, "sha256").hexdigest()
        require(
            isinstance(info.get("artifacts"), dict)
            and info["artifacts"].get(key) == actual,
            "原始产物与封存记录不符",
        )


def _provenance(info: Record) -> Record:
    return dict(
        run_id=info["run_id"], engine_version=info["engine"], freeze_id=info["freeze"]
    )


def _source(run: Path, path_id: str) -> tuple[Record, Record, int]:
    info = parse_record((run / "run.json").read_bytes())
    raw = (run / "freeze.json").read_bytes()
    frozen = parse_record(raw)
    require(
        info["freeze"] == hashlib.sha256(raw).hexdigest()
        and info.get("checkpoint") == frozen.get("checkpoint")
        and all(
            info[k] == frozen[k]
            for k in ("engine", "sources", "lock", "warmup", "end", "split", "start")
        ),
        "冻结记录不一致",
    )
    require(
        info["run_id"] == run.name and type(info["diagnostic"]) is bool,
        "运行标识不一致",
    )
    validate_provenance(_provenance(info))
    expected = "diagnostic" if info["diagnostic"] else "passed"
    require(
        info["status"] == expected and (run / "report.html").stat().st_size,
        "研究未成功结束",
    )
    (path,) = [p for p in info["paths"] if p["id"] == identifier(path_id)]
    (plan,) = [
        p
        for p in frozen["plans"]
        if all(p[k] == path[k] for k in ("symbol", "capital", "path"))
    ]
    symbol, capital = plan["symbol"], str(plan["capital"])
    require(path_id == f"{symbol}-{capital}-{plan['path']}", "路径与冻结计划不符")
    _verify_artifacts(run, path, info)
    version = digest(
        dict(
            plan=plan,
            sources=frozen["sources"],
            assumptions=frozen["assumptions"],
            rules=frozen["symbols"][symbol]["rules"],
        )
    )
    return (
        info,
        dict(
            mode="diagnostic" if info["diagnostic"] else "simulation",
            strategy_version=version,
            symbol=symbol,
            capital=capital,
            currency="USDT",
            timezone="UTC",
            path_id=path_id,
        ),
        plan["settings"]["parts"],
    )


def require_private_inputs(root: Path, *paths: Path | None) -> None:
    """Keep raw producer inputs and receipts outside the shared summary tree."""
    published = root.resolve()
    require(
        all(not path.resolve().is_relative_to(published) for path in paths if path is not None),
        "发布区与原始运行、校验文件和登记须分离（含链接）",
    )


def active_registry(root: Path, registry: Path, series: str) -> Path:
    """A correction selects a fully registered chain, never a mix of candidate runs."""
    directory = registry / identifier(series)
    pointer = directory / "current.json"
    require_private_inputs(root, directory, pointer)
    if not pointer.exists():
        return registry
    selected = directory / identifier(parse_record(pointer.read_bytes())["chain"])
    require_private_inputs(root, selected)
    require(selected.is_dir() and not selected.is_symlink(), "更正登记目录无效")
    return selected


def receipt_dir(root: Path, registry: Path, series: str, day: date) -> Path:
    """Check the actual destination even when the registry contains the publication root."""
    directory = active_registry(root, registry, series) / series / day.isoformat()
    require_private_inputs(root, registry, directory)
    return directory


def _read_receipt(root: Path, path: Path) -> Record:
    require_private_inputs(root, path)
    return parse_record(path.read_bytes())


def _binding(root: Path, series: str, source: str, run: Path, path_id: str) -> Record:
    require_private_inputs(root, run)
    require(not root.resolve().is_relative_to(run.resolve()), "发布区与原始运行须分离")
    _, spec, _ = _source(run, path_id)
    binding = dict(series_id=identifier(series), source_task=identifier(source), **spec)
    validate_binding(binding, series)
    return binding


def _publish_binding(root: Path, binding: Record) -> Record:
    series = binding["series_id"]
    try:
        _commit(root / series / SERIES_FILE, binding)
    except FileExistsError:
        require(read_binding(root, series) == binding, "序列绑定冲突")
    return binding


def bind(root: Path, series: str, source: str, run: Path, path_id: str) -> Record:
    """Pin a source and a single frozen strategy path in an immutable descriptor."""
    return _publish_binding(root, _binding(root, series, source, run, path_id))


def _minute_state(row: Record, ts: int, expected: int) -> Record:
    if ts != expected:
        # Off-grid samples belong to the minute ending immediately after them.
        minute = ((ts + MINUTE - 1) // MINUTE) * MINUTE
        first = min(expected, minute)
        raise _MinuteGap("分钟点缺失、重复或乱序", first, max(first, minute - MINUTE))
    values = [Decimal(row[key]) for key in BALANCE]
    if not all(x.is_finite() for x in values) or not balanced(*values[:3], values[4]):
        raise _MinuteGap("分钟财富不平", ts, ts)
    return dict(zip(BALANCE, map(number, values)))


def _balances(
    folder: Path, begin: int, end: int, initial: Decimal, parts: int, warmup: int
) -> tuple[Record, Record]:
    opening: Record | None = None
    state: Record = {}
    if begin == warmup:
        unit = initial / parts
        opening = dict(
            zip(
                BALANCE,
                map(number, (unit, initial - unit, Decimal(0), Decimal(0), initial)),
            )
        )
    expected = begin if opening is None else begin + MINUTE
    with gzip.open(folder / "wealth.csv.gz", "rt", encoding="utf-8") as file:
        for row in csv.DictReader(file):
            ts = int(row["ts"])
            # A later timestamp cannot prove that no duplicate follows it.
            if not begin <= ts <= end:
                continue
            state = _minute_state(row, ts, expected)
            expected += MINUTE
            if ts == begin:
                opening = state
    if expected <= end:
        raise _MinuteGap("缺少期初或完整分钟账本", expected, end)
    assert opening is not None
    return opening, state


def _events(
    folder: Path, warmup: int, end: int, expected: Counter[str]
) -> Iterator[Record]:
    # Check the archive's sequence, timestamps and audit counts. Never send
    # later trades to the cash-flow or closed-trade calculations.
    observed: Counter[str] = Counter()
    previous = 0
    with (folder / "events.jsonl").open(encoding="utf-8") as file:
        for seq, line in enumerate(file):
            event = parse_record(line)
            ts = event["ts"]
            require(
                type(ts) is int
                and type(event["sequence"]) is int
                and event["sequence"] == seq
                and ts >= previous,
                "事件缺失或乱序",
            )
            previous = ts
            if ts > warmup:
                observed[event["kind"]] += 1
                if ts <= end:
                    yield event
    require(observed == expected, "事件覆盖不完整")


def _changes(event: Record) -> dict[str, Decimal]:
    kind = event["kind"]
    if kind == "fill":
        require(event["liquidity"] in ("MAKER", "TAKER"), "成交费用类型未知")
        fee = Decimal(event["fee"])
        require(fee >= 0, "费用或划转金额无效")
        return {
            "gross": Decimal(event["gross"]),
            event["liquidity"].lower(): fee,
        }
    if kind == "funding":
        return {kind: Decimal(event["amount"])}
    if kind in ("topup", "withdraw"):
        amount = Decimal(event["amount"])
        if kind == "withdraw":
            kind, amount = "withdrawn", -amount
        require(amount > 0, "费用或划转金额无效")
        return {kind: amount}
    return {}


def _closed_pnl(
    event: Record, changes: dict[str, Decimal], net: dict[int, Decimal]
) -> Decimal | None:
    # An open trade carries its costs across the day boundary.
    if event["kind"] == "funding":
        net[event["group"]] += changes["funding"]
    if event["kind"] == "fill":
        group = event["group"]
        net[group] += changes["gross"] - changes[event["liquidity"].lower()]
        position = Decimal(event["net"])
        require(position.is_finite(), "来源文件缺失或损坏")
        if not position:
            return net.pop(group)
    return None


def _activity(
    folder: Path, begin: int, end: int, warmup: int, expected: Counter[str]
) -> Record:
    totals: dict[str, Decimal] = dict.fromkeys(
        ("gross", "maker", "taker", "funding", "topup", "withdrawn"), Decimal(0)
    )
    net: dict[int, Decimal] = defaultdict(Decimal)
    counts: Counter[str] = Counter()
    first = last = None
    wins = closed = 0
    for event in _events(folder, warmup, end, expected):
        changes = _changes(event)
        pnl = _closed_pnl(event, changes, net)
        if event["ts"] <= begin:
            continue
        require(event["kind"] != "transfer_failed", "资金划转失败")
        first = event["sequence"] if first is None else first
        last = event["sequence"]
        counts[event["kind"]] += 1
        for key, value in changes.items():
            totals[key] += value
        if pnl is not None:
            closed += 1
            wins += pnl > 0
    return dict(
        signals=counts["signal"],
        submitted=counts["submit"],
        fills=counts["fill"],
        closed=closed,
        win_rate=number(round(Decimal(wins) / closed, WIN_RATE_PLACES)) if closed else None,
        event_range=[first, last] if first is not None else None,
        **{key: number(v) for key, v in totals.items()},
    )


def _summary(binding: Record, day: date, run: Path, provenance: Record) -> Record:
    info, spec, parts = _source(run, binding["path_id"])
    require(all(binding[k] == v for k, v in spec.items()), "来源或冻结策略不符")
    provenance.update(_provenance(info))
    if info["diagnostic"] and "artifacts" not in info:
        provenance["warnings"].append(LEGACY)
    begin = int(start(day).timestamp()) * 10**9
    end = begin + 1440 * MINUTE
    require(info["warmup"] <= begin and info["end"] >= end, "研究区间未覆盖目标日")
    folder = run / spec["path_id"]
    require(parse_record((folder / "terminal.json").read_bytes()), "缺少结束快照")
    audits = parse_record((folder / "metrics.json").read_bytes())
    require(
        Decimal(audits["development"]["initial"]) == Decimal(spec["capital"]),
        "初始分配未核实",
    )
    expected: Counter[str] = Counter()
    for section in audits.values():
        require(Decimal(section["difference"]) == 0, "原始审计对账不平")
        expected.update(section["counts"])
    opening, closing = _balances(
        folder, begin, end, Decimal(spec["capital"]), parts, info["warmup"]
    )
    flows = _activity(folder, begin, end, info["warmup"], expected)
    delta = Decimal(closing["wealth"]) - Decimal(opening["wealth"])
    return dict(
        **provenance,
        minute_count=1440,
        opening=opening,
        closing=closing,
        **flows,
        wealth_delta=number(delta),
        difference="0",
        data_as_of=start(day + DAY).isoformat(),
        status="complete",
        gaps=[],
    )


def _seal(run: Path, binding: Record, day: date, validation: Path) -> Record:
    info, spec, _ = _source(run, binding["path_id"])
    require(
        spec["mode"] == "simulation" and all(binding[k] == v for k, v in spec.items()),
        "来源或冻结策略不符",
    )
    raw = validation.read_bytes()
    proof = parse_record(raw)
    require(
        hashlib.sha256(raw).hexdigest() == info["validation"]
        and proof["status"] == "passed"
        and proof["cases"]
        and all(c["passed"] is True for c in proof["cases"])
        and all(info[k] == proof[k] for k in ("engine", "sources", "lock")),
        "正式校验未通过",
    )
    return dict(
        binding=binding,
        day=day.isoformat(),
        run=str(run.resolve()),
        validation=str(validation.resolve()),
        validation_hash=info["validation"],
        freeze=info["freeze"],
        warmup=info["warmup"],
        end=info["end"],
        artifacts=info["artifacts"],
    )


def _registration_binding(
    root: Path, series: str, source: str, run: Path, bind_path: str | None
) -> Record:
    if bind_path is None:
        return read_binding(root, series)
    binding = _binding(root, series, source, run, bind_path)
    if (root / series / SERIES_FILE).exists():
        require(read_binding(root, series) == binding, "序列绑定冲突")
    return binding


def register(
    root: Path,
    series: str,
    day: date,
    registry: Path,
    run: Path,
    validation: Path,
    *,
    exit_code: int,
    source: str,
    bind_path: str | None = None,
) -> None:
    """Record a successful upstream process in the private, v2-only registry.

    Args:
        root: Directory with published summaries.
        series: Bound research series.
        day: Original UTC research date.
        registry: Private completion directory outside the publication tree.
        run: Original run directory.
        validation: Original validation file.
        exit_code: Observed exit status of the producer.
        source: Upstream task name.
        bind_path: Optional strategy path for a first binding.
    """
    require(exit_code == 0, "研究未成功结束")
    directory = receipt_dir(root, registry, series, day)
    require_private_inputs(root, run, validation)
    binding = _registration_binding(root, series, source, run, bind_path)
    require(
        binding["source_task"] == source and binding["series_id"] == series,
        "来源任务不符",
    )
    receipt = _seal(run, binding, day, validation)
    require(
        receipt["warmup"] <= int(start(day).timestamp()) * 10**9
        and receipt["end"] >= int(start(day + DAY).timestamp()) * 10**9,
        "研究区间未覆盖目标日",
    )
    target = directory / f"{identifier(run.name)}.json"
    try:
        _commit(target, receipt)
    except FileExistsError:
        require(_read_receipt(root, target) == receipt, "结束登记冲突")
    # The first visible descriptor must already have an upstream receipt.
    if bind_path is not None:
        _publish_binding(root, binding)


def attempt_path(registry: Path, series: str, day: date) -> Path:
    """Keep attempts separate from immutable JSON completion receipts."""
    return registry / f".{series}-{day}.attempt"


def _registered(root: Path, binding: Record, day: date, registry: Path, run_id: str | None) -> Path:
    registry = active_registry(root, registry, binding["series_id"])
    directory = receipt_dir(root, registry, binding["series_id"], day)
    candidates = list(directory.glob("*.json"))
    if not candidates:
        marker = attempt_path(registry, binding["series_id"], day)
        if marker.is_file() and not marker.is_symlink():
            with marker.open("rb") as attempt:
                failed = attempt.read(7) == b"failed"
            raise Invalid("研究未成功结束" if failed else "上游已尝试，结束登记未完成")
    if run_id:
        selected = identifier(run_id)
        candidates = [path for path in candidates if path.stem == selected]
    require(candidates, "未收到成功结束登记")
    require(len(candidates) == 1, "存在多个候选运行")
    return _verified_registration(root, binding, day, candidates[0])


def registered_revision(root: Path, binding: Record, day: date, registry: Path, run_id: str) -> Path:
    """Resolve an exact published run across the initial and retained OKX repair chains."""
    series = identifier(binding["series_id"])
    active_registry(root, registry, series)
    directory = registry / series
    chains = [directory, *(p / series for p in directory.iterdir() if re.fullmatch(r"[0-9a-f]{64}", p.name))]
    runs = set()
    for chain in chains:
        path = chain / day.isoformat() / f"{identifier(run_id)}.json"
        require(not any(p.is_symlink() for p in (chain.parent, chain, path.parent, path)), "更正登记目录无效")
        if path.is_file():
            # Repairs copy unaffected prefix receipts, so the same sealed run may occur twice.
            runs.add(_verified_registration(root, binding, day, path))
    require(runs, "未收到成功结束登记")
    require(len(runs) == 1, "存在多个候选运行")
    return runs.pop()


def _verified_registration(root: Path, binding: Record, day: date, path: Path) -> Path:
    receipt = _read_receipt(root, path)
    run = Path(receipt["run"])
    validation = Path(receipt["validation"])
    require_private_inputs(root, run, validation)
    require(
        run.name == path.stem and receipt == _seal(run, binding, day, validation),
        "来源与结束登记不一致",
    )
    return run


def _check_source_mode(
    diagnostic: bool,
    run: Path | None,
    registry: Path | None,
    run_id: str | None,
    reason: str | None,
) -> None:
    if diagnostic:
        require(run is not None and registry is None and not run_id, "诊断须指定运行")
    else:
        require(run is None and registry is not None, "日常须使用结束登记")
        require(not run_id or reason, "指定更正运行须说明原因")


def _gap(exc: Exception, day: date, provenance: Record) -> Record:
    message = str(exc) if isinstance(exc, Invalid) and str(exc) in GAPS else "来源文件缺失或损坏"
    gap: Record = dict.fromkeys(METRICS)
    gap.update(
        **provenance,
        status="gap",
        gaps=[message],
        gap_start=exc.first if isinstance(exc, _MinuteGap) else start(day).isoformat(),
        gap_end=exc.last if isinstance(exc, _MinuteGap) else start(day + DAY).isoformat(),
        affected=VALUATION if isinstance(exc, _MinuteGap) else ALL_IMPACTS,
    )
    return gap


def publish(
    root: Path,
    series: str,
    day: date,
    *,
    run: Path | None = None,
    registry: Path | None = None,
    now: datetime | None = None,
    reason: str | None = None,
    run_id: str | None = None,
) -> Path | None:
    """Publish an immutable day or a reasoned gap. Repeated exports are idempotent."""
    binding = read_binding(root, series)
    now = now or datetime.now(timezone.utc)
    diagnostic = binding["mode"] == "diagnostic"
    require(now >= start(day + DAY), "研究日尚未结束")
    _check_source_mode(diagnostic, run, registry, run_id, reason)
    require_private_inputs(root, run, registry)
    summary: Record
    provenance: Record = {"warnings": [DIAGNOSTIC] if diagnostic else []}
    try:
        if registry is not None:
            run = _registered(root, binding, day, registry, run_id)
        assert run is not None
        with localcontext() as ctx:
            ctx.prec = 96
            summary = _summary(binding, day, run, provenance)
            validate_metrics(summary)
    except (
        OSError,
        EOFError,
        ArithmeticError,
        ValueError,
        TypeError,
        KeyError,
        csv.Error,
    ) as exc:
        if reason == OKX_REPAIR:
            raise
        if not diagnostic and now < start(day + DAY) + EXPORT_CUTOFF:
            return None
        summary = _gap(exc, day, provenance)
    data = dict(
        binding,
        **summary,
        schema_version=1,
        research_date=day.isoformat(),
        period_start=start(day).isoformat(),
        period_end=start(day + DAY).isoformat(),
        published_at=now.isoformat(),
    )
    return _publish_revision(root, binding, day, data, reason)


def _publish_revision(
    root: Path, binding: Record, day: date, data: Record, reason: str | None
) -> Path:
    folder = root / binding["series_id"] / day.isoformat()
    try:
        old = read_day(root, binding, day)
    except FileNotFoundError:
        previous = 0
    else:
        previous = old["revision"]
        if fingerprint(old) == fingerprint(data):
            return folder / f"{previous}.json"
        if old["status"] == "gap" and data["status"] == "complete":
            reason = reason or "补齐缺失数据"
        require(reason, "更正须说明原因")
    data.update(
        revision=previous + 1,
        supersedes=previous or None,
        reason=reason if previous else None,
    )
    target = folder / f"{previous + 1}.json"
    validate(data, binding, day, previous + 1)
    try:
        _commit(target, data)
    except FileExistsError:
        current = read_day(root, binding, day)
        require(fingerprint(current) == fingerprint(data), "并发修订冲突")
        return folder / f'{current["revision"]}.json'
    return target
