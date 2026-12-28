"""Frozen review criteria for the two predeclared OKX A/B pairs."""

import hashlib
import re
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from src.experiments.planning import public_text
from src.experiments.service import Experiment
from src.nautilus_daily.contract import Invalid, digest, require
from src.nautilus_daily.okx import DAY
from . import engine

EPOCH = date(1970, 1, 1)
COUNTS = (
    "min_pairs",
    "min_closed",
    "final_min_pairs",
    "final_min_closed",
    "min_common_days",
    "passing_windows",
    "scenario_windows",
    "recovery_minutes",
    "observation_days",
    "cutoff_minutes",
)
AMOUNTS = (
    "min_return_pct",
    "min_excess_pp",
    "max_drawdown_pct",
    "max_drop_pp",
    "max_drawdown_increase_pp",
    "regime_pct",
    "low",
    "high",
    "maker_bps",
    "taker_bps",
    "slippage_bps",
)
REFERENCE = ("experiment_id", "revision", "run_id", "report_revision")


def version() -> str:
    code = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in Path(__file__).parent.glob("*.py")}
    return digest(code)


def last_day(end: int) -> str:
    return (EPOCH + timedelta(days=(end - 1) // DAY)).isoformat()


def origin(project: str, ref: dict) -> dict:
    experiment = Experiment(project, ref["experiment_id"])
    detail = experiment.validation_source(ref["revision"], ref["run_id"], ref["report_revision"])
    plan = detail["plan"]
    identities, results = {}, {}
    for market in plan["markets"]:
        instrument, base = market["instrument"], market["rules"]["base"]
        table = detail["comparisons"][base]
        results[base] = dict(pairs=len(table["included"]), conclusion=table["verdict"], benchmark_path_id=base + "-B")
        identities[base] = dict(
            instrument=instrument,
            path_id=base + "-A",
            source_hash=detail["strategy"]["checksum"],
            parameters_hash=digest(plan["parameters"]),
            assumptions_hash=digest(dict(rules=plan["rules"], contract=market["rules"], versions=plan["versions"])),
        )
    source = dict(
        **{k: ref[k] for k in REFERENCE},
        freeze_id=detail["freeze_id"],
        hypothesis=plan["hypothesis"],
        criteria=plan["criteria"],
        parameters=plan["parameters"],
        results=results,
        development_end=last_day(max(m["end"] for m in plan["markets"])),
        reproduced=detail["reproduced"],
        plan_revision=detail["plan_revision"],
        inputs=[i for m in plan["markets"] for i in m["inputs"]],
        definition=plan["definition"],
        runtime=plan["versions"]["runtime"],
    )
    return dict(
        source=source,
        question=plan["question"],
        identities=identities,
        rules={m["rules"]["base"]: m["rules"] for m in plan["markets"]},
    )


def validate_origin(state: dict) -> None:
    current = origin(state["project_id"], state["source"])
    current["source"]["reproduced"] = state["source"]["reproduced"]
    require(all(state[k] == value for k, value in current.items()), "原实验版本与批准凭据不一致")
    require(state["validator"] == version(), "验证器版本已变更，需重新评审")


def _fields(criteria: dict) -> list[str]:
    keys = {*COUNTS, *AMOUNTS, "basis", "development_end", "regimes", "parameter", "recovery_required"}
    require(criteria.keys() <= keys, "包含未定义的评审条件")
    errors = [f"{key} · 缺少必需条件" for key in sorted(keys - criteria.keys())]
    for key in COUNTS:
        if key in criteria and not _count(criteria[key]):
            errors.append(f"{key} · 须为正整数")
    for key in AMOUNTS:
        if key in criteria and not _amount(criteria[key]):
            errors.append(f"{key} · 请按指定单位填写十进制阈值")
    return errors


def _count(value: object) -> bool:
    return type(value) is int and 0 < value <= 10**8


def _amount(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"-?[0-9]{1,10}(?:[.][0-9]{1,12})?", value) is not None


def _regimes(regimes: object, windows: int) -> bool:
    # At least two distinct regimes must be possible even when all minima are zero.
    return (
        isinstance(regimes, dict)
        and regimes.keys() == {"up", "down", "flat"}
        and all(type(v) is int and v >= 0 for v in regimes.values())
        and sum(regimes.values()) <= windows
        and max(regimes.values()) < windows
    )


def _limits(criteria: dict, n: int) -> list[str]:
    errors = []
    if n < 2 or max(criteria["passing_windows"], criteria["scenario_windows"]) > n:
        errors.append("至少两窗且达标数不可超过总窗数")
    if not _regimes(criteria["regimes"], n):
        errors.append("环境最低窗数不完整或不可满足")
    if criteria["observation_days"] > 89 or Decimal(criteria["regime_pct"]) <= 0:
        errors.append("观察期须为 1–89 天且环境阈值为正")
    if (
        not 0 <= Decimal(criteria["max_drawdown_pct"]) <= 100
        or min(Decimal(criteria[k]) for k in ("max_drop_pp", "max_drawdown_increase_pp")) < 0
    ):
        errors.append("风险或退化上限无效")
    return errors


def _periods(criteria: dict, windows: list[dict], holdout: dict | None, floor: str) -> list[str]:
    try:
        cutoff = date.fromisoformat(criteria["development_end"])
    except (TypeError, ValueError):
        return ["开发与调参截止日无效"]
    if cutoff.isoformat() != criteria["development_end"]:
        return ["开发与调参截止日无效，须为 YYYY-MM-DD"]
    errors = []
    if cutoff.isoformat() < floor:
        errors.append("开发截止早于已用样本")
    end = ((cutoff - EPOCH).days + 1) * DAY
    for i, w in enumerate(windows, 1):
        if w["start"] < end:
            errors.append(f"第 {i} 窗早于开发截止次日或与前窗重叠")
        if w["start"] + criteria["cutoff_minutes"] * 60000 >= w["end"]:
            errors.append(f"第 {i} 窗预检时间超出计分区间")
        end = w["end"]
    if not holdout or holdout["start"] < end:
        errors.append("最终留出须位于全部滚动计分窗之后")
    return errors


def issues(criteria: dict, windows: list[dict], holdout: dict | None, source: dict, floor: str) -> list[str]:
    """Blank, contradictory or unsupported conditions have no executable interpretation."""
    errors = _fields(criteria)
    if errors:
        return errors
    if type(criteria["recovery_required"]) is not bool:
        errors.append("恢复期限须指定为必需或观察")
    if not isinstance(criteria["basis"], str) or not criteria["basis"].strip():
        errors.append("需说明调参截止及库外暴露依据")
    else:
        public_text(criteria["basis"])
    errors.extend(_limits(criteria, len(windows)))
    errors.extend(_periods(criteria, windows, holdout, max(source["development_end"], floor)))
    try:
        engine.scenarios(source["parameters"], criteria)
    except (Invalid, ValueError) as exc:
        errors.append(str(exc))
    return errors
