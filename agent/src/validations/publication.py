"""Immutable, content-addressed review receipts. No registration files or raw orders are published."""

from src.nautilus_daily.contract import digest, require
from .vault import Vault


def report(vault: Vault, state: dict, stage: str) -> tuple[dict, dict]:
    run = state["runs"][stage]
    fields = (
        "project_id",
        "validation_id",
        "revision",
        "fingerprint",
        "source",
        "question",
        "identities",
        "criteria",
        "windows",
        "holdout",
        "validator",
        "reason",
        "approval",
        "final_approval",
        "lock_id",
    )
    facts = {k: state[k] for k in fields if k in state}
    if stage == "rolling":
        facts.pop("lock_id", None)
        facts.pop("final_approval", None)
    if stage == "final":
        facts["screening"] = state["runs"]["rolling"]["receipt"]
    inputs: list[dict] = []
    for choice in run["windows"]:
        markets = vault.markets(choice)
        for base in run["roster"]:
            inputs.extend(dict(i, base=base, window=choice["id"]) for i in markets[base]["inputs"])
    facts.update(
        stage=stage,
        run_id=run["run_id"],
        registration=run["registration"],
        registered_at=run["registered_at"],
        access=run["access"],
        roster=run["roster"],
        inputs=inputs,
        seals=run["seals"],
        review=state.get(stage),
        error=run.get("error"),
        difference=state.get("difference"),
    )
    links = dict(
        validation_id=state["validation_id"],
        revision=state["revision"],
        stage=stage,
        run_id=run["run_id"],
        snapshots=sorted({i["snapshot_id"] for i in inputs + state["source"]["inputs"]}),
        report_revision="p4_" + digest(facts),
    )
    return facts, links


def publish(vault: Vault, state: dict, stage: str) -> None:
    facts, links = report(vault, state, stage)
    receipt = vault.public._publish(vault.project, "validation", {}, {}, [facts], links=links)
    state["runs"][stage].update(receipt=receipt, report_revision=links["report_revision"])
    state.update(receipt=receipt, report_revision=links["report_revision"])


def verify(vault: Vault, state: dict, stage: str) -> None:
    run = state["runs"][stage]
    record = vault.public.get(vault.project, run["receipt"])
    facts, links = report(vault, state, stage)
    require(
        record["kind"] == "validation"
        and record["links"] == links
        and run["report_revision"] == links["report_revision"]
        and vault.public.records(record) == [facts],
        "评审回执或报告修订不符",
    )
