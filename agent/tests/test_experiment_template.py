"""Approval and isolated execution share the same typed parameter contract."""

import pytest

from src.experiments.v2_template import DEFAULTS, validate


@pytest.mark.parametrize(
    "changes",
    [
        {"parts": True},
        {"parts": 0},
        {"parts": 101},
        {"parts": 3},
        {"latency_ms": 0},
        {"latency_ms": 60000},
        {"capital": "0"},
        {"capital": "10000000000"},
        {"capital": "0.00000001"},
        {"budget": "0"},
        {"budget": "1.000000001"},
        {"body": "1.01"},
        {"take": "1"},
        {"take": "0"},
        {"impact": "1"},
        {"maker": "-0.01"},
        {"maker": "1.01"},
        {"taker": 0.5},
        {"volume": "NaN"},
        {"participation": "0"},
        {"other": "1"},
    ],
)
def test_invalid_approval_parameters(changes: dict) -> None:
    with pytest.raises(ValueError):
        validate(DEFAULTS | changes)


def test_approval_bounds_include_free_execution_and_exact_parts() -> None:
    validate(dict(DEFAULTS, parts=1, latency_ms=1, maker="0", taker="0", impact="0", body="1"))
    validate(dict(DEFAULTS, parts=100, latency_ms=59999, capital="0.000001", participation="1", impact="0.99999999"))
    validate(dict(DEFAULTS, capital="9999999999", maker="1", taker="1", take="0.99999999"))
