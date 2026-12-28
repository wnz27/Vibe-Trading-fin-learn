"""Review frozen P4 paths without pooling capital or carrying positions across windows."""

from datetime import date, timedelta
from decimal import Decimal, localcontext

from src.experiments.metrics import compare
from src.experiments.verification import MINUTE_MS
from src.nautilus_daily.contract import Invalid, number, require


def drawdowns(start: int, opening: str, minutes: list[dict]) -> dict:
    """Measure each excursion from the last high, including a partial final excursion."""
    peak, peak_time = Decimal(opening), start
    trough, trough_time = peak, start
    episodes = []
    for row in minutes:
        value, ts = Decimal(row["wealth"]), row["time"]
        if value < trough:
            trough, trough_time = value, ts
        if trough < peak and (value >= peak or row is minutes[-1]):
            episodes.append(
                dict(
                    peak_time=peak_time,
                    trough_time=trough_time,
                    recovery_time=ts if value >= peak else None,
                    peak=number(peak),
                    trough=number(trough),
                    depth_pct=number((peak - trough) * 100 / peak),
                    minutes=(ts - peak_time) // MINUTE_MS,
                    from_trough_minutes=(ts - trough_time) // MINUTE_MS,
                )
            )
        if value >= peak:
            peak = trough = value
            peak_time = ts
    deepest = max(episodes, key=lambda e: Decimal(e["depth_pct"]), default=None)
    return dict(
        max_drawdown_pct=deepest["depth_pct"] if deepest else "0",
        deepest=deepest,
        slowest=max(episodes, key=lambda e: e["minutes"], default=None),
        drawdowns=episodes,
    )


def _check(metric, unit, value, operator, threshold, *, minimum=False, required=True):
    delta = None if value is None else Decimal(value) - Decimal(threshold)
    meets = delta is None or (delta >= 0 if operator == ">=" else delta <= 0)
    return dict(
        metric=metric,
        unit=unit,
        value=value,
        operator=operator,
        threshold=threshold,
        delta=None if delta is None else number(delta),
        status="pass" if meets else "insufficient" if minimum else "fail",
        required=required,
        reason="" if meets else "样本不足" if minimum else "未达标",
    )


def _recovery(arm: dict, criteria: dict) -> dict:
    slowest = arm["slowest"]
    limit = criteria["recovery_minutes"]
    check = _check(
        "A 恢复时长",
        "分钟",
        slowest and slowest["minutes"],
        "<=",
        limit,
        required=criteria["recovery_required"],
    )
    if not slowest:
        check["reason"] = "无回撤，不适用"
    else:
        last = arm["drawdowns"][-1]
        if last["recovery_time"] is None:
            if check["status"] == "fail" and check["value"] > last["minutes"]:
                check["reason"] = f"此前已超时，期末未恢复，已等待 {last['minutes']} 分钟"
                return check
            waited = last["minutes"]
            check.update(
                value=waited,
                delta=str(waited - limit),
                status="fail" if waited >= limit else "insufficient",
                reason=f"未恢复，已等待 {waited} 分钟",
            )
    return check


def _verdict(statuses) -> str:
    return max(statuses, key=("pass", "insufficient", "fail", "invalid").index)


def _entries(table: dict) -> dict:
    return {k: v for k, v in table.items() if not k.startswith(("tier", "exit_"))}


def _arm(path: dict, comparison: dict) -> dict:
    side = path["arm"]
    last = path["minutes"][-1]
    opening = Decimal(path["capital"])
    closed = {event["trade_id"] for event in path["events"] if event["kind"] == "fill" and not Decimal(event["after"])}
    return dict(
        path_id=path["path_id"],
        return_pct=number((Decimal(last["wealth"]) - opening) * 100 / opening),
        closed=len(closed),
        open=int(bool(Decimal(last["position"]))),
        position=last["position"],
        mark=last["mark"],
        paired=_entries(comparison["paired"][side]),
        exit_pending=comparison["whole"][side]["exit_pending"],
        **drawdowns(path["start"], path["capital"], path["minutes"]),
        **_entries(comparison["whole"][side]),
    )


def _return_delta(a: dict, b: dict) -> str:
    # Subtract before division. Two recurring decimal returns can differ by exactly 1 pp.
    return number((Decimal(a["closing"]) - Decimal(b["closing"])) * 100 / Decimal(a["opening"]))


def _drawdown_delta(a: dict, b: dict) -> str:
    # Difference of (1 - trough / peak) fractions, with 1/1 denoting no drawdown.
    left, right = a["deepest"], b["deepest"]
    if not left or not right:
        return number(Decimal(a["max_drawdown_pct"]) - Decimal(b["max_drawdown_pct"]))
    x, y = Decimal(left["peak"]), Decimal(right["peak"])
    return number((Decimal(right["trough"]) * x - Decimal(left["trough"]) * y) * 100 / (x * y))


def _performance(row: dict, original: dict | None, criteria: dict, minimum: int) -> list[dict]:
    a, b = row["A"], row["B"]
    if original is None:
        tests = [
            _check("A 净收益率", "%", a["return_pct"], ">=", criteria["min_return_pct"]),
            _check("A 相对 B 超额", "百分点", row["excess_pp"], ">=", criteria["min_excess_pp"]),
        ]
        if a["closed"] < minimum:
            tests[0].update(status="insufficient", reason="A 已平仓样本不足")
        if min(a["closed"], b["closed"]) < minimum:
            tests[1].update(status="insufficient", reason="A/B 已平仓样本不足")
    else:
        anchor = original["A"]
        row.update(
            drop_pp=_return_delta(anchor, a),
            drawdown_increase_pp=_drawdown_delta(a, anchor),
            signals_delta=a["candidates"] - anchor["candidates"],
            pairs_delta=row["pairs"] - original["pairs"],
            closed_delta=a["closed"] - anchor["closed"],
        )
        tests = [
            _check("A 净收益下降", "百分点", row["drop_pp"], "<=", criteria["max_drop_pp"]),
            _check("A 回撤增加", "百分点", row["drawdown_increase_pp"], "<=", criteria["max_drawdown_increase_pp"]),
        ]
        if min(anchor["closed"], a["closed"]) < minimum:
            for test in tests:
                test.update(status="insufficient", reason="原版或场景 A 已平仓样本不足")
    return tests


def _review(row: dict, paths: dict, criteria: dict, stage: str, original: dict | None) -> None:
    left, right = (paths[f"{row['base']}-{side}"] for side in "AB")
    require(
        left["instrument"] == row["base"] + "-USDT-SWAP.OKX"
        and left["start"] == row["start"]
        and left["end"] == row["end"],
        "路径标的或计分区间不符",
    )
    require(type(left["halted"]) is bool and type(right["halted"]) is bool, "缺少风控状态")
    extra = {"halted", "seal", "prefix", "observation"}
    comparison = compare(*({k: v for k, v in path.items() if k not in extra} for path in (left, right)))
    a, b = _arm(left, comparison), _arm(right, comparison)
    row.update(
        A=a,
        B=b,
        pairs=len(comparison["included"]),
        included=comparison["included"],
        excluded=comparison["excluded"],
        anomalies=comparison["anomalies"],
        excess_pp=_return_delta(a, b),
        cash_pct="0",
        drop_pp="0",
        drawdown_increase_pp="0",
    )
    prefix = "final_" if stage == "final" else ""
    checks = row["checks"]
    checks.extend(
        [
            _check("有效配对", "组", row["pairs"], ">=", criteria[prefix + "min_pairs"], minimum=True),
            _check("A 已平仓", "笔", a["closed"], ">=", criteria[prefix + "min_closed"], minimum=True),
            _check("B 已平仓", "笔", b["closed"], ">=", criteria[prefix + "min_closed"], minimum=True),
            _check("A 风控停止", "次", int(left["halted"]), "<=", 0),
            _check("A 最大回撤", "%", a["max_drawdown_pct"], "<=", criteria["max_drawdown_pct"]),
            _recovery(a, criteria),
        ]
    )
    tests = _performance(row, original, criteria, criteria[prefix + "min_closed"])
    margin = min(Decimal(c["delta"]) * (1 if c["operator"] == ">=" else -1) for c in tests)
    row["margin_pp"] = number(margin)
    row["mandatory"] = _verdict(c["status"] for c in checks if c["required"])
    row["performance"] = _verdict(c["status"] for c in tests)
    checks.extend(tests)
    row["verdict"] = _verdict([row["mandatory"], row["performance"]])


def _rolling(rows: list[dict], scenarios: list[str], criteria: dict) -> list[dict]:
    regimes = [row["regime"] for row in rows if row["scenario"] == "original"]
    checks = [_check("市场环境", "类", len(set(regimes)), ">=", 2, minimum=True)]
    for key, label in (("up", "上涨"), ("down", "下跌"), ("flat", "震荡")):
        checks.append(_check(label, "窗", regimes.count(key), ">=", criteria["regimes"][key], minimum=True))

    for scenario in scenarios:
        group = [r for r in rows if r["scenario"] == scenario]
        target = criteria["passing_windows" if scenario == "original" else "scenario_windows"]
        passed = sum(r["performance"] == "pass" for r in group)
        unknown = sum(r["performance"] == "insufficient" for r in group)
        check = _check(scenario + " 达标", "窗", passed, ">=", target)
        if passed < target <= passed + unknown:
            check.update(status="insufficient", reason="仍有窗口无法判断")

        worst = min(
            (r for r in group if r["performance"] != "insufficient"),
            key=lambda r: Decimal(r["margin_pp"]),
            default=None,
        )
        check.update(scenario=scenario, total=len(group), unknown=unknown, worst_window=worst and worst["window"])
        checks.append(check)
    return checks


def _rows(window: dict, base: str, scenarios: list[str], criteria: dict, stage: str):
    original = None
    for scenario in scenarios:
        row = dict(
            base=base,
            window=window["id"],
            start=window["start"],
            end=window["end"],
            regime=window["regimes"].get(base),
            scenario=scenario,
            checks=[],
            reason="",
        )
        try:
            paths = window["scenarios"][scenario]
            if stage == "rolling":
                require(row["regime"] in {"up", "down", "flat"}, "市场环境缺失")
            if original is not None:
                require(original["verdict"] != "invalid", "无法核验同窗原版")
                anchor = window["scenarios"]["original"][base + "-A"]
                require(
                    all(anchor[k] == paths[base + "-A"][k] for k in ("capital", "budget", "received")),
                    "场景输入或预算不同",
                )
            _review(row, paths, criteria, stage, original)
        except (ValueError, KeyError, TypeError) as exc:
            reason = str(exc) if isinstance(exc, Invalid) else "缺少账本或路径凭据"
            row.update(verdict="invalid", reason=f"缺口 · {reason}")
        if scenario == "original":
            original = row
        yield row


def evaluate(windows: list[dict], criteria: dict, stage: str) -> dict:
    """Return one independent review per contract using the approved, unrounded criteria."""
    require(stage in ("rolling", "final") and windows, "验证阶段或计分窗缺失")
    scenarios = ["original"]
    if stage == "rolling":
        param = criteria["parameter"]
        bases = ["BTC", "ETH"]
        scenarios.extend([param + "_low", param + "_high", "fees", "slippage", "combined"])
    else:
        bases = sorted({key.split("-")[0] for key in windows[0]["scenarios"]["original"]})
        require(len(windows) == 1 and bases and set(bases) <= {"BTC", "ETH"}, "最终名单或区间无效")
    with localcontext() as ctx:
        ctx.prec = 96
        rows = [row for w in windows for base in bases for row in _rows(w, base, scenarios, criteria, stage)]
        checks: dict = {base: [] for base in bases}
        verdicts = dict.fromkeys(bases, "invalid")
        if not any(r["verdict"] == "invalid" for r in rows):
            for base in bases:
                selected = [r for r in rows if r["base"] == base]
                if stage == "rolling":
                    checks[base] = _rolling(selected, scenarios, criteria)
                    verdicts[base] = _verdict([r["mandatory"] for r in selected] + [c["status"] for c in checks[base]])
                else:
                    verdicts[base] = selected[0]["verdict"]
        portfolio = _portfolio(windows, rows, criteria["min_common_days"])
        return dict(rows=rows, verdicts=verdicts, checks=checks, portfolio=portfolio)


DAY_MS = 1440 * MINUTE_MS


def _daily(path: dict) -> dict:
    opening = Decimal(path["capital"])
    result = {}
    for row in path["minutes"]:
        if row["time"] % DAY_MS:
            continue
        closing = Decimal(row["wealth"])
        day = row["time"] // DAY_MS - 1
        if opening > 0:
            result[day] = dict(
                pnl=closing - opening,
                return_pct=(closing - opening) * 100 / opening,
                notional=abs(Decimal(row["position"]) * Decimal(row["mark"])),
            )
        opening = closing
    return result


def _correlation(days: list[dict], minimum: int, single: bool) -> tuple[str | None, str]:
    if single:
        return None, "缺另一候选"
    if len(days) < max(minimum, 2):
        return None, "共同有效日不足"

    def centered(base: str) -> list[Decimal]:
        values = [Decimal(row[base]["return_pct"]) for row in days]
        if len(set(values)) == 1:
            return [Decimal(0)] * len(values)
        total = sum(values)
        return [v * len(days) - total for v in values]

    x, y = centered("BTC"), centered("ETH")
    denom = (sum((v * v for v in x), Decimal(0)) * sum((v * v for v in y), Decimal(0))).sqrt()
    if not denom:
        return None, "日收益序列恒定"
    return number(sum(a * b for a, b in zip(x, y, strict=True)) / denom), ""


def _portfolio_inputs(windows: list[dict], rows: list[dict]) -> tuple[dict, set[int]]:
    valid = {(r["window"], r["base"]) for r in rows if r["scenario"] == "original" and r["verdict"] != "invalid"}
    daily: dict = {"BTC": {}, "ETH": {}}
    expected: set[int] = set()
    for window in windows:
        expected.update(range(window["start"] // DAY_MS, window["end"] // DAY_MS))
        for base in daily:
            if (window["id"], base) in valid:
                daily[base].update(_daily(window["scenarios"]["original"][base + "-A"]))
    return daily, expected


def _portfolio(windows: list[dict], rows: list[dict], minimum: int) -> dict:
    daily, expected = _portfolio_inputs(windows, rows)
    days = []
    missing = []
    losses = 0
    worst = worst_total = None
    for index in sorted(expected):
        day = (date(1970, 1, 1) + timedelta(days=index)).isoformat()
        if index not in daily["BTC"] or index not in daily["ETH"]:
            missing.append(day)
            continue
        a, b = daily["BTC"][index], daily["ETH"][index]
        total = a["pnl"] + b["pnl"]
        if worst_total is None or total < worst_total:
            worst_total = total
            worst = dict(date=day, BTC=number(a["pnl"]), ETH=number(b["pnl"]))
        losses += int(a["pnl"] < 0 and b["pnl"] < 0)
        exposure = a["notional"] + b["notional"]
        row: dict = {"date": day}
        for base, value in (("BTC", a), ("ETH", b)):
            row[base] = dict(
                pnl=number(value["pnl"]),
                return_pct=number(value["return_pct"]),
                notional=number(value["notional"]),
                weight_pct=number(value["notional"] * 100 / exposure) if exposure else None,
            )
        days.append(row)
    correlation, reason = _correlation(days, minimum, len({r["base"] for r in rows}) == 1)
    return dict(
        common_days=len(days),
        missing_days=missing,
        loss_days=losses,
        correlation=correlation,
        reason=reason,
        worst_day=worst,
        days=days,
    )
