"""Receipt boundary checks with otherwise balanced P3 ledgers."""

from decimal import Decimal

import pytest

from src.experiments.metrics import verify

from .test_experiment_metrics import CONFIRM, END, MINUTE, SIGNAL, _flat, _path


def _ordered(path: dict) -> dict:
    for i, event in enumerate(path["events"], 1):
        event["sequence"] = i
    return path


def test_receipt_shape_and_exact_decimal_bounds() -> None:
    path = _flat("B", "none")
    verify(dict(path, run_id="r1", freeze_id="f1", path_id="BTC-B"))
    for changes in (
        dict(arm="C"),
        dict(instrument="other"),
        dict(events=()),
        dict(end=float(END)),
        dict(start=END, minutes=[]),
        dict(start=path["start"] + 1),
        dict(budget="0"),
        dict(capital="0"),
        dict(capital="5e4"),
    ):
        with pytest.raises(ValueError):
            verify(path | changes)
    for row in path["minutes"]:
        row["wealth"] = "0.5"
    path["closing"]["wealth"] = "0.5"
    verify(path | dict(capital="0.5", budget="0.5"))


def test_minute_times_and_marks_are_validated_even_without_fills() -> None:
    for changes in [dict(time=CONFIRM + 1), dict(mark="0"), dict(note="private")]:
        path = _flat("A", "none")
        path["minutes"][0].update(changes)
        with pytest.raises(ValueError, match="分钟字段"):
            verify(path)
    path = _flat("A", "none")
    path["minutes"][0]["mark"] = "0.01"
    verify(path)
    path["events"].append(dict(kind="rate", time=path["start"], sequence=1, rate="0", available_at=CONFIRM))
    with pytest.raises(ValueError):
        verify(path)


def test_first_visible_rate_and_zero_atr_at_signal_are_allowed() -> None:
    path = _path("B")
    path["events"][0].update(
        anchor=CONFIRM - MINUTE, filter_visible_at=CONFIRM, filter_rate="0", reason="approved", atr="0", price="0.1"
    )
    verify(path)


@pytest.mark.parametrize(
    "index,changes",
    [
        (0, dict(sequence=True)),
        (0, dict(time=float(CONFIRM))),
        (0, dict(price="0")),
        (0, dict(atr="-0.1")),
        (1, dict(bid="0")),
        (1, dict(bid="101")),
        (1, dict(ask="99")),
        (2, dict(budget="0")),
        (3, dict(quantity="0")),
        (3, dict(price="0")),
        (3, dict(tier=2)),
        (4, dict(order_id="o1")),
        (9, dict(price="0")),
        (9, dict(quantity="0")),
        (9, dict(fee="-1")),
        (9, dict(quantity="11")),
        (-1, dict(time=END - 1)),
        (-1, dict(mark="101")),
    ],
)
def test_invalid_event_blocks_publication(index: int, changes: dict) -> None:
    path = _path("A")
    path["events"][index].update(changes)
    with pytest.raises(ValueError):
        verify(path)


@pytest.mark.parametrize("source", [0, 1, 2, 3])
def test_repeated_decision_is_not_idempotent_like_a_fill_notification(source: int) -> None:
    path = _path("B")
    events = path["events"]
    events.insert(source + 1, events[source].copy())
    with pytest.raises(ValueError):
        verify(_ordered(path))


def test_a_signal_cannot_be_both_skipped_and_submitted() -> None:
    skipped = _flat("B", "skip")
    skip = skipped["events"][-1]
    extra = dict(skip, time=CONFIRM + 500)
    for path in (_flat("B", "skip"), _flat("B", "pending")):
        path["events"].append(extra.copy())
        with pytest.raises(ValueError):
            verify(_ordered(path))


def test_tiny_order_and_zero_fee_fill_are_valid() -> None:
    path = _flat("B", "pending")
    path["events"][1].update(bid="0.1", ask="0.2")
    path["events"][2].update(unused="3029.9")
    path["events"][3].update(quantity="0.5", price="0.2")
    verify(path)
    path = _path("B")
    for event in path["events"][5:7]:
        event["fee"] = "0"
    for point in path["minutes"][2:]:
        point["wealth"] = str(Decimal(point["wealth"]) + Decimal("1.212"))
    path["closing"]["wealth"] = path["minutes"][-1]["wealth"]
    verify(path)


@pytest.mark.parametrize("key", ["gross", "floating", "position"])
def test_each_closing_balance_is_reconciled(key: str) -> None:
    path = _path("A")
    path["closing"][key] = "1"
    with pytest.raises(ValueError):
        verify(path)


def test_exit_update_after_partial_fill_uses_total_quantity() -> None:
    path = _path("B")
    events = path["events"]
    order = dict(time=END, signal_id=SIGNAL, order_id="o2", leg="exit")
    events.extend(
        [
            dict(order, kind="submit", quantity="30"),
            dict(
                order,
                kind="fill",
                trade_id="t3",
                role="maker",
                price="100",
                quantity="0.5",
                before="30",
                after="29.5",
                fee="0",
                gross="-0.5",
            ),
            dict(order, kind="update", quantity="10"),
            dict(order, kind="cancel", quantity="9.5"),
        ]
    )
    for item in (path["minutes"][-1], path["closing"]):
        item.update(position="29.5", floating="-29.5")
    path["closing"]["gross"] = "-0.5"
    verify(_ordered(path))
    events.append(dict(order, kind="update", quantity="20"))
    with pytest.raises(ValueError):
        verify(_ordered(path))
    events.pop()
    events.pop()
    events[-1]["quantity"] = "0.5"
    verify(path)
    events[-1]["quantity"] = "0.4"
    with pytest.raises(ValueError):
        verify(path)
    events[-1].update(order_id="o1", leg="entry", quantity="30")
    with pytest.raises(ValueError):
        verify(path)


@pytest.mark.parametrize("fault", ["future_anchor", "orphan_plan", "arrive_after_cancel"])
def test_noncausal_decisions_are_rejected(fault: str) -> None:
    path = _flat("B", "pending")
    events = path["events"]
    if fault == "future_anchor":
        events[0]["anchor"] = END
    elif fault == "orphan_plan":
        events[-1] = dict(kind="skip", signal_id=SIGNAL, time=CONFIRM + 500, reason="busy")
    else:
        events.append(dict(kind="cancel", signal_id=SIGNAL, order_id="o1", time=CONFIRM + 600, quantity="30"))
        events.append(dict(kind="arrive", signal_id=SIGNAL, order_id="o1", time=CONFIRM + 700))
    with pytest.raises(ValueError):
        verify(_ordered(path))


def test_zero_capital_is_invalid_even_when_flat_wealth_is_zero() -> None:
    path = _flat("A", "none")
    path["capital"] = path["closing"]["wealth"] = "0"
    for point in path["minutes"]:
        point["wealth"] = "0"
    with pytest.raises(ValueError):
        verify(path)


def test_unexpected_decimal_field_is_not_a_public_event_attribute() -> None:
    path = _path("A")
    path["events"][0]["account"] = "123"
    with pytest.raises(ValueError):
        verify(path)


@pytest.mark.parametrize("field,value", [("price", "0"), ("quantity", "0")])
def test_nonpositive_orders_do_not_count_even_when_budget_balances(field: str, value: str) -> None:
    path = _flat("B", "pending")
    path["events"][2]["unused"] = path["budget"]
    path["events"][3][field] = value
    with pytest.raises(ValueError):
        verify(path)


def test_reusing_an_order_id_for_a_different_tier_is_invalid() -> None:
    path = _flat("A", "pending")
    path["events"][4]["order_id"] = "o1"
    with pytest.raises(ValueError):
        verify(path)


@pytest.mark.parametrize("field,value", [("quantity", "0"), ("price", "0"), ("fee", "-0.01")])
def test_bad_fill_is_identified_before_wealth_reconciliation(field: str, value: str) -> None:
    path = _path("B")
    path["events"][6][field] = value
    with pytest.raises(ValueError, match="成交数量、价格或费用"):
        verify(path)


def test_fill_prices_below_one_are_valid() -> None:
    path = _path("B")
    for fill in path["events"][5:7]:
        fill["price"] = "0.5"
    for point in path["minutes"][2:]:
        point.update(floating="2985", wealth="52983.488" if point["time"] == END else "52983.788")
    path["closing"].update(floating="2985", wealth="52983.488")
    verify(path)
