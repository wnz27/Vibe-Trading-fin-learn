"""Exercise the v2 publisher through its public API and immutable day files."""

import gzip
import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier

import pytest

from src.nautilus_daily.contract import Invalid
from src.nautilus_daily.exporter import bind, publish, register

from .test_nautilus_daily import FIRST, MINUTE, PATH, SERIES, START, manifest_hashes, write
from .test_nautilus_daily import daily as daily
from .test_nautilus_daily import replay as replay


@pytest.mark.parametrize("damage", ["checkpoint", "prefix"])
def test_frozen_checkpoint_and_prefix_must_match_before_export(replay, damage):
    root, run = replay
    info = json.loads((run / "run.json").read_bytes())
    frozen = json.loads((run / "freeze.json").read_bytes())
    checkpoint = START + MINUTE
    write(run / "freeze.json", dict(frozen, checkpoint=checkpoint))
    prefix = run / PATH / "prefix.json"
    write(prefix, dict(checkpoint=checkpoint, matched=True))
    info["paths"][0]["prefix_events"] = 599
    info.update(
        freeze=hashlib.sha256((run / "freeze.json").read_bytes()).hexdigest(),
        checkpoint=checkpoint,
        artifacts=manifest_hashes(run),
    )
    if damage == "checkpoint":
        info["checkpoint"] += MINUTE
    else:
        write(prefix, dict(checkpoint=checkpoint, matched=False))
    write(run / "run.json", info)
    result = json.loads(publish(root, SERIES, FIRST, run=run).read_bytes())
    assert result["status"] == "gap" and result["wealth_delta"] is None


def test_replaced_validation_must_not_reuse_an_old_completion_receipt(daily):
    root, run, validation = daily
    registry = run.parent / "state"
    register(root, "daily", FIRST, registry, run, validation, exit_code=0, source="perp")
    proof = json.loads(validation.read_bytes())
    proof["cases"].append({"passed": True})
    write(validation, proof)
    info = json.loads((run / "run.json").read_bytes())
    info["validation"] = hashlib.sha256(validation.read_bytes()).hexdigest()
    write(run / "run.json", info)

    result = json.loads(publish(root, "daily", FIRST, registry=registry).read_bytes())
    assert result["status"] == "gap" and "登记" in result["gaps"][0]


def change_event(run, index, **changes):
    trace = run / PATH / "events.jsonl"
    rows = trace.read_text().splitlines()
    rows[index] = json.dumps(dict(json.loads(rows[index]), **changes))
    trace.write_text("\n".join(rows) + "\n")


def test_later_timestamp_cannot_hide_remaining_events_for_the_day(replay):
    root, run = replay
    # A later event before the day's final quotes must not truncate day two silently.
    change_event(run, 652, ts=START + 3000 * MINUTE)
    result = json.loads(publish(root, SERIES, FIRST + timedelta(days=1), run=run).read_bytes())
    assert result["status"] == "gap" and "乱序" in result["gaps"][0]


def test_future_fill_never_changes_earlier_days_cost_or_win_rate(replay):
    root, run = replay
    change_event(run, 651, gross="1000000", net="0")
    result = json.loads(publish(root, SERIES, FIRST, run=run).read_bytes())
    assert (result["gross"], result["closed"], result["win_rate"]) == ("0", 0, None)


def test_nonfinite_position_does_not_turn_closed_trade_into_no_sample(replay):
    root, run = replay
    change_event(run, 651, net="NaN")
    result = json.loads(publish(root, SERIES, FIRST + timedelta(days=1), run=run).read_bytes())
    assert result["status"] == "gap" and result["closed"] is None


def test_later_minute_cannot_hide_a_duplicate_day_close(replay):
    root, run = replay
    ledger = run / PATH / "wealth.csv.gz"
    rows = gzip.decompress(ledger.read_bytes()).splitlines(keepends=True)
    rows.insert(1442, rows[1440])
    ledger.write_bytes(gzip.compress(b"".join(rows)))
    result = json.loads(publish(root, SERIES, FIRST, run=run).read_bytes())
    assert result["status"] == "gap" and result["wealth_delta"] is None
    assert result["gap_start"] == result["gap_end"] == result["period_end"]


def test_failed_transfer_only_blocks_attribution_on_its_own_day(replay):
    root, run = replay
    change_event(run, 648, kind="transfer_failed")
    path = run / PATH / "metrics.json"
    metrics = json.loads(path.read_bytes())
    counts = metrics["development"]["counts"]
    counts["quote"] -= 1
    counts["transfer_failed"] = 1
    write(path, metrics)
    first = json.loads(publish(root, SERIES, FIRST, run=run).read_bytes())
    assert first["gaps"] == ["资金划转失败"]
    second = json.loads(publish(root, SERIES, FIRST + timedelta(days=1), run=run).read_bytes())
    assert second["wealth_delta"] == "2781.40939485" and second["win_rate"] == "1"


@pytest.mark.parametrize("damage", ["terminal", "duplicate_key", "negative_fee", "precision"])
def test_invalid_source_cannot_escape_gap_handling(replay, damage):
    root, run = replay
    if damage == "terminal":
        (run / PATH / "terminal.json").write_text('{"net":')
    elif damage == "duplicate_key":
        trace = run / PATH / "events.jsonl"
        trace.write_text(trace.read_text().replace('"fee": "7"', '"fee": "0", "fee": "7"', 1))
    elif damage == "negative_fee":
        # Offsetting the cost on another fill still balances the daily ledger.
        change_event(run, 601, fee="-1")
        change_event(run, 603, fee="15")
    else:
        change_event(run, 601, fee="7." + "0" * 48 + "1")
        change_event(run, 603, gross="0." + "0" * 48 + "1")
    gap = json.loads(publish(root, SERIES, FIRST, run=run).read_bytes())
    assert gap["status"] == "gap" and gap["wealth_delta"] is None


def test_zero_fee_fill_still_counts_toward_activity(replay):
    root, run = replay
    change_event(run, 601, fee="0")
    change_event(run, 603, fee="14")
    day = json.loads(publish(root, SERIES, FIRST, run=run).read_bytes())
    assert day["fills"] == 3 and day["maker"] == "20.6692493"


@pytest.mark.parametrize("kind", ["topup", "withdraw"])
@pytest.mark.parametrize("amounts", [("10", "-10"), ("0", "0")])
def test_invalid_transfers_cannot_hide_in_zero_net_flow(replay, kind, amounts):
    root, run = replay
    for index, amount in enumerate(amounts, 662):
        change_event(run, index, kind=kind, amount=amount)
    path = run / PATH / "metrics.json"
    metrics = json.loads(path.read_bytes())
    metrics["development"]["counts"].update(rate=6, **{kind: 2})
    write(path, metrics)

    gap = json.loads(publish(root, SERIES, FIRST + timedelta(days=2), run=run).read_bytes())
    assert gap["gaps"] == ["费用或划转金额无效"] and gap["wealth_delta"] is None


def test_negative_intraday_reserve_is_a_gap_even_if_closing_balances_match(replay):
    root, run = replay
    ledger = run / PATH / "wealth.csv.gz"
    rows = gzip.decompress(ledger.read_bytes()).splitlines()
    rows[50] = f"{START + 50 * MINUTE},52360.33331749,-1,0,2366.103,52359.33331749".encode()
    ledger.write_bytes(gzip.compress(b"\n".join(rows)))
    gap = json.loads(publish(root, SERIES, FIRST, run=run).read_bytes())
    assert gap["status"] == "gap" and gap["wealth_delta"] is None
    assert gap["gap_start"] == gap["gap_end"] == "2025-04-08T00:50:00+00:00"


def test_binding_retries_are_idempotent_without_allowing_source_changes(replay):
    root, run = replay
    existing = json.loads((root / SERIES / "series.json").read_bytes())
    assert bind(root, SERIES, "perp", run, PATH) == existing
    with pytest.raises(Invalid, match="冲突"):
        bind(root, SERIES, "other", run, PATH)


@pytest.fixture
def simultaneous_writes(monkeypatch):
    barrier = Barrier(2)
    link = os.link

    def publish_together(src, dst):
        barrier.wait(timeout=5)
        link(src, dst)

    monkeypatch.setattr(os, "link", publish_together)


def test_identical_concurrent_completion_hooks_share_a_receipt(daily, simultaneous_writes):
    root, run, validation = daily
    registry = run.parent / "state"

    def complete(_):
        register(root, "daily", FIRST, registry, run, validation, exit_code=0, source="perp")

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(complete, range(2)))
    assert len(list(registry.rglob("*.json"))) == 1


def test_revision_zero_cannot_create_an_unreadable_publication_chain(replay):
    root, run = replay
    folder = root / SERIES / FIRST.isoformat()
    folder.mkdir()
    write(folder / "0.json", {})
    with pytest.raises(Invalid, match="修订"):
        publish(root, SERIES, FIRST, run=run)
    assert not (folder / "1.json").exists()


def test_invalid_engine_is_a_gap_without_untrusted_provenance(replay):
    root, run = replay
    info = json.loads((run / "run.json").read_bytes())
    frozen = json.loads((run / "freeze.json").read_bytes())
    write(run / "freeze.json", dict(frozen, engine="invalid"))
    info.update(engine="invalid", freeze=hashlib.sha256((run / "freeze.json").read_bytes()).hexdigest())
    write(run / "run.json", info)
    with pytest.raises(Invalid, match="引擎"):
        bind(root, "another", "perp", run, PATH)
    result = json.loads(publish(root, SERIES, FIRST, run=run).read_bytes())
    assert result["status"] == "gap" and result["engine_version"] is None


@pytest.fixture
def cli(monkeypatch, capsys):
    from src.nautilus_daily.__main__ import main

    def invoke(*args):
        monkeypatch.setattr("sys.argv", ["nautilus_daily", *map(str, args)])
        main()
        return capsys.readouterr().out.strip()

    return invoke


@pytest.mark.parametrize(
    "command, required",
    [
        ("", "command"),
        ("bind", "--root --series --source --run --path"),
        ("register", "--root --series --source --registry --run --validation --exit-code --date"),
        ("daily", "--root --series --registry --planned"),
        ("backfill", "--root --series --date"),
    ],
)
def test_cli_identifies_missing_arguments(command, required, cli, capsys):
    with pytest.raises(SystemExit) as exc:
        cli(*command.split())
    error = capsys.readouterr().err.splitlines()[-1]
    assert exc.value.code == 2 and all(name in error for name in required.split())


def test_cli_backfill_requires_exactly_one_source(replay, cli, capsys):
    root, run = replay
    args = ("backfill", "--root", root, "--series", SERIES, "--date", FIRST)
    for sources in [(), ("--run", run, "--registry", run.parent / "state")]:
        with pytest.raises(SystemExit) as exc:
            cli(*args, *sources)
        error = capsys.readouterr().err.splitlines()[-1]
        assert exc.value.code == 2 and "--run" in error and "--registry" in error
    assert not (root / SERIES / str(FIRST)).exists()
    assert cli(*args, "--run", run) == str(root / SERIES / str(FIRST) / "1.json")


def test_cli_uses_explicit_timezone_and_preserves_day_on_retry(daily, cli):
    root, run, validation = daily
    registry = run.parent / "state"

    def invoke(command, *options):
        return cli(command, "--root", root, "--series", "btc", *options)

    invoke("bind", "--run", run, "--path", PATH, "--source", "perp")
    with pytest.raises(SystemExit) as exc:
        invoke("daily", "--registry", registry, "--planned", "2025-04-09T00:10:00")
    assert exc.value.code == 2
    register_args = (
        "--registry", registry, "--date", FIRST, "--run", run,
        "--source", "perp", "--validation", validation, "--exit-code",
    )
    with pytest.raises(SystemExit) as exc:
        invoke("register", *register_args, 1)
    assert exc.value.code == 2 and not registry.exists()
    invoke("register", *register_args, 0)
    output = invoke("daily", "--registry", registry, "--planned", "2025-04-08T20:10:00-04:00")
    assert output == str(root / "btc" / str(FIRST) / "1.json")
    assert invoke("backfill", "--date", FIRST, "--registry", registry) == output


def test_parallel_replays_share_the_same_immutable_revision(replay, simultaneous_writes):
    root, run = replay
    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(lambda _: publish(root, SERIES, FIRST, run=run), range(2))
    assert first == second and json.loads(first.read_bytes())["revision"] == 1


@pytest.mark.parametrize("damage", ["off_grid", "duplicate", "unbalanced", "missing_end"])
def test_bad_minute_is_always_publishable_as_a_gap(replay, damage):
    root, run = replay
    ledger = run / PATH / "wealth.csv.gz"
    rows = gzip.decompress(ledger.read_bytes()).splitlines(keepends=True)
    if damage == "off_grid":
        rows[1] = rows[1].replace(str(START + MINUTE).encode(), str(START + MINUTE // 2).encode())
    elif damage == "duplicate":
        rows.insert(2, rows[1])
    elif damage == "unbalanced":
        rows[1] = rows[1].replace(b"40000,", b"41000,")
    else:
        del rows[1440]
    ledger.write_bytes(gzip.compress(b"".join(rows)))
    result = json.loads(publish(root, SERIES, FIRST, run=run).read_bytes())
    assert result["status"] == "gap" and result["wealth_delta"] is None
    expected = "2025-04-09T00:00:00+00:00" if damage == "missing_end" else "2025-04-08T00:01:00+00:00"
    assert result["gap_start"] == result["gap_end"] == expected


def test_explicit_correction_reason_survives_gap_repair(replay):
    root, run = replay
    report = run / "report.html"
    report.write_text("")
    first = publish(root, SERIES, FIRST, run=run)
    assert json.loads(first.read_bytes())["status"] == "gap"
    report.write_text("finished")
    corrected = publish(root, SERIES, FIRST, run=run, reason="更正来源")
    assert json.loads(corrected.read_bytes())["reason"] == "更正来源"


def test_cross_day_break_even_and_small_win_count_as_one_win_in_two(replay):
    root, run = replay
    # First trade closes flat after both days' costs and the prior funding credit.
    change_event(run, 651, gross="26.71548766")
    change_event(run, 652, group=2, kind="fill", liquidity="TAKER", fee="0.1", gross="0.6", net="0")
    audit = run / PATH / "metrics.json"
    metrics = json.loads(audit.read_bytes())
    counts = metrics["development"]["counts"]
    counts["quote"] -= 1
    counts["fill"] += 1
    write(audit, metrics)
    ledger = run / PATH / "wealth.csv.gz"
    rows = gzip.decompress(ledger.read_bytes()).replace(
        b"15140.74271234,40000,0,0,55140.74271234", b"10000.5,40000,0,0,50000.5"
    )
    ledger.write_bytes(gzip.compress(rows))
    data = json.loads(publish(root, SERIES, FIRST + timedelta(days=1), run=run).read_bytes())
    assert (data["closed"], data["win_rate"], data["taker"]) == (2, "0.5", "0.1")


def test_rejects_invalid_completion_even_with_matching_hashes(daily):
    root, run, validation = daily
    registry = run.parent / "state"
    with pytest.raises(Invalid, match="来源任务"):
        register(root, "daily", FIRST, registry, run, validation, exit_code=0, source="other")
    proof = json.loads(validation.read_bytes())
    proof["cases"][0]["passed"] = False
    write(validation, proof)
    info = json.loads((run / "run.json").read_bytes())
    info["validation"] = hashlib.sha256(validation.read_bytes()).hexdigest()
    write(run / "run.json", info)
    with pytest.raises(Invalid, match="正式校验"):
        register(root, "daily", FIRST, registry, run, validation, exit_code=0, source="perp")
    assert not registry.exists()


def test_registration_covers_the_last_midnight_but_no_later_day(daily):
    root, run, validation = daily
    registry = run.parent / "state"
    last = FIRST + timedelta(days=2)
    register(root, "daily", last, registry, run, validation, exit_code=0, source="perp")
    with pytest.raises(Invalid, match="研究区间"):
        register(root, "daily", last + timedelta(days=1), registry, run, validation, exit_code=0, source="perp")


def test_exact_utc_close_and_run_boundaries(replay):
    root, run = replay
    close = datetime(2025, 4, 9, tzinfo=UTC)
    with pytest.raises(Invalid, match="尚未结束"):
        publish(root, SERIES, FIRST, run=run, now=close - timedelta(microseconds=1))
    first = publish(root, SERIES, FIRST, run=run, now=close)
    assert json.loads(first.read_bytes())["published_at"] == close.isoformat()
    prior = publish(root, SERIES, FIRST - timedelta(days=1), run=run)
    assert json.loads(prior.read_bytes())["gaps"] == ["研究区间未覆盖目标日"]


def test_daily_and_diagnostic_sources_cannot_be_mixed(daily):
    root, run, _ = daily
    for series in ("daily", SERIES):
        with pytest.raises(Invalid):
            publish(root, series, FIRST, run=run, registry=run.parent / "state")
    with pytest.raises(Invalid):
        publish(root, SERIES, FIRST, run=run, run_id=run.name, reason="更正来源")


def test_publication_cannot_write_to_source_or_linked_days(replay):
    root, run = replay
    with pytest.raises(Invalid, match="分离"):
        bind(run / "publication", "another", "perp", run, PATH)
    (root / SERIES / str(FIRST)).symlink_to(run, target_is_directory=True)
    with pytest.raises(Invalid):
        publish(root, SERIES, FIRST, run=run)
    assert not (run / "1.json").exists()


def test_backfill_rechecks_the_location_of_the_selected_input(daily):
    root, run, _ = daily
    with pytest.raises(Invalid, match="发布区"):
        publish(root, "daily", FIRST, registry=root / "registry")
    assert not (root / "daily" / str(FIRST)).exists()


def test_diagnostic_replay_requires_a_private_ledger(replay):
    root, run = replay
    with pytest.raises(Invalid, match="发布区"):
        publish(root, SERIES, FIRST, run=run.rename(root / run.name))
    assert not (root / SERIES / str(FIRST)).exists()


def test_replacement_run_needs_matching_identity_and_explicit_reason(replay):
    root, run = replay
    info = json.loads((run / "run.json").read_bytes())
    info["artifacts"] = manifest_hashes(run)
    write(run / "run.json", info)
    first = publish(root, SERIES, FIRST, run=run)
    original = json.loads(first.read_bytes())
    assert original["status"] == "complete" and len(original["warnings"]) == 1
    replacement = run.rename(run.with_name("run-" + "b" * 32))
    mismatched = publish(root, SERIES, FIRST + timedelta(days=1), run=replacement)
    assert json.loads(mismatched.read_bytes())["status"] == "gap"
    write(replacement / "run.json", dict(info, run_id=replacement.name))
    with pytest.raises(Invalid, match="更正须说明原因"):
        publish(root, SERIES, FIRST, run=replacement)
    assert not first.with_name("2.json").exists()


def test_registration_cannot_switch_the_frozen_strategy(daily):
    root, run, validation = daily
    info = json.loads((run / "run.json").read_bytes())
    frozen = json.loads((run / "freeze.json").read_bytes())
    frozen["plans"][0]["settings"]["parts"] = 10
    write(run / "freeze.json", frozen)
    info["freeze"] = hashlib.sha256((run / "freeze.json").read_bytes()).hexdigest()
    write(run / "run.json", info)
    with pytest.raises(Invalid, match="冻结策略"):
        register(root, "daily", FIRST, run.parent / "state", run, validation, exit_code=0, source="perp")


@pytest.mark.parametrize("source", ["run", "validation", "registry"])
def test_existing_series_requires_private_registration_inputs(daily, source):
    root, run, validation = daily
    registry = run.parent / "state"
    if source == "run":
        run = run.rename(root / run.name)
    elif source == "validation":
        validation = validation.rename(root / validation.name)
    else:
        registry = root / "state"
    with pytest.raises(Invalid, match="发布区"):
        register(root, "daily", FIRST, registry, run, validation, exit_code=0, source="perp")
    assert not registry.exists()


def test_repeating_initial_registration_checks_the_existing_source(daily):
    root, run, validation = daily
    registry = run.parent / "state"
    with pytest.raises(Invalid, match="绑定冲突"):
        register(root, "daily", FIRST, registry, run, validation, exit_code=0, source="other", bind_path=PATH)
    assert not registry.exists()
    register(root, "daily", FIRST, registry, run, validation, exit_code=0, source="perp", bind_path=PATH)
    assert (registry / "daily" / str(FIRST) / f"{run.name}.json").is_file()


def test_registration_cannot_follow_a_link_into_the_published_tree(daily):
    root, run, validation = daily
    registry = run.parent / "state"
    (registry / "daily").mkdir(parents=True)
    (registry / "daily" / str(FIRST)).symlink_to(root, target_is_directory=True)
    with pytest.raises(Invalid, match="链接"):
        register(root, "daily", FIRST, registry, run, validation, exit_code=0, source="perp")
    assert not (root / f"{run.name}.json").exists()


def test_registration_cannot_write_absolute_paths_into_a_nested_publication(daily):
    root, run, validation = daily
    registry = run.parent / "private"
    registry.mkdir()
    root = root.rename(registry / "daily")
    with pytest.raises(Invalid, match="发布区"):
        register(root, "daily", FIRST, registry, run, validation, exit_code=0, source="perp")
    assert not (root / str(FIRST)).exists()


@pytest.mark.parametrize("source", ["receipt", "run", "validation"])
def test_backfill_rejects_private_evidence_relocated_into_publication(daily, source):
    root, run, validation = daily
    registry = run.parent / "private"
    register(root, "daily", FIRST, registry, run, validation, exit_code=0, source="perp")
    receipt = registry / "daily" / str(FIRST) / f"{run.name}.json"
    data = json.loads(receipt.read_bytes())
    if source == "receipt":
        receipt.symlink_to(receipt.rename(root / receipt.name))
    else:
        original = run if source == "run" else validation
        data[source] = str(original.rename(root / original.name))
        write(receipt, data)
    result = json.loads(publish(root, "daily", FIRST, registry=registry).read_bytes())
    assert result["status"] == "gap" and result["wealth_delta"] is None
    assert str(root) not in json.dumps(result)
    if source == "receipt":
        with pytest.raises(Invalid, match="发布区"):
            register(root, "daily", FIRST, registry, run, validation, exit_code=0, source="perp")


def test_non_integer_event_sequence_cannot_be_published_as_a_day(replay):
    root, run = replay
    change_event(run, 598, sequence=598.0)
    result = json.loads(publish(root, SERIES, FIRST, run=run).read_bytes())
    assert result["status"] == "gap" and result["event_range"] is None


def test_initial_zero_timestamp_precedes_the_accounting_period(replay):
    root, run = replay
    change_event(run, 0, ts=0)
    summary = json.loads(publish(root, SERIES, FIRST, run=run).read_bytes())
    assert summary["status"] == "complete" and summary["event_range"] == [598, 649]


def test_unrecognized_correction_identifier_emits_only_a_public_gap_reason(daily):
    root, run, _ = daily
    published = publish(
        root, "daily", FIRST, registry=run.parent / "state", run_id="invalid candidate", reason="更正来源"
    )
    gap = json.loads(published.read_bytes())
    assert gap["status"] == "gap" and gap["gaps"] == ["来源文件缺失或损坏"]
    assert "invalid candidate" not in published.read_text()
