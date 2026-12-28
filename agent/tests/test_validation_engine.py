"""Only predeclared neighbors and strictly adverse cost scenarios may run."""

import pytest

from src.experiments.v2_template import DEFAULTS
from src.validations.engine import scenarios

CRITERIA = dict(parameter="volume", low="1.8", high="2.2", maker_bps="1", taker_bps="1", slippage_bps="2")


def test_neighbors_and_basis_points_keep_the_approved_strategy() -> None:
    assert scenarios(DEFAULTS, CRITERIA) == {
        "original": DEFAULTS,
        "volume_low": dict(DEFAULTS, volume="1.8"),
        "volume_high": dict(DEFAULTS, volume="2.2"),
        "fees": dict(DEFAULTS, maker="0.00024", taker="0.0005"),
        "slippage": dict(DEFAULTS, impact="0.0002"),
        "combined": dict(DEFAULTS, impact="0.0002", maker="0.00024", taker="0.0005"),
    }
    assert DEFAULTS["impact"] == "0"


@pytest.mark.parametrize("patch", [{"low": "2"}, {"high": "2"}, {"slippage_bps": "0"}, {"parameter": "parts"}])
def test_unapproved_or_ineffective_changes_are_rejected(patch: dict) -> None:
    with pytest.raises(ValueError):
        scenarios(DEFAULTS, CRITERIA | patch)
