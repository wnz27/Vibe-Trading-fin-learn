"""Only consistent v1 evidence may be read from the handoff."""

import json
from datetime import timedelta

import pytest

from src.nautilus_daily.contract import Invalid, read_binding, read_day
from src.nautilus_daily.exporter import publish
from .test_nautilus_daily import FIRST, SERIES, replay as replay, write


@pytest.mark.parametrize(
    "change",
    [
        {"win_rate": "0.5"},  # The second day has exactly one closed trade.
        {"engine_version": "2..."},
        {"published_at": "2025-04-10T05:00:01+00:99"},
    ],
)
def test_inconsistent_summary_is_rejected(replay, change):
    root, run = replay
    day = FIRST + timedelta(days=1)
    path = publish(root, SERIES, day, run=run)
    write(path, dict(json.loads(path.read_bytes()), **change))
    with pytest.raises(Invalid):
        read_day(root, read_binding(root, SERIES), day)


def test_impossible_gap_date_at_month_boundary_is_rejected(replay):
    root, run = replay
    day = FIRST.replace(day=30)
    path = publish(root, SERIES, day, run=run)
    data = json.loads(path.read_bytes())
    write(path, dict(data, gap_start="2025-04-31T01:00:00+00:00"))
    with pytest.raises(Invalid, match="缺口时间"):
        read_day(root, read_binding(root, SERIES), day)
