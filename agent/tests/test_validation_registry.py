"""The shared study library grants whole sets of UTC score windows atomically."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from src.nautilus_daily.contract import Invalid
from src.nautilus_daily.okx import DAY
from src.validations.registry import Registry


def request(
    key: str, day: int, *, stage: str = "final", bases: tuple[str, ...] = ("BTC", "ETH"), days: int = 120
) -> dict:
    return dict(
        project_id=key,
        run_id="run_" + key,
        stage=stage,
        fingerprint=key,
        roster=list(bases),
        windows=[dict(id=key, start=day * DAY, end=(day + days) * DAY)],
    )


@pytest.mark.parametrize("shift,stage", [(1, "final"), (119, "final"), (119, "rolling")])
def test_overlapping_batches_never_partially_claim_or_read(tmp_path: Path, shift: int, stage: str) -> None:
    def claim(batch):
        try:
            return Registry(tmp_path).reserve(batch)
        except Invalid as exc:
            assert "冲突" in str(exc)
            return None

    batches = [request("one", 500), request("two", 500 + shift, stage=stage)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, batches))
    assert results.count(None) == 1
    winner = 1 - results.index(None)
    entry = results[winner]
    registry = Registry(tmp_path)
    assert registry.lookup(entry["run_id"]) == entry
    assert registry.lookup(batches[1 - winner]["run_id"]) is None
    assert not entry["access"]
    with pytest.raises(Invalid):
        registry.reserve(dict(batches[winner], roster=["BTC"]))
    assert registry.lookup(entry["run_id"]) == entry


def test_adjacent_requires_prior_open_and_history_not_reusable(tmp_path: Path) -> None:
    registry = Registry(tmp_path)
    first = request("old", 500)
    next_batch = request("new", 620)
    registry.reserve(first)
    registry.reserve(next_batch)
    with pytest.raises(Invalid, match="预热"):
        registry.open_window(next_batch, "new")
    registry.open_window(first, "old")
    access = registry.open_window(next_batch, "new")
    assert access["window"] == "new"
    with pytest.raises(Invalid):
        registry.open_window(next_batch, "new")
    with pytest.raises(Invalid, match="冲突"):
        registry.reserve(request("earlier", 410, days=1))


def test_legacy_reservation_requires_receipt_and_actual_interval(tmp_path: Path) -> None:
    import json

    registry = Registry(tmp_path)
    start = 100 * DAY * 1_000_000
    (tmp_path / f"oos-{start}.lock").write_text("old")
    with pytest.raises(Invalid, match="旧"):
        registry.reserve(request("unproven", 900))
    (tmp_path / "old").mkdir()
    (tmp_path / "old/run.json").write_text(
        json.dumps(
            dict(
                run_id="old",
                start=start,
                split=start + 335 * DAY * 1_000_000,
                end=start + 455 * DAY * 1_000_000,
            )
        )
    )
    with pytest.raises(Invalid, match="冲突"):
        registry.reserve(request("shared", 554))
    registry.reserve(request("free", 555))
