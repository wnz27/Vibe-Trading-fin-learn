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
