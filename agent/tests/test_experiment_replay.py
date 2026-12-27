"""Native order lifecycle and final-state equality beyond displayed ledger rows."""

import json
from pathlib import Path

from src.experiments.execution import compare_archives


def test_same_wealth_does_not_mask_native_lifecycle_or_risk_stop(tmp_path: Path) -> None:
    def archive(run: str, pending: str, halted: bool) -> None:
        path = tmp_path / run / "BTC-A"
        path.mkdir(parents=True, exist_ok=True)
        order = "native-" + run
        rows = [
            dict(sequence=0, ts=1000000, kind="OrderSubmitted", order=order, role="entry1"),
            dict(sequence=1, ts=2000000, kind=pending, order=order, role="entry1"),
        ]
        (path / "events.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
        (path / "terminal.json").write_text(
            json.dumps(dict(pending={order: "entry1"}, halted=halted, retry_cleanup=False))
        )

    path = dict(events=[], minutes=[], closing={}, start=0, end=5)
    run = dict(paths={"BTC-A": path}, comparisons={})

    def compare() -> dict | None:
        return compare_archives(tmp_path / "original", tmp_path / "clone", run, run)

    archive("original", "OrderPendingCancel", False)
    archive("clone", "OrderPendingCancel", False)
    assert compare() is None
    archive("clone", "OrderPendingUpdate", True)
    delta = compare()
    assert delta and delta["time"] == 2 and delta["sequence"] == 1 and delta["path_id"] == "BTC-A"
    assert delta["original"] == "OrderPendingCancel" and delta["replay"] == "OrderPendingUpdate"
    assert "native-" not in json.dumps(delta)
    archive("clone", "OrderPendingCancel", True)
    delta = compare()
    assert delta and delta["field"] == "terminal.halted" and delta["time"] == 5


def test_earliest_difference_preserves_sequence_zero_before_minute_value() -> None:
    from src.experiments.metrics import difference

    def result(kind: str, wealth: str) -> dict:
        path = dict(
            events=[],
            minutes=[dict(time=1, wealth=wealth)],
            closing={},
            lifecycle=[dict(time=1, sequence=0, kind=kind)],
            start=0,
            end=1,
        )
        return dict(paths={"BTC-A": path}, comparisons={})

    delta = difference(result("OrderSubmitted", "5"), result("OrderAccepted", "4"))
    assert delta and delta["field"] == "kind" and delta["sequence"] == 0


def test_missing_row_reports_presence_without_copying_ledger_contents() -> None:
    from src.experiments.metrics import difference

    path = dict(events=[], minutes=[dict(time=1, wealth="5")], closing={}, start=0, end=1)
    original = dict(paths={"BTC-A": path}, comparisons={})
    replay = dict(paths={"BTC-A": dict(path, minutes=[])}, comparisons={})
    assert difference(original, replay) == dict(
        path_id="BTC-A",
        time=1,
        sequence=None,
        field="row",
        original=True,
        replay=False,
    )


def test_freeze_and_closing_divergences_have_distinct_times() -> None:
    from src.experiments.metrics import difference

    path = dict(events=[], minutes=[], closing={"gross": "5"}, start=1, end=2, freeze_id="one")
    original = dict(paths={"BTC-A": path}, comparisons={})
    changed = dict(path, closing={"gross": "6"}, freeze_id="two")
    replay = dict(paths={"BTC-A": changed}, comparisons={})
    assert difference(original, replay) == dict(
        path_id="BTC-A", time=1, sequence=None, field="freeze_id", original="one", replay="two"
    )
    changed["freeze_id"] = "one"
    assert difference(original, replay) == dict(
        path_id="BTC-A", time=2, sequence=None, field="closing.gross", original="5", replay="6"
    )
