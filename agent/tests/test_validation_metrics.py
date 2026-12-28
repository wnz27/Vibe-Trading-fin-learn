"""P4 hand-calculated risk, candidate and portfolio decisions."""

from decimal import Decimal

import pytest

from src.nautilus_daily.contract import Invalid
from src.validations import metrics

MIN = 60_000
DAY = 24 * 60 * MIN


def test_repeated_peaks_first_trough_and_slowest_drawdown_are_separate() -> None:
    points = ["80", "100", "100", "98", "96", "96", "101", "90"]
    risk = metrics.drawdowns(0, "100", [dict(time=i * MIN, wealth=v) for i, v in enumerate(points, 1)])
    assert len(risk["drawdowns"]) == 3
    assert risk["max_drawdown_pct"] == "20"
    assert risk["deepest"] == dict(
        peak_time=0,
        trough_time=MIN,
        recovery_time=2 * MIN,
        peak="100",
        trough="80",
        depth_pct="20",
        minutes=2,
        from_trough_minutes=1,
    )
    assert risk["slowest"] == dict(
        peak_time=3 * MIN,
        trough_time=5 * MIN,
        recovery_time=7 * MIN,
        peak="100",
        trough="96",
        depth_pct="4",
        minutes=4,
        from_trough_minutes=2,
    )
    assert risk["drawdowns"][-1]["recovery_time"] is None
    assert risk["drawdowns"][-1]["minutes"] == 1


RULES = dict(
    min_pairs=2,
    min_closed=2,
    final_min_pairs=2,
    final_min_closed=2,
    min_common_days=3,
    passing_windows=2,
    scenario_windows=3,
    recovery_minutes=3,
    min_return_pct="0",
    min_excess_pp="1",
    max_drawdown_pct="20",
    max_drop_pp="2",
    max_drawdown_increase_pp="20",
    recovery_required=True,
    regimes=dict(up=1, down=1, flat=1),
    parameter="volume",
)


def path(arm: str, values: list[str], day: int = 1, base: str = "BTC", status: str = "closed") -> dict:
    """Two round trips, first breaks even. Each buys one at 100 with no fees."""
    end = DAY * day
    start = end - (len(values) + 6) * MIN
    entry = start + 7 * MIN
    instrument = base + "-USDT-SWAP.OKX"
    events = []
    pnl = str(Decimal(values[-1]) - 100)

    def trade(signal, until, offset, close):
        sid = f"{instrument}:long:{signal}"

        def add(kind, ts, **fields):
            events.append(dict(sequence=len(events) + 1, kind=kind, time=ts, signal_id=sid, **fields))

        tiers = 3 if arm == "A" and status != "downgrade" else 1
        add("signal", signal, direction="long", price="100", atr="1")
        if status == "skip":
            add("skip", signal, reason="busy")
            return
        add("quote", signal, bid="100", ask="101")
        add("plan", signal, budget="300", tiers=tiers, unused="0" if tiers == 3 else "200")
        for i in range(1, tiers + 1):
            add("submit", signal, order_id=f"o{offset + i}", leg="entry", tier=i, quantity="1", price="100")
        for i in range(1, tiers + 1):
            add("arrive", signal + 1, order_id=f"o{offset + i}")
            if i > 1 or status != "closed":
                add("reject", signal + 1, order_id=f"o{offset + i}", reason="venue_rejection")
        if status != "closed":
            return
        add(
            "fill",
            signal + 2 * MIN,
            order_id=f"o{offset + 1}",
            trade_id=f"t{offset + 1}",
            role="maker" if arm == "A" else "taker",
            price="100",
            quantity="1",
            before="0",
            after="1",
            fee="0",
            gross="0",
        )
        add("submit", until - 1, order_id=f"o{offset + 4}", leg="exit", quantity="1")
        if until == end:
            add("funding", end, rate="0", position="1", mark=close, amount="0")
        add(
            "fill",
            until,
            order_id=f"o{offset + 4}",
            trade_id=f"t{offset + 2}",
            role="taker",
            price=close,
            quantity="1",
            before="1",
            after="0",
            fee="0",
            gross=str(Decimal(close) - 100),
        )

    if status == "closed":
        trade(start + MIN, start + 4 * MIN, 0, "100")
    trade(start + 5 * MIN, end, 4, values[-1])
    minutes = []
    for i, mark in enumerate(["100"] * 6 + values, 1):
        ts = start + i * MIN
        held = status == "closed" and (i == 3 or entry <= ts < end)
        minutes.append(
            dict(
                time=ts,
                position="1" if held else "0",
                mark=mark,
                wealth=mark,
                floating=str(Decimal(mark) - 100) if held else "0",
            )
        )
    return dict(
        instrument=instrument,
        arm=arm,
        path_id=f"{base}-{arm}",
        capital="100",
        budget="300",
        start=start,
        end=end,
        received={k: "a" * 64 for k in ("trade", "mark", "warmup", "funding", "book")},
        events=events,
        minutes=minutes,
        closing=dict(gross=pnl, floating="0", wealth=values[-1], position="0", difference="0"),
        halted=False,
    )


def final(values: list[str], rules: dict = RULES, status: str = "closed") -> dict:
    a = path("A", values, status=status)
    b = path("B", ["100"] * (len(values) - 1) + ["104" if status == "closed" else "100"], status=status)
    window = dict(
        id="final", start=a["start"], end=a["end"], regimes={}, scenarios=dict(original={"BTC-A": a, "BTC-B": b})
    )
    return metrics.evaluate([window], rules, "final")


def test_final_exact_recovery_unrecovered_and_censored_at_cutoff() -> None:
    result = final(["100", "110", "88", "99", "110"])
    assert result["verdicts"] == {"BTC": "pass"}
    (row,) = result["rows"]
    assert row["pairs"] == row["A"]["closed"] == row["B"]["closed"] == 2
    assert row["margin_pp"] == "5"
    assert (row["A"]["return_pct"], row["B"]["return_pct"], row["cash_pct"], row["excess_pp"]) == ("10", "4", "0", "6")
    assert row["A"]["deepest"] == dict(
        peak_time=DAY - 3 * MIN,
        trough_time=DAY - 2 * MIN,
        recovery_time=DAY,
        peak="110",
        trough="88",
        depth_pct="20",
        minutes=3,
        from_trough_minutes=2,
    )
    assert final(["100", "110", "88", "99", "109.99"])["verdicts"] == {"BTC": "fail"}
    overdue = final(["100", "110", "88", "99", "109", "109.99"])["rows"][0]
    assert any(c["reason"] == "未恢复，已等待 4 分钟" and c["status"] == "fail" for c in overdue["checks"])
    assert final(["100", "100", "110", "88", "109.99"])["verdicts"] == {"BTC": "insufficient"}
    assert final(["100", "110", "88", "99", "109.99"], dict(RULES, recovery_required=False))["verdicts"] == {
        "BTC": "pass"
    }
    assert final(["100", "110", "88", "99", "109.99", "110"])["verdicts"] == {"BTC": "fail"}


def test_all_rejections_remain_paired_but_skip_and_downgrade_do_not_count() -> None:
    result = final(["100", "100"], status="reject")
    assert result["verdicts"] == {"BTC": "insufficient"}
    (row,) = result["rows"]
    assert row["pairs"] == 1 and not row["excluded"]
    for arm, count in (("A", 3), ("B", 1)):
        assert row[arm]["closed"] == 0
        for table in (row[arm], row[arm]["paired"]):
            assert table["submitted"] == table["unfilled"] == count
            assert (table["fill_rate"], table["completion"], table["fee_per_10000"]) == ("0", "0", None)
    for mode, reason in (("skip", "跳过"), ("downgrade", "降为")):
        (row,) = final(["100", "100"], status=mode)["rows"]
        assert row["pairs"] == 0
        assert reason in row["excluded"][0]["reasons"][0]
        for arm in ("A", "B"):
            assert row[arm]["paired"]["submitted"] == 0
            if mode == "skip":
                assert row[arm]["fill_rate"] is row[arm]["completion"] is row[arm]["fee_per_10000"] is None


def test_missing_ledger_evidence_invalidates_batch_and_preserves_gap() -> None:
    for defect in ("minutes", "events", "received"):
        a, b = (path(arm, ["100", "110"]) for arm in "AB")
        if defect == "received":
            a["received"]["trade"] = "b" * 64
        else:
            a[defect].pop(3)
        inputs = {"BTC-A": a, "BTC-B": b, **{f"ETH-{arm}": path(arm, ["100", "105"], base="ETH") for arm in "AB"}}
        result = metrics.evaluate(
            [dict(id="final", start=a["start"], end=a["end"], regimes={}, scenarios={"original": inputs})],
            RULES,
            "final",
        )
        assert result["verdicts"] == {"BTC": "invalid", "ETH": "invalid"}
        assert "缺口" in result["rows"][0]["reason"]
        assert "A" not in result["rows"][0]


def rolling() -> list[dict]:
    cases = []
    for day, (a, b, regime) in enumerate((("103", "101", "up"), ("101", "102", "down"), ("102", "101", "flat")), 1):
        paths = {
            f"{base}-{side}": path(side, ["100", closing], day, base)
            for base in ("BTC", "ETH")
            for side, closing in (("A", a), ("B", b))
        }
        cases.append(
            dict(
                id=f"w{day}",
                start=paths["BTC-A"]["start"],
                end=day * DAY,
                regimes=dict(BTC=regime, ETH=regime),
                scenarios={
                    name: paths.copy()
                    for name in ("original", "volume_low", "volume_high", "fees", "slippage", "combined")
                },
            )
        )
    return cases


def test_two_of_three_and_degradation_threshold_keep_exact_denominator() -> None:
    cases = rolling()
    cases[0]["scenarios"]["combined"]["BTC-A"] = path("A", ["100", "101"])
    result = metrics.evaluate(cases, RULES, "rolling")
    assert result["verdicts"] == {"BTC": "pass", "ETH": "pass"}
    assert len(result["rows"]) == 36
    assert [r["verdict"] for r in result["rows"] if r["base"] == "BTC" and r["scenario"] == "original"] == [
        "pass",
        "fail",
        "pass",
    ]
    original = next(c for c in result["checks"]["BTC"] if c.get("scenario") == "original")
    assert original["worst_window"] == "w2"
    assert (original["value"], original["total"], original["unknown"], original["status"]) == (2, 3, 0, "pass")
    cases[0]["scenarios"]["combined"]["BTC-A"] = path("A", ["100", "100.99"])
    result = metrics.evaluate(cases, RULES, "rolling")
    assert result["verdicts"] == {"BTC": "fail", "ETH": "pass"}
    stress = next(c for c in result["checks"]["BTC"] if c.get("scenario") == "combined")
    assert stress["worst_window"] == "w1"
    assert next(r for r in result["rows"] if r["base"] == "BTC" and r["scenario"] == "combined")["drop_pp"] == "2.01"
    assert metrics.evaluate(cases, dict(RULES, scenario_windows=2), "rolling")["verdicts"]["BTC"] == "pass"


def test_independent_minima_unknown_window_counts_and_mandatory_risk_limits() -> None:
    cases = rolling()
    for side in "AB":
        cases[1]["scenarios"]["original"][f"BTC-{side}"] = path(side, ["100", "100"], 2, status="skip")
    cases[0]["regimes"]["ETH"] = "down"
    result = metrics.evaluate(cases, RULES, "rolling")
    assert result["verdicts"] == {"BTC": "insufficient", "ETH": "insufficient"}
    original = next(c for c in result["checks"]["BTC"] if c.get("scenario") == "original")
    assert (original["value"], original["unknown"], original["status"]) == (2, 1, "pass")
    result = metrics.evaluate(cases, dict(RULES, passing_windows=3), "rolling")
    assert next(c for c in result["checks"]["BTC"] if c.get("scenario") == "original")["status"] == "insufficient"
    cases[0]["scenarios"]["original"]["BTC-A"] = path("A", ["100", "105"])
    cases[0]["scenarios"]["original"]["BTC-A"]["halted"] = True
    result = metrics.evaluate(cases, RULES, "rolling")
    assert result["verdicts"]["BTC"] == "fail"
    del cases[2]["scenarios"]["fees"]["BTC-B"]
    assert metrics.evaluate(cases, RULES, "rolling")["verdicts"] == {"BTC": "invalid", "ETH": "invalid"}


def test_portfolio_observes_original_candidates_only_and_resets_equity_for_each_window() -> None:
    cases = rolling()
    for day, (btc, eth) in enumerate((("101", "102"), ("99", "98"), ("102", "104")), 1):
        original = cases[day - 1]["scenarios"]["original"]
        original["BTC-A"] = path("A", ["100", btc], day)
        original["ETH-A"] = path("A", ["100", eth], day, "ETH")
    result = metrics.evaluate(cases, RULES, "rolling")["portfolio"]
    assert (result["common_days"], result["missing_days"], result["loss_days"], result["correlation"]) == (
        3,
        [],
        1,
        "1",
    )
    assert result["worst_day"] == dict(date="1970-01-02", BTC="-1", ETH="-2")
    assert result["days"][0]["BTC"]["weight_pct"] is None
    assert result["days"][2]["ETH"]["return_pct"] == "4"
    limited = metrics.evaluate(cases, dict(RULES, min_common_days=4), "rolling")["portfolio"]
    assert limited["correlation"] is None and "共同" in limited["reason"]
    single = final(["100", "105"])["portfolio"]
    assert single["correlation"] is None and "候选" in single["reason"]
    for day, window in enumerate(cases, 1):
        window["scenarios"]["original"]["ETH-A"] = path("A", ["100", "102"], day, "ETH")
    constant = metrics.evaluate(cases, RULES, "rolling")["portfolio"]
    assert constant["correlation"] is None and "恒定" in constant["reason"]
    del cases[0]["scenarios"]["original"]["ETH-A"]
    absent = metrics.evaluate(cases, RULES, "rolling")["portfolio"]
    assert absent["missing_days"] == ["1970-01-01"] and absent["correlation"] is None


def test_exact_excess_uses_wealth_difference_before_division() -> None:
    paths = {"BTC-A": path("A", ["100", "103.1"]), "BTC-B": path("B", ["100", "100.1"])}
    for arm in paths.values():
        arm["capital"] = "300"
        for point in [*arm["minutes"], arm["closing"]]:
            point["wealth"] = str(Decimal(point["wealth"]) + 200)
    window = dict(id="final", start=paths["BTC-A"]["start"], end=DAY, regimes={}, scenarios={"original": paths})
    result = metrics.evaluate([window], RULES, "final")
    assert result["rows"][0]["excess_pp"] == "1"
    assert result["verdicts"] == {"BTC": "pass"}


def test_positions_marked_at_midnight_count_as_open_even_when_exit_submitted() -> None:
    paths = {}
    for base, mark in (("BTC", "110"), ("ETH", "90")):
        a = path("A", ["100", mark], base=base)
        a["events"].pop()
        a["minutes"][-1].update(position="1", floating=a["closing"]["gross"])
        a["closing"].update(gross="0", position="1", floating=a["minutes"][-1]["floating"])
        paths[base + "-A"] = a
        paths[base + "-B"] = path("B", ["100", "104"], base=base)
    window = dict(id="final", start=paths["BTC-A"]["start"], end=DAY, regimes={}, scenarios={"original": paths})
    result = metrics.evaluate([window], RULES, "final")
    assert result["verdicts"] == {"BTC": "insufficient", "ETH": "insufficient"}
    a = result["rows"][0]["A"]
    assert (a["closed"], a["open"], a["exit_pending"], a["floating"], a["mark"]) == (1, 1, 1, "10", "110")
    (day,) = result["portfolio"]["days"]
    assert (day["BTC"]["weight_pct"], day["ETH"]["weight_pct"]) == ("55", "45")


@pytest.mark.parametrize("capital", [100, 11, 10])
def test_daily_returns_use_prior_close_within_window_and_no_double_settlement(capital: int) -> None:
    paths = {}
    for base, first, last in (("BTC", "110", "121"), ("ETH", "90", "99")):
        for arm in "AB":
            p = path(arm, ["100", first], base=base)
            p["events"].pop()
            p["minutes"][-1].update(position="1", floating=p["closing"]["gross"])
            for ts in range(DAY + MIN, 2 * DAY + 1, MIN):
                mark = last if ts == 2 * DAY else first
                if ts % (8 * 60 * MIN) == 0:
                    p["events"].append(
                        dict(
                            sequence=len(p["events"]) + 1,
                            kind="funding",
                            time=ts,
                            rate="0",
                            amount="0",
                            position="1",
                            mark=mark,
                        )
                    )
                p["minutes"].append(
                    dict(time=ts, wealth=mark, mark=mark, position="1", floating=str(Decimal(mark) - 100))
                )
            p["closing"].update(gross="0", wealth=last, position="1", floating=p["minutes"][-1]["floating"])
            p["end"] = 2 * DAY
            p["capital"] = str(capital)
            for point in [*p["minutes"], p["closing"]]:
                point["wealth"] = str(Decimal(point["wealth"]) + capital - 100)
            paths[base + "-" + arm] = p
    window = dict(id="final", start=paths["BTC-A"]["start"], end=2 * DAY, regimes={}, scenarios={"original": paths})
    result = metrics.evaluate([window], RULES, "final")
    if capital == 10:
        assert result["portfolio"]["common_days"] == 1
        assert result["portfolio"]["missing_days"] == ["1970-01-02"]
        return
    day1, day2 = result["portfolio"]["days"]
    if capital == 11:
        assert day2["ETH"]["return_pct"] == "900"
        return
    assert (day1["date"], day2["date"]) == ("1970-01-01", "1970-01-02")
    assert day2["BTC"]["return_pct"] == day2["ETH"]["return_pct"] == "10"
    assert (day2["BTC"]["pnl"], day2["ETH"]["pnl"]) == ("11", "9")
    assert result["rows"][0]["A"]["return_pct"] == "21"


def test_neighbor_improvements_never_replace_original_and_unknown_is_not_degradation() -> None:
    cases = rolling()
    variants = cases[0]["scenarios"]
    variants["volume_low"]["BTC-A"] = path("A", ["100", "107"])
    for side in "AB":
        variants["volume_high"]["BTC-" + side] = path(side, ["100", "100"], status="skip")
    result = metrics.evaluate(cases, RULES, "rolling")
    assert result["verdicts"] == {"BTC": "insufficient", "ETH": "pass"}
    rows = {r["scenario"]: r for r in result["rows"] if r["window"] == "w1" and r["base"] == "BTC"}
    assert rows["original"]["A"]["return_pct"] == "3"
    assert rows["volume_low"]["drop_pp"] == "-4"
    assert rows["volume_high"]["performance"] == "insufficient"
    assert rows["volume_high"]["signals_delta"] == -1
    assert (rows["volume_high"]["pairs_delta"], rows["volume_high"]["closed_delta"]) == (-2, -2)
    variants["volume_high"]["BTC-A"] = path("A", ["100", "100"])
    variants["volume_high"]["BTC-B"] = path("B", ["100", "100"])
    assert metrics.evaluate(cases, RULES, "rolling")["verdicts"]["BTC"] == "fail"


def test_recovery_keeps_prior_timeout_and_measures_last_unfinished_excursion() -> None:
    for trail, status, value, delta in [
        (["100", "105", "99", "105", "103"], "insufficient", 1, "-2"),
        (["100", "105", "99", "100", "101", "105", "103"], "fail", 4, "1"),
    ]:
        row = final(trail)["rows"][0]
        check = next(c for c in row["checks"] if c["metric"] == "A 恢复时长")
        assert (check["status"], check["value"], check["delta"]) == (status, value, delta)
        assert "已等待 1 分钟" in check["reason"]


def test_stress_drawdown_difference_uses_both_peaks_and_the_signed_margin() -> None:
    for original, stress, increase in [("90", "80", "10"), ("90", "100", "-10"), ("100", "80", "20")]:
        cases = rolling()
        scenarios = cases[0]["scenarios"]
        scenarios["original"]["BTC-A"] = path("A", [original, "103"])
        scenarios["fees"]["BTC-A"] = path("A", [stress, "102"])
        result = metrics.evaluate(cases, RULES, "rolling")
        row = next(r for r in result["rows"] if (r["base"], r["window"], r["scenario"]) == ("BTC", "w1", "fees"))
        assert row["drawdown_increase_pp"] == increase
        assert row["margin_pp"] == ("0" if increase == "20" else "1")


def test_final_thresholds_and_single_regime_are_independent_sample_gaps() -> None:
    assert final(["100", "105"], dict(RULES, final_min_pairs=3))["verdicts"]["BTC"] == "insufficient"
    windows = rolling()
    for window in windows:
        window["regimes"]["BTC"] = "up"
    report = metrics.evaluate(windows, RULES, "rolling")
    checks = {c["metric"]: c for c in report["checks"]["BTC"]}
    assert checks["市场环境"]["status"] == "insufficient"
    assert checks["上涨"]["value"] == 3


def test_invalid_stages_and_empty_or_multiple_holdouts_are_not_scoreable() -> None:
    windows = rolling()
    for stage, data in [("bad", windows), ("rolling", []), ("final", windows), ("final", [])]:
        with pytest.raises(Invalid):
            metrics.evaluate(data, RULES, stage)
    windows[0]["scenarios"]["original"].clear()
    with pytest.raises(Invalid):
        metrics.evaluate(windows[:1], RULES, "final")


@pytest.mark.parametrize("defect", ["start", "end", "halted"])
def test_rejects_mismatched_window_and_non_boolean_risk_state(defect: str) -> None:
    case = rolling()[0]
    if defect == "halted":
        case["scenarios"]["original"]["BTC-B"]["halted"] = 0
    else:
        case[defect] += MIN
    row = metrics.evaluate([case], RULES, "final")["rows"][0]
    assert row["verdict"] == "invalid" and "缺口" in row["reason"]


def test_zero_returns_are_not_joint_losses_and_equal_worst_days_keep_the_first() -> None:
    cases = rolling()
    for day, (btc, eth) in enumerate([("99", "100"), ("100", "99"), ("101", "101")], 1):
        for base, close in (("BTC", btc), ("ETH", eth)):
            cases[day - 1]["scenarios"]["original"][base + "-A"] = path("A", ["100", close], day, base)
    result = metrics.evaluate(cases, RULES, "rolling")["portfolio"]
    assert result["loss_days"] == 0
    assert result["worst_day"] == dict(date="1970-01-01", BTC="-1", ETH="0")
    assert result["correlation"] == "0.5"


def test_nonzero_mean_returns_and_repeating_constant_series() -> None:
    cases = rolling()
    for day, window in enumerate(cases, 1):
        window["scenarios"]["original"]["ETH-A"] = path("A", ["100", str(100 + day)], day, "ETH")
    # BTC returns 3, 1, 2 and ETH returns 1, 2, 3 both have mean 2.
    assert metrics.evaluate(cases, RULES, "rolling")["portfolio"]["correlation"] == "-0.5"

    for day, window in enumerate(cases, 1):
        for side in "AB":
            leg = path(side, ["100", "102"], day, "ETH")
            leg["capital"] = "23"
            for point in [*leg["minutes"], leg["closing"]]:
                point["wealth"] = str(Decimal(point["wealth"]) - 77)
            for paths in window["scenarios"].values():
                paths["ETH-" + side] = leg
    # Each day is exactly 2/23. Rounding an intermediate sum must never create variance.
    portfolio = metrics.evaluate(cases, RULES, "rolling")["portfolio"]
    assert portfolio["common_days"] == 3
    assert portfolio["correlation"] is None and "恒定" in portfolio["reason"]
