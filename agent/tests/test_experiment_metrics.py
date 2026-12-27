"""Public P3 report, ledger and reproduction gates. All inputs synthetic."""

from decimal import Decimal

import pytest

from src.experiments.metrics import compare

SYMBOL = "BTC-USDT-SWAP.OKX"
MINUTE = 60_000
CONFIRM = 5 * 60 * MINUTE
END = 8 * 60 * MINUTE
SIGNAL = f"{SYMBOL}:long:{CONFIRM}"


def _path(arm: str) -> dict:
    events: list[dict] = []

    def emit(kind, when, **values):
        events.append(
            dict(
                sequence=len(events) + 1,
                time=when,
                kind=kind,
                signal_id=SIGNAL,
                **values,
            )
        )

    passive = arm == "A"
    emit("signal", CONFIRM, direction="long", price="100", atr="6.6")
    emit("quote", CONFIRM + 500, bid="100", ask="101")
    emit(
        "plan",
        CONFIRM + 500,
        tiers=3 if passive else 1,
        budget="3030",
        unused="60" if passive else "0",
    )
    for i, price in enumerate(["100", "99", "98"] if passive else ["101"], 1):
        emit(
            "submit",
            CONFIRM + 500,
            order_id=f"o{i}",
            leg="entry",
            tier=i,
            quantity="10" if passive else "30",
            price=price,
        )
    for i in (1, 2, 3) if passive else (1,):
        emit("arrive", CONFIRM + 700, order_id=f"o{i}")
    trades = (
        [
            (1, "100", "4", "0", "4", "0.056"),
            (1, "100", "6", "4", "10", "0.084"),
            (2, "99", "6", "10", "16", "0.08316"),
        ]
        if passive
        else [
            (1, "101", "12", "0", "12", "0.4848"),
            (1, "101", "18", "12", "30", "0.7272"),
        ]
    )
    for index, (i, price, quantity, before, after, fee) in enumerate(trades):
        emit(
            "fill",
            CONFIRM + 2 * MINUTE,
            order_id=f"o{i}",
            leg="entry",
            tier=i,
            trade_id=f"t{index + 1}",
            role="maker" if passive else "taker",
            price=price,
            quantity=quantity,
            before=before,
            after=after,
            fee=fee,
            gross="0",
        )
    if passive:
        emit("cancel", CONFIRM + 120 * MINUTE + 500, order_id="o2", quantity="4")
        emit("cancel", CONFIRM + 120 * MINUTE + 500, order_id="o3", quantity="10")
    position, funding, floating, marked, closing = (
        ("16", "-0.16", "6", "50005.77684", "50005.61684")
        if passive
        else ("30", "-0.30", "-30", "49968.788", "49968.488")
    )
    events.append(
        dict(
            sequence=len(events) + 1,
            kind="funding",
            time=END,
            position=position,
            rate="0.0001",
            mark="100",
            amount=funding,
        )
    )
    minutes = []
    for t in range(CONFIRM, END + 1, MINUTE):
        filled = t >= CONFIRM + 2 * MINUTE
        minutes.append(
            dict(
                time=t,
                mark="100",
                position=position if filled else "0",
                floating=floating if filled else "0",
                wealth=closing if t == END else marked if filled else "50000",
            )
        )
    return dict(
        instrument=SYMBOL,
        arm=arm,
        start=CONFIRM - MINUTE,
        end=END,
        capital="50000",
        budget="3030",
        received={k: "0" * 64 for k in ("trade", "mark", "warmup", "book", "funding")},
        events=events,
        minutes=minutes,
        closing=dict(
            wealth=closing,
            gross="0",
            floating=floating,
            position=position,
            difference="0",
        ),
    )


def test_cheaper_but_less_complete_does_not_support_hypothesis() -> None:
    report = compare(_path("A"), _path("B"))
    assert report["verdict"] == "本批样本不支持"
    assert report["included"] == [SIGNAL] and not report["excluded"]
    a, b, delta = (report["paired"][name] for name in ("A", "B", "delta"))
    assert (a["filled_orders"], a["submitted"], a["fills"]) == (2, 3, 3)
    assert (a["tier1_fills"], a["tier1_filled_orders"], a["tier2_quantity"]) == (
        2,
        1,
        "6",
    )
    assert (a["tier2_canceled_quantity"], a["tier3_canceled_quantity"]) == ("4", "10")
    assert (a["full"], a["partial"], a["unfilled"], a["unfilled_quantity"]) == (1, 1, 1, "14")
    assert a["vwap"] == "99.625" and delta["submitted"] == 2
    assert report["whole"]["A"]["downgraded"] == report["whole"]["B"]["downgraded"] == 0
    assert (a["quantity"], a["planned"], a["canceled_quantity"]) == ("16", "30", "14")
    assert (a["maker"], a["taker"], a["notional"], a["fee_per_10000"]) == (
        "0.22316",
        "0",
        "1594",
        "1.4",
    )
    assert (b["filled_orders"], b["submitted"], b["fills"]) == (1, 1, 2)
    assert (b["maker"], b["taker"], b["notional"], b["fee_per_10000"]) == (
        "0",
        "1.212",
        "3030",
        "4",
    )
    assert (delta["quantity"], delta["fee_per_10000"]) == ("-14", "-2.6")
    assert round(Decimal(delta["completion"]), 2) == Decimal("-46.67")
    assert "funding" not in a
    for arm, expected in (
        ("A", ("-0.16", "6", "5.61684", "0")),
        ("B", ("-0.3", "-30", "-31.512", "0")),
    ):
        assert (
            tuple(report["whole"][arm][key] for key in ("funding", "floating", "wealth_delta", "difference"))
            == expected
        )
    assert [(e["arm"], e["reason"]) for e in report["anomalies"]] == [("A", "部分成交后撤余")]


def _flat(arm: str, status: str) -> dict:
    path = _path(arm)
    path["minutes"] = [dict(m, wealth="50000", position="0", floating="0") for m in path["minutes"]]
    path["closing"].update(wealth="50000", position="0", floating="0")
    events = path["events"]
    if status == "none":
        path["events"] = []
    elif status == "skip":
        path["events"] = [
            events[0],
            dict(kind="skip", reason="busy", sequence=2, signal_id=SIGNAL, time=CONFIRM),
        ]
    else:
        submitted = [e for e in events if e["kind"] == "submit"]
        if status == "downgrade":
            submitted = submitted[:1]
            events[2].update(tiers=1, reason="contract_limits", unused="2030")
        path["events"] = events[:3] + submitted
        if status != "pending":
            for e in submitted:
                path["events"].append(
                    dict(
                        sequence=len(path["events"]) + 1,
                        time=CONFIRM + 700,
                        kind="reject",
                        signal_id=SIGNAL,
                        order_id=e["order_id"],
                        reason="venue_rejection",
                    )
                )
    return path


def test_rejections_stay_in_denominators_but_no_submission_has_no_rate() -> None:
    empty = compare(_flat("A", "none"), _flat("B", "none"))
    assert empty["verdict"] == "证据不足"
    assert empty["whole"]["A"]["fill_rate"] is None
    rejected = compare(_flat("A", "reject"), _flat("B", "reject"))
    assert rejected["verdict"] == "证据不足" and rejected["included"] == [SIGNAL]
    row = rejected["paired"]["A"]
    assert (row["fill_rate"], row["completion"], row["planned"], row["rejected"]) == (
        "0",
        "0",
        "30",
        3,
    )
    assert row["fee_per_10000"] is None
    assert {e["reason"] for e in rejected["anomalies"]} == {"拒单"}
    assert compare(_flat("A", "reject"), _path("B"))["verdict"] == "本批样本不支持"


def test_exclusions_stay_visible_in_whole_path() -> None:
    for status, key, amount in (
        ("downgrade", "downgraded", 1),
        ("pending", "pending", 3),
        ("skip", "skipped", 1),
    ):
        report = compare(_flat("A", status), _path("B"))
        assert report["verdict"] == "证据不足" and report["included"] == []
        assert report["excluded"][0]["signal_id"] == SIGNAL and report["excluded"][0]["reasons"]
        assert report["whole"]["A"][key] == amount
        if status == "pending":
            assert report["whole"]["A"]["pending_quantity"] == "30"
        assert report["paired"]["B"]["submitted"] == 0
        assert report["whole"]["B"]["submitted"] == 1
    (anomaly,) = report["anomalies"]
    assert anomaly["arm"] == "A" and anomaly["reason"] == "同信号单侧跳过"
    assert (anomaly["first_time"], anomaly["first_sequence"]) == (CONFIRM, 2)


def test_only_passive_entry_taking_liquidity_is_unexpected() -> None:
    a = _path("A")
    next(e for e in a["events"] if e["kind"] == "fill")["role"] = "taker"
    report = compare(a, _path("B"))
    assert [(e["arm"], e["reason"]) for e in report["anomalies"]] == [
        ("A", "挂单意外吃单"),
        ("A", "部分成交后撤余"),
    ]
    assert report["whole"]["A"]["maker"] == "0.16716"
    assert report["whole"]["A"]["taker"] == "0.056"


def test_equal_wealth_does_not_hide_order_link_or_time_changes() -> None:
    from copy import deepcopy
    from src.experiments.metrics import difference

    original = dict(
        paths={"BTC-A": dict(_path("A"), run_id="original")},
        comparisons={"BTC": {"included": [SIGNAL]}},
    )
    other = deepcopy(original)
    path = other["paths"]["BTC-A"]
    path["run_id"] = "new"
    for event in path["events"]:
        for key in ("order_id", "trade_id"):
            if key in event:
                event[key] = "other-" + event[key]
    assert difference(original, other) is None
    fills = [e for e in path["events"] if e["kind"] == "fill"]
    fills[1]["order_id"] = fills[2]["order_id"]
    delta = difference(original, other)
    assert delta and delta["field"] == "order_id"
    fills[0]["time"] -= 1
    assert difference(original, other) == dict(
        path_id="BTC-A",
        time=CONFIRM + 2 * MINUTE,
        sequence=10,
        field="time",
        original=CONFIRM + 2 * MINUTE,
        replay=CONFIRM + 2 * MINUTE - 1,
    )
    path["minutes"][0]["wealth"] = "49999"
    delta = difference(original, other)
    assert delta and (delta["time"], delta["field"], delta["original"]) == (
        CONFIRM,
        "wealth",
        "50000",
    )
    delta = difference(original, dict(original, comparisons={"BTC": {"included": []}}))
    assert delta and delta["field"].startswith("included")


def test_verify_rejects_private_or_broken_ledgers_and_disagreed_candidates() -> None:
    from src.experiments.metrics import verify

    a = _path("A")
    verify(a)
    a["minutes"][0]["wealth"] = "49999.99"
    with pytest.raises(ValueError, match="0.01"):
        verify(a)
    a = _path("A")
    a["closing"]["wealth"] = "50005.39368"
    with pytest.raises(ValueError, match="0.22316"):
        verify(a)
    for corrupt in (
        lambda a: a.update(user="alice"),
        lambda a: a["events"][0].update(directory="local"),
        lambda a: a["events"].pop(1),
        lambda a: a["events"][1].pop("ask"),
        lambda a: a["events"][2].update(reason="private"),
        lambda a: a["events"][0].update(filter_visible_at=END),
        lambda a: a["minutes"].pop(3),
        lambda a: a["minutes"][-1].update(mark=None),
        lambda a: a["events"][-1].update(amount="0.16"),
        lambda a: a["events"][10].update(order_id="o3"),
        lambda a: a["events"][9].pop("trade_id"),
        lambda a: a["events"][9].update(role="unknown"),
        lambda a: a["events"][9].update(before="1"),
        lambda a: a["events"][9].update(fee="0"),
        lambda a: a["events"][9].update(fee="NaN"),
        lambda a: a["received"].pop("mark"),
    ):
        bad = _path("A")
        corrupt(bad)
        with pytest.raises(ValueError):
            verify(bad)
    with pytest.raises(ValueError):
        compare(_path("A"), _flat("B", "none"))
    with pytest.raises(ValueError):
        compare(_path("A"), dict(_path("B"), budget="3900"))
    b = _path("B")
    b["received"]["mark"] = "a" * 64
    with pytest.raises(ValueError):
        compare(_path("A"), b)


def test_fill_notifications_deduplicate_and_conflicts_block_publication() -> None:
    a = _path("A")
    events = a["events"]
    events.insert(10, events[9].copy())
    for i, event in enumerate(events, 1):
        event["sequence"] = i
    assert compare(a, _path("B"))["whole"]["A"]["fills"] == 3
    events[10]["quantity"] = "7"
    with pytest.raises(ValueError):
        compare(a, _path("B"))


@pytest.mark.parametrize("side", ["long", "short"])
def test_both_arms_complete_hold_across_midnight_then_exit(side: str) -> None:
    # Each side holds 30 units at the UTC boundary, closes at 100 and pays 1.2.
    # A enters at 99 VWAP, B at 101. Moving cash to reserves has no P&L.
    expected = {
        ("A", "long"): ("30", "50029.5842", "50029.2842", "50028.0842"),
        ("B", "long"): ("-30", "49968.788", "49968.488", "49967.288"),
        ("A", "short"): ("-30", "49969.5842", "49969.8842", "49968.6842"),
        ("B", "short"): ("30", "50028.788", "50029.088", "50027.888"),
    }
    midnight = 24 * 60 * MINUTE
    paths = []
    for arm in ("A", "B"):
        gross, held, settled, closing = expected[arm, side]
        position, funding = ("30", "-0.3") if side == "long" else ("-30", "0.3")
        path = _path(arm)
        events = [e for e in path["events"] if e["kind"] not in ("cancel", "funding")]
        sid = f"{SYMBOL}:{side}:{CONFIRM + 2 * END}"
        events[0]["direction"] = side
        for event in events:
            event.update(signal_id=sid, time=event["time"] + 2 * END)
        if arm == "A":
            for i, (e, fee) in enumerate(zip(events[-3:], ("0.14", "0.1386", "0.1372"))):
                e.update(
                    order_id=f"o{i + 1}",
                    tier=i + 1,
                    quantity="10",
                    price=str(100 - i),
                    before=str(i * 10),
                    after=str((i + 1) * 10),
                    fee=fee,
                )
        if side == "short":
            for e in events:
                if e["kind"] == "fill":
                    e.update(before=str(-int(e["before"])), after=str(-int(e["after"])))
        events.extend(
            [
                dict(
                    kind="funding",
                    time=midnight,
                    position=position,
                    mark="100",
                    amount=funding,
                    rate="0.0001",
                ),
                dict(kind="transfer", time=midnight, amount="500", reason="withdraw"),
                dict(
                    kind="submit",
                    time=midnight + 1,
                    signal_id=sid,
                    leg="exit",
                    order_id="o4",
                    quantity="30",
                ),
                dict(
                    kind="fill",
                    time=midnight + MINUTE,
                    signal_id=sid,
                    leg="exit",
                    order_id="o4",
                    trade_id="t4",
                    role="taker",
                    quantity="30",
                    price="100",
                    before=position,
                    after="0",
                    fee="1.2",
                    gross=gross,
                ),
            ]
        )
        for i, event in enumerate(events, 1):
            event["sequence"] = i
        for row in path["minutes"]:
            row["time"] += 2 * END
            if row["position"] != "0":
                row.update(
                    position=position,
                    wealth=settled if row["time"] == midnight else held,
                    floating=gross,
                )
        path["minutes"].append(
            dict(
                time=midnight + MINUTE,
                mark="100",
                position="0",
                wealth=closing,
                floating="0",
            )
        )
        path.update(events=events, start=path["start"] + 2 * END, end=midnight + MINUTE)
        path["closing"].update(position="0", floating="0", gross=gross, wealth=closing)
        paths.append(path)
    report = compare(*paths)
    assert report["verdict"] == "本批配对样本支持"
    assert report["paired"]["A"]["unused_budget"] == "60"
    assert Decimal(report["paired"]["A"]["rounding_quantity"]) > 0
    assert report["paired"]["B"]["rounding_quantity"] == "0"
    for arm in ("A", "B"):
        whole = report["whole"][arm]
        assert (whole["funding"], whole["exit_taker"], whole["difference"]) == (
            funding,
            "1.2",
            "0",
        )
        assert "exit_taker" not in report["paired"][arm]
    # Keep reported wealth and funding flat while hiding a required settlement.
    from src.experiments.metrics import verify

    for event in path["events"]:
        if event["kind"] == "funding":
            event.update(kind="rate", available_at=midnight + 1)
            for key in ("position", "mark", "amount"):
                del event[key]
    path["minutes"][-2]["wealth"] = held
    path["minutes"][-1]["wealth"] = path["closing"]["wealth"] = str(Decimal(held) - Decimal("1.2"))
    with pytest.raises(ValueError, match="资金费"):
        verify(path)


@pytest.mark.parametrize("fault", ["plan_after_submit", "missing_arrival", "partial_minute", "wrong_average"])
def test_matching_rejects_impossible_entry_even_if_minute_wealth_balances(fault: str) -> None:
    path = _path("B")
    events = path["events"]
    if fault == "plan_after_submit":
        events[2], events[3] = events[3], events[2]
    elif fault == "missing_arrival":
        events[:] = [e for e in events if e["kind"] != "arrive"]
    elif fault == "partial_minute":
        events[-3]["time"] -= 1
    else:
        events[-3]["average"] = "99"
        events[-2]["average"] = "101"
    for i, event in enumerate(events, 1):
        event["sequence"] = i
    with pytest.raises(ValueError):
        compare(_path("A"), path)


def test_funding_is_due_before_exit_at_same_settlement_instant() -> None:
    path = _path("B")
    events = path["events"]
    # Complete exit exactly at the right endpoint. Wealth balances only if the debit is omitted.
    events.pop()
    events.append(
        dict(
            sequence=len(events) + 1,
            kind="submit",
            time=END - 2 * MINUTE,
            signal_id=SIGNAL,
            order_id="o2",
            leg="exit",
            quantity="30",
        )
    )
    events.append(
        dict(
            sequence=len(events) + 1,
            kind="fill",
            time=END,
            signal_id=SIGNAL,
            order_id="o2",
            trade_id="t3",
            leg="exit",
            role="taker",
            quantity="30",
            price="100",
            before="30",
            after="0",
            fee="1.2",
            gross="-30",
        )
    )
    path["closing"].update(gross="-30", wealth="49967.588", position="0", floating="0")
    path["minutes"][-1].update(wealth="49967.588", position="0", floating="0")
    with pytest.raises(ValueError, match="资金费"):
        compare(_path("A"), path)


def test_fee_threshold_is_strict_and_a_one_sided_zero_has_no_fee_denominator() -> None:
    assert compare(_flat("A", "none"), _flat("B", "none"))["reasons"] == ["无配对样本"]
    assert compare(_flat("A", "reject"), _flat("B", "reject"))["reasons"] == ["缺少入场成交金额"]
    assert compare(_path("A"), _flat("B", "reject"))["verdict"] == "证据不足"
    path = _path("B")
    # Charge 1.4 per ten thousand, exactly equal to A, at a different notional.
    for fill in (e for e in path["events"] if e["kind"] == "fill"):
        fill["fee"] = "0.16968" if fill["quantity"] == "12" else "0.25452"
    for point in path["minutes"][2:]:
        point["wealth"] = "49969.2758" if point["time"] == END else "49969.5758"
    path["closing"]["wealth"] = "49969.2758"
    assert compare(_path("A"), path)["reasons"] == ["A 的目标数量完成率低于 B", "A 的每万元入场手续费未低于 B"]


def test_entry_fill_requires_reported_role() -> None:
    from src.experiments.metrics import verify

    path = _path("B")
    path["events"][-3].pop("role")
    with pytest.raises(ValueError):
        verify(path)


def test_first_divergence_uses_earliest_arm_and_stable_ties() -> None:
    assert compare(_path("A"), _path("B"))["anomalies"][0]["first_arm"] == "A"
    earlier = _path("B")
    earlier["events"][1]["time"] -= 1
    assert compare(_path("A"), earlier)["anomalies"][0]["first_arm"] == "B"


def test_missing_and_relinked_rows_show_only_public_values() -> None:
    from copy import deepcopy

    from src.experiments.metrics import difference

    path = _path("A")
    original = dict(paths={"BTC-A": path}, comparisons={"BTC": {"included": [SIGNAL]}})
    replay = deepcopy(original)
    altered = replay["paths"]["BTC-A"]
    altered["events"][9]["order_id"] = "o2"
    diff = difference(original, replay)
    assert diff and (diff["field"], diff["original"], diff["replay"]) == ("order_id", 1, 2)
    altered["events"] = path["events"][:-1]
    for a, b in [(original, replay), (replay, original)]:
        diff = difference(a, b)
        assert diff and {diff["original"], diff["replay"]} == {"funding", None}
    replay["paths"].clear()
    assert difference(original, replay)["field"] == "path"
    assert difference(replay, original)["field"] == "path"
    replay["paths"] = original["paths"]
    replay["comparisons"]["BTC"]["included"] = [SIGNAL, "new"]
    assert difference(original, replay)["replay"] == "new"
    replay["comparisons"].clear()
    assert difference(original, replay)["original"] is True
    assert difference(replay, original)["original"] is False
    replay["comparisons"]["BTC"] = {"included": [SIGNAL, None]}
    assert difference(original, replay)["replay"] is True
    assert difference(replay, original)["replay"] is False
    replay["comparisons"]["BTC"] = {}
    assert difference(original, replay)["original"] is True
    assert difference(replay, original)["original"] is False


def test_arrival_on_minute_boundary_and_ioc_fills_use_one_bar() -> None:
    from src.experiments.metrics import verify

    path = _path("B")
    path["events"][4]["time"] = CONFIRM + MINUTE
    for fill in path["events"][5:7]:
        fill["average"] = "101"
    verify(path)
    path["events"][6]["time"] += MINUTE
    path["minutes"][2].update(wealth="49987.5152", position="12", floating="-12")
    with pytest.raises(ValueError, match="主动入场只能撮合一次"):
        verify(path)

    passive = _path("A")
    for arrival in passive["events"][6:9]:
        arrival["time"] += MINUTE
    with pytest.raises(ValueError, match="完整分钟线"):
        verify(passive)


def test_opening_at_settlement_instant_does_not_pay_the_previous_interval() -> None:
    from src.experiments.metrics import verify

    path = _path("B")
    path["events"].pop()
    shift = END - CONFIRM - 2 * MINUTE
    path["start"] += shift
    for event in path["events"]:
        event["time"] += shift
        event["signal_id"] = f"{SYMBOL}:long:{CONFIRM + shift}"
    path["minutes"] = path["minutes"][:3]
    for row in path["minutes"]:
        row["time"] += shift
    path["closing"]["wealth"] = path["minutes"][-1]["wealth"]
    verify(path)
    flat = _flat("A", "none")
    flat["events"] = [dict(_path("A")["events"][-1], sequence=1, position="0", amount="0")]
    with pytest.raises(ValueError, match="空仓资金费"):
        verify(flat)


def test_partial_exits_cannot_move_realized_profit_between_fills() -> None:
    from src.experiments.metrics import verify

    path = _path("B")
    events = path["events"]
    events.append(dict(kind="submit", time=END + 1, signal_id=SIGNAL, order_id="o2", leg="exit", quantity="30"))
    exit_fill = dict(
        kind="fill", time=END + MINUTE, signal_id=SIGNAL, order_id="o2", leg="exit", role="taker", average="101"
    )
    events.extend(
        [
            dict(exit_fill, trade_id="t3", price="100", quantity="10", before="30", after="20", gross="-10", fee="0.4"),
            dict(exit_fill, trade_id="t4", price="102", quantity="20", before="20", after="0", gross="20", fee="0.816"),
        ]
    )
    for seq, event in enumerate(events, 1):
        event["sequence"] = seq
    path["end"] += MINUTE
    path["minutes"].append(dict(time=path["end"], wealth="50007.272", position="0", floating="0", mark="102"))
    path["closing"].update(wealth="50007.272", gross="10", position="0", floating="0")
    verify(path)
    events[-2]["gross"], events[-1]["gross"] = "-9", "19"
    with pytest.raises(ValueError, match="已实现盈亏"):
        verify(path)


def test_partial_exits_round_cumulative_profit_and_reject_reversal() -> None:
    from src.experiments.metrics import verify

    path = _path("A")
    events = path["events"]
    events.pop()  # Flat immediately before settlement.
    events[-3].update(quantity="5", after="15", fee="0.0693")
    events[-2]["quantity"] = "5"
    # Cost 1,495 across 15 units. Three equal exits must sum to exactly 5.
    for row in path["minutes"][2:-1]:
        row.update(position="15", floating="5", wealth="50004.7907")
    path["closing"].update(position="0", floating="0", gross="5", wealth="50004.1907")
    path["minutes"][-1].update(position="0", floating="0", wealth="50004.1907")
    events.append(dict(kind="submit", time=END - MINUTE, signal_id=SIGNAL, leg="exit", order_id="o4", quantity="15"))
    for i, last_digit in enumerate("767"):
        events.append(
            dict(
                kind="fill",
                time=END - 1,
                signal_id=SIGNAL,
                leg="exit",
                order_id="o4",
                trade_id=f"t{i + 4}",
                role="taker",
                quantity="5",
                price="100",
                fee="0.2",
                before=str(15 - i * 5),
                after=str(10 - i * 5),
                gross="1.666666666666666" + last_digit,
            )
        )
    for seq, event in enumerate(events, 1):
        event["sequence"] = seq
    verify(path)
    events[-4]["quantity"] = "16"
    events[-1].update(quantity="6", after="-1")
    with pytest.raises(ValueError, match="退出数量"):
        verify(path)
