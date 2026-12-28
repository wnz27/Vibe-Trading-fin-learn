"""Check proposed conditions before any sealed input or registration is needed."""

import pytest

from src.experiments.v2_template import DEFAULTS
from src.nautilus_daily.okx import DAY
from src.validations.planning import issues

from .validation_acceptance import CRITERIA
from .validation_market import start


def blockers(**changes: object) -> list[str]:
    source = dict(development_end="2026-01-02", parameters=DEFAULTS)
    windows = [dict(start=start(i), end=start(i) + DAY) for i in range(1, 5)]
    return issues(CRITERIA | changes, windows[:3], windows[3], source, "2026-01-03")


@pytest.mark.parametrize("day", ["20260103", "2026-W01-6", "2026-02-30", None])
def test_cutoff_has_a_single_chronological_representation(day: str | None) -> None:
    assert "截止日无效" in str(blockers(development_end=day))


def test_required_coverage_must_leave_room_for_two_distinct_regimes() -> None:
    assert "环境" in str(blockers(regimes=dict(up=3, down=0, flat=0)))
    assert not blockers(regimes=dict(up=2, down=0, flat=0))
    assert not blockers(regimes=dict(up=0, down=0, flat=0))


@pytest.mark.parametrize(
    "change, reason",
    [
        (dict(development_end="2026-01-02"), "已用样本"),
        (dict(min_pairs=True), "min_pairs"),
        (dict(min_pairs=0), "min_pairs"),
        (dict(min_pairs=100_000_001), "min_pairs"),
        (dict(low=1.8), "low"),
        (dict(min_return_pct="NaN"), "min_return_pct"),
        (dict(basis="  "), "依据"),
        (dict(recovery_required=1), "必需或观察"),
        (dict(passing_windows=4), "总窗数"),
        (dict(scenario_windows=4), "总窗数"),
        (dict(regimes=dict(up=0, down=0)), "环境"),
        (dict(regimes=dict(up=2, down=1, flat=1)), "环境"),
        (dict(regimes=dict(up=-1, down=1, flat=1)), "环境"),
        (dict(regimes=dict(up=False, down=1, flat=1)), "环境"),
        (dict(observation_days=90), "观察期"),
        (dict(regime_pct="0"), "观察期"),
        (dict(max_drawdown_pct="100.1"), "风险"),
        (dict(max_drawdown_pct="-0.1"), "风险"),
        (dict(max_drawdown_increase_pp="-0.1"), "风险"),
        (dict(max_drop_pp="-0.1"), "风险"),
        (dict(cutoff_minutes=1440), "预检时间"),
        (dict(slippage_bps="0"), "基点"),
    ],
)
def test_invalid_conditions_name_the_blocker(change: dict, reason: str) -> None:
    assert reason in str(blockers(**change))


def test_inclusive_policy_limits_and_strict_preflight_boundary() -> None:
    assert not blockers(observation_days=89, cutoff_minutes=1439, max_drawdown_pct="100", min_pairs=100_000_000)
    assert not blockers(observation_days=1, max_drawdown_pct="0", max_drop_pp="0", max_drawdown_increase_pp="0")


def test_adjacent_windows_can_start_the_day_after_tuning_but_may_not_overlap() -> None:
    first = start(1)
    source = dict(development_end="2026-01-02", parameters=DEFAULTS)
    rules = dict(
        CRITERIA,
        development_end="2026-04-02",
        regime_pct="0.5",
        scenario_windows=2,
        regimes=dict(up=1, down=1, flat=0),
    )

    def window(i: int) -> dict:
        return dict(start=first + i * DAY, end=first + (i + 1) * DAY)

    def review(day: int, holdout: int) -> list[str]:
        return issues(rules, [window(day), window(1)], window(holdout), source, source["development_end"])

    assert not review(0, 2)
    assert "第 1 窗" in str(review(-1, 2))
    assert "第 2 窗" in str(review(1, 2))
    assert "最终留出" in str(review(0, 1))
