"""Standalone v2 publisher for saved perp_tranche runs. Never starts a strategy."""

import csv
import gzip
import hashlib
import json
import os
import tempfile
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal, localcontext
from pathlib import Path

from .contract import (
    ALL_IMPACTS,
    EXPORT_CUTOFF,
    VALUATION,
    BALANCE,
    DAY,
    DIAGNOSTIC,
    LEGACY,
    MINUTE,
    METRICS,
    Invalid,
    Record,
    digest,
    fingerprint,
    identifier,
    number,
    reconcile,
    require,
    start,
    validate,
    read_binding,
    GAPS,
    read_day,
    validate_binding,
)


def _commit(file: Path, data: Record) -> None:
    require(
        not file.parent.is_symlink() and not file.parent.parent.is_symlink(),
        "发布目录不接受链接",
    )
    file.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=file.parent, suffix=".tmp", mode="w", encoding="utf-8", delete=False
    ) as tmp:
        try:
            json.dump(data, tmp, ensure_ascii=False, allow_nan=False)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.link(tmp.name, file)
        finally:
            os.unlink(tmp.name)


class _MinuteGap(Invalid):
    def __init__(self, message: str, first: int, last: int):
        super().__init__(message)
        self.first = datetime.fromtimestamp(first // 10**9, timezone.utc).isoformat()
        self.last = datetime.fromtimestamp(last // 10**9, timezone.utc).isoformat()


def _verify_artifacts(run: Path, path_id: str, info: Record) -> None:
    # Early diagnostic archives predate the v2 artifact manifest.
    if "artifacts" not in info and info["diagnostic"]:
        return
    for name in ("events.jsonl", "wealth.csv.gz", "terminal.json", "metrics.json"):
        key = f"{path_id}/{name}"
        with (run / key).open("rb") as file:
            actual = hashlib.file_digest(file, "sha256").hexdigest()
        require(
            isinstance(info.get("artifacts"), dict)
            and info["artifacts"].get(key) == actual,
            "原始产物与封存记录不符",
        )


def _source(run: Path, path_id: str) -> tuple[Record, Record, int]:
    info = json.loads((run / "run.json").read_bytes())
    raw = (run / "freeze.json").read_bytes()
    frozen = json.loads(raw)
    require(
        info["freeze"] == hashlib.sha256(raw).hexdigest()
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
    _verify_artifacts(run, path_id, info)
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


def bind(root: Path, series: str, source: str, run: Path, path_id: str) -> Record:
    """Pin a source and a single frozen strategy path in an immutable descriptor."""
    _, spec, _ = _source(run, path_id)
    binding = dict(series_id=identifier(series), source_task=identifier(source), **spec)
    validate_binding(binding, series)
    require(
        not root.resolve().is_relative_to(run.resolve())
        and not run.resolve().is_relative_to(root.resolve()),
        "发布区与原始运行须分离",
    )
    _commit(root / series / "series.json", binding)
    return binding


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
            if ts < begin:
                continue
            if ts > end:
                break
            if ts != expected:
                first, last = (expected, ts - MINUTE) if ts > expected else (ts, ts)
                raise _MinuteGap("分钟点缺失、重复或乱序", first, max(first, last))
            expected += MINUTE
            values = [Decimal(row[key]) for key in BALANCE]
            if not all(x.is_finite() for x in values) or sum(values[:3]) != values[4]:
                raise _MinuteGap("分钟财富不平", ts, ts)
            state = dict(zip(BALANCE, map(number, values)))
            if ts == begin:
                opening = state
    if expected <= end:
        raise _MinuteGap("缺少期初或完整分钟账本", expected, end)
    assert opening is not None
    return opening, state


def _activity(
    folder: Path, begin: int, end: int, warmup: int, expected: Counter[str]
) -> Record:
    observed: Counter[str] = Counter()
    remaining = 0
    totals = dict.fromkeys(
        ("gross", "maker", "taker", "funding", "topup", "withdrawn"), Decimal(0)
    )
    net: dict[int, Decimal] = defaultdict(Decimal)
    counts: Counter[str] = Counter()
    first = last = None
    previous = wins = closed = 0
    with (folder / "events.jsonl").open(encoding="utf-8") as file:
        for seq, line in enumerate(file):
            event = json.loads(line)
            ts = event["ts"]
            if ts > end:
                # The audit covers the entire archive. Count opaque trailing records
                # for completeness without interpreting future trades or P&L.
                remaining = 1 + sum(1 for _ in file)
                break
            require(event["sequence"] == seq and ts >= previous, "事件缺失或乱序")
            previous = ts
            kind = event["kind"]
            if ts > warmup:
                observed[kind] += 1
            if ts > begin:
                first = seq if first is None else first
                last = seq
                counts[kind] += 1
                require(kind != "transfer_failed", "资金划转失败")
                if kind in ("topup", "withdraw"):
                    amount = Decimal(event["amount"])
                    if kind == "topup":
                        totals["topup"] += amount
                    else:
                        totals["withdrawn"] -= amount
            if kind == "funding":
                amount = Decimal(event["amount"])
                net[event["group"]] += amount
                if ts > begin:
                    totals["funding"] += amount
            if kind == "fill":
                group = event["group"]
                gross, fee = Decimal(event["gross"]), Decimal(event["fee"])
                net[group] += gross - fee
                if ts > begin:
                    require(
                        event["liquidity"] in ("MAKER", "TAKER"), "成交费用类型未知"
                    )
                    totals[event["liquidity"].lower()] += fee
                    totals["gross"] += gross
                if not Decimal(event["net"]):
                    pnl = net.pop(group)
                    if ts > begin:
                        closed += 1
                        wins += pnl > 0
    require(
        observed <= expected and observed.total() + remaining == expected.total(),
        "事件覆盖不完整",
    )
    return dict(
        signals=counts["signal"],
        submitted=counts["submit"],
        fills=counts["fill"],
        closed=closed,
        win_rate=number(round(Decimal(wins) / closed, 28)) if closed else None,
        event_range=[first, last] if first is not None else None,
        **{key: number(v) for key, v in totals.items()},
    )


def _summary(binding: Record, day: date, run: Path, provenance: Record) -> Record:
    info, spec, parts = _source(run, binding["path_id"])
    require(all(binding[k] == v for k, v in spec.items()), "来源或冻结策略不符")
    provenance.update(
        run_id=info["run_id"], engine_version=info["engine"], freeze_id=info["freeze"]
    )
    if info["diagnostic"] and "artifacts" not in info:
        provenance["warnings"].append(LEGACY)
    begin = int(start(day).timestamp()) * 10**9
    end = begin + 1440 * MINUTE
    require(info["warmup"] <= begin and info["end"] >= end, "研究区间未覆盖目标日")
    folder = run / spec["path_id"]
    require((folder / "terminal.json").stat().st_size, "缺少结束快照")
    audits = json.loads((folder / "metrics.json").read_bytes())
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
    proof = json.loads(raw)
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
        freeze=info["freeze"],
        warmup=info["warmup"],
        end=info["end"],
        artifacts=info["artifacts"],
    )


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
) -> None:
    """Record a successful upstream process in the private, v2-only registry."""
    require(exit_code == 0, "研究未成功结束")
    binding = read_binding(root, series)
    require(
        binding["source_task"] == source and binding["series_id"] == series,
        "来源任务不符",
    )
    require(
        not registry.resolve().is_relative_to(root.resolve()), "结束登记须在发布区之外"
    )
    receipt = _seal(run, binding, day, validation)
    require(
        receipt["warmup"] <= int(start(day).timestamp()) * 10**9
        and receipt["end"] >= int(start(day + DAY).timestamp()) * 10**9,
        "研究区间未覆盖目标日",
    )
    target = registry / series / day.isoformat() / f"{identifier(run.name)}.json"
    if target.exists():
        require(json.loads(target.read_bytes()) == receipt, "结束登记冲突")
    else:
        _commit(target, receipt)


def _registered(binding: Record, day: date, registry: Path, run_id: str | None) -> Path:
    candidates = list(
        (registry / binding["series_id"] / day.isoformat()).glob("*.json")
    )
    if run_id:
        candidates = [path for path in candidates if path.stem == identifier(run_id)]
    require(candidates, "未收到成功结束登记")
    require(len(candidates) == 1, "存在多个候选运行")
    receipt = json.loads(candidates[0].read_bytes())
    run = Path(receipt["run"])
    require(
        run.name == candidates[0].stem
        and receipt == _seal(run, binding, day, Path(receipt["validation"])),
        "来源与结束登记不一致",
    )
    return run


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
    directory = root / identifier(series)
    binding = read_binding(root, series)
    now = now or datetime.now(timezone.utc)
    diagnostic = binding["mode"] == "diagnostic"
    require(not run_id or (not diagnostic and reason), "指定更正运行须说明原因")
    require(now >= start(day + DAY), "研究日尚未结束")
    require(
        (diagnostic and run is not None and registry is None)
        or (not diagnostic and registry is not None and run is None),
        "诊断须指定运行，日常须使用结束登记",
    )
    summary: Record
    provenance: Record = {"warnings": [DIAGNOSTIC] if diagnostic else []}
    try:
        if registry is not None:
            run = _registered(binding, day, registry, run_id)
        assert run is not None
        with localcontext() as ctx:
            ctx.prec = 96
            summary = _summary(binding, day, run, provenance)
            reconcile(summary)
    except (
        OSError,
        EOFError,
        ArithmeticError,
        ValueError,
        TypeError,
        KeyError,
        csv.Error,
    ) as exc:
        if not diagnostic and now < start(day + DAY) + EXPORT_CUTOFF:
            return None
        message = (
            str(exc)
            if isinstance(exc, Invalid) and str(exc) in GAPS
            else "来源文件缺失或损坏"
        )
        summary = {key: None for key in METRICS}
        summary.update(
            **provenance,
            status="gap",
            gaps=[message],
            gap_start=(
                exc.first if isinstance(exc, _MinuteGap) else start(day).isoformat()
            ),
            gap_end=(
                exc.last
                if isinstance(exc, _MinuteGap)
                else start(day + DAY).isoformat()
            ),
            affected=VALUATION if isinstance(exc, _MinuteGap) else ALL_IMPACTS,
        )
    data = dict(
        binding,
        **summary,
        schema_version=1,
        research_date=day.isoformat(),
        period_start=start(day).isoformat(),
        period_end=start(day + DAY).isoformat(),
        published_at=now.isoformat(),
    )
    folder = directory / day.isoformat()
    previous = max(
        (int(p.stem) for p in folder.glob("*.json") if p.stem.isdigit()), default=0
    )
    if previous:
        prior = folder / f"{previous}.json"
        old = read_day(root, binding, day)
        if fingerprint(old) == fingerprint(data):
            return prior
        if old["status"] == "gap" and data["status"] == "complete":
            reason = "补齐缺失数据"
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
        require(
            fingerprint(read_day(root, binding, day)) == fingerprint(data),
            "并发修订冲突",
        )
    return target
