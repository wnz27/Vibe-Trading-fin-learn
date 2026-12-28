"""Run only predeclared cells. Restoration and admission use the verification path exclusively."""

from decimal import Decimal
from pathlib import Path

from src.experiments import inputs
from src.nautilus_daily.contract import Invalid, digest, require
from . import engine, metrics
from .vault import Vault


def _regime(closes: list[str], criteria: dict) -> str:
    first, last = Decimal(closes[-1 - criteria["observation_days"]]), Decimal(closes[-1])
    limit = Decimal(criteria["regime_pct"]) * first
    change = (last - first) * 100
    return "up" if change >= limit else "down" if change <= -limit else "flat"


def _parameters(state: dict, stage: str) -> dict:
    params = state["source"]["parameters"]
    return engine.scenarios(params, state["criteria"]) if stage == "rolling" else {"original": params}


def _path(
    root: Path,
    vault: Vault,
    state: dict,
    run: dict,
    choice: dict,
    scenario: str,
    parameters: dict,
    data: dict,
    path_id: str,
    *,
    execute: bool,
) -> dict:
    stage = run["stage"]
    binding = dict(
        run_id=run["run_id"],
        path_id=path_id,
        freeze_id=state["fingerprint"],
        window=choice["id"],
        scenario=scenario,
        stage=stage,
        registration=run["registration"],
    )
    directory = root / run["run_id"] / choice["id"] / scenario / path_id
    key = "/".join((choice["id"], scenario, path_id))
    versions = state["source"]["runtime"]
    cutoff = None
    if stage == "rolling" and scenario == "original":
        cutoff = choice["start"] + state["criteria"]["cutoff_minutes"] * 60000
    arm = path_id[-1]
    if execute:
        directory.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = engine.run_path(
            vault.store.root / "objects", data, parameters, arm, versions, directory, binding, cutoff
        )
        run["seals"][key] = path["seal"]
    else:
        path = engine.verify(
            directory, data, parameters, versions, binding, arm=arm, cutoff=cutoff, seal=run["seals"][key]
        )
    if path["prefix"] is not None:
        state["difference"] = dict(window=choice["id"], scenario=scenario, **path["prefix"])
        raise Invalid(f"{path_id} · 截断前缀不一致 · {path['prefix']['field']}")
    return path


def registered(vault: Vault, run: dict) -> None:
    entry = vault.registry.lookup(run["run_id"])
    require(
        entry
        and digest(dict(entry, access=[])) == run["registration"]
        and entry["access"] == run["access"]
        and len(entry["access"]) == len(run["windows"]),
        "登记与访问凭据不符",
    )


def evaluate(root: Path, vault: Vault, state: dict, stage: str, *, execute: bool) -> dict:
    run = state["runs"][stage]
    if not execute:
        registered(vault, run)
    criteria = state["criteria"]
    variants = _parameters(state, stage)
    windows = []
    for choice in run["windows"]:
        if execute:
            run["access"].append(vault.open_window(run["batch"], choice))
        markets = vault.markets(choice)
        sources = {b: inputs.load(vault.store, vault.project, markets[b], verify=True) for b in run["roster"]}
        window: dict = dict(choice, regimes={}, scenarios={})
        for scenario, parameters in variants.items():
            paths = {}
            for base, data in sources.items():
                for arm in "AB":
                    key = base + "-" + arm
                    paths[key] = _path(
                        root, vault, state, run, choice, scenario, parameters, data, key, execute=execute
                    )
                if scenario == "original" and stage == "rolling":
                    window["regimes"][base] = _regime(paths[base + "-A"]["observation"], criteria)
            window["scenarios"][scenario] = paths
        windows.append(window)
    registered(vault, run)
    return metrics.evaluate(windows, criteria, stage)


def replay(root: Path, vault: Vault, state: dict, stage: str, window: str, scenario: str, base: str) -> dict:
    """Return only verified candles and sanitized events from the published run."""
    run = state.get("runs", {}).get(stage)
    require(run and run.get("receipt") and base in run["roster"], "未发布或未授权的路径")
    registered(vault, run)
    choice = {c["id"]: c for c in run["windows"]}[window]
    market = vault.markets(choice)[base]
    data = inputs.load(vault.store, vault.project, market, verify=True)
    params = _parameters(state, stage)[scenario]
    paths = [
        _path(root, vault, state, run, choice, scenario, params, data, base + "-" + arm, execute=False) for arm in "AB"
    ]
    for path in paths:
        for name in ("observation", "seal", "prefix", "halted"):
            path.pop(name)
    trade = next(i for i in market["inputs"] if i["purpose"] == "trade")
    bars = vault.store.read_market(vault.project, trade["snapshot_id"], trade["start"], trade["end"], trade["end"])
    require(not bars["gaps"] and not bars.get("engine_error"), "成交线与引擎实收不一致")
    return dict(
        paths=paths, input=trade, view={k: bars[k] for k in ("bars", "instrument", "series", "snapshot_id", "gaps")}
    )
