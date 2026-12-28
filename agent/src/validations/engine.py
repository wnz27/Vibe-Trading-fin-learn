"""P4 handoff to the fixed, separately installed v2 engine and its private archives."""

import hashlib
import json
import os
import re
import subprocess
from decimal import Decimal
from pathlib import Path

from src.experiments import metrics, v2_template
from src.nautilus_daily.contract import Invalid, digest, number, parse_record, require


def scenarios(parameters: dict, criteria: dict) -> dict[str, dict]:
    """Derive every A/B pair from one approved parameter block, never from previous results."""
    v2_template.validate(parameters)
    key = criteria["parameter"]
    require(key in ("volume", "body", "take"), "只允许放量倍数、实体占比或止盈比例")
    variants = {
        "original": parameters.copy(),
        f"{key}_low": parameters | {key: criteria["low"]},
        f"{key}_high": parameters | {key: criteria["high"]},
    }
    for item in variants.values():
        v2_template.validate(item)
    require(Decimal(criteria["low"]) < Decimal(parameters[key]) < Decimal(criteria["high"]), "邻近值须分列原值两侧")

    def increase(name, field):
        value = criteria[field]
        require(
            isinstance(value, str) and re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,4})?", value) and Decimal(value) > 0,
            f"{field} 须为正基点，最多四位小数",
        )
        return number(Decimal(parameters[name]) + Decimal(value) / 10000)

    costs = dict(maker=increase("maker", "maker_bps"), taker=increase("taker", "taker_bps"))
    impact = dict(impact=increase("impact", "slippage_bps"))
    variants.update(fees=parameters | costs, slippage=parameters | impact, combined=parameters | costs | impact)
    v2_template.validate(variants["combined"])
    return variants


RUNNER = Path(__file__).with_name("v2_runner.py")
LEDGERS = ("events.jsonl", "wealth.csv.gz", "terminal.json", "metrics.json")


def _sha(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def fingerprint() -> str:
    """Bind the validation adapter separately from the archived P3 runtime."""
    return digest({"adapter": _sha(Path(__file__)), "runner": _sha(RUNNER)})


def proof(inputs: dict, parameters: dict, arm: str, versions: dict, binding: dict, cutoff: int | None) -> dict:
    """Freeze both the input identities and the intended engine reads."""
    return dict(
        validator=fingerprint(),
        versions=versions,
        binding=binding,
        parameters=parameters,
        arm=arm,
        cutoff=cutoff,
        snapshots={k: v["id"] for k, v in inputs.items()},
        received={
            k: v["metadata"]["checksum"] if v["kind"] == "catalog" else v["identity"]["checksum"]
            for k, v in inputs.items()
        },
    )


def claim(directory: Path, suffix: str, approval: dict) -> None:
    """An interrupted attempt consumes its exclusive marker even without an archive."""
    path = directory.with_name(directory.name + suffix)
    try:
        with path.open("x", encoding="ascii") as marker:
            marker.write(digest(approval))
            marker.flush()
            os.fsync(marker.fileno())
    except FileExistsError:
        raise Invalid("禁止重复执行验证路径") from None


def check_claim(directory: Path, suffix: str, approval: dict) -> None:
    """Fail closed on an absent marker, a changed roster or a different input."""
    marker = directory.with_name(directory.name + suffix)
    require(marker.is_file() and marker.read_bytes() == digest(approval).encode(), "验证路径授权缺失或不符")


def files(directory: Path, cutoff: int | None) -> dict:
    """Hash only the fixed native archive names, never names supplied by a receipt."""
    paths = list(LEDGERS) + ["result.json"]
    if cutoff is not None:
        paths.extend(["checkpoint.json", *("prefix/" + name for name in LEDGERS)])
    return {name: _sha(directory / name) for name in paths}


def _verify_replay(record: dict, trade: dict, expected: dict) -> None:
    path = record["path"]
    parameters = expected["parameters"]
    require(
        path["instrument"] == trade["instrument"]["id"]
        and path["arm"] == expected["arm"]
        and path["received"] == expected["received"]
        and all(path[k] == parameters[k] for k in ("capital", "budget"))
        and all(path[k] == trade["series"][k] for k in ("start", "end"))
        and len(record["observation"]) == 90
        and (expected["cutoff"] is not None or record["prefix"] is None),
        "实际回放与批准输入不符",
    )


def verify(
    directory: Path,
    inputs: dict,
    parameters: dict,
    versions: dict,
    binding: dict,
    *,
    arm: str,
    cutoff: int | None = None,
    seal: str | None = None,
) -> dict:
    """Reconcile the path against its original seal before publication, recovery or admission."""
    receipt = parse_record((directory / "receipt.json").read_bytes())
    actual = digest(receipt)
    expected = proof(inputs, parameters, arm, versions, binding, cutoff)
    check_claim(directory, ".permit", expected)
    check_claim(directory, ".started", expected)
    require(
        (seal is None or actual == seal) and receipt == dict(expected, files=files(directory, cutoff)),
        "验证路径版本、输入或账本校验失败",
    )
    record = parse_record((directory / "result.json").read_bytes())
    _verify_replay(record, inputs["trade"]["identity"], expected)
    path = record["path"]
    path.update({name: binding[name] for name in ("path_id", "run_id", "freeze_id")})
    metrics.verify(path)
    terminal = parse_record((directory / "terminal.json").read_bytes())
    require(type(terminal["halted"]) is bool, "缺少风控结束凭据")
    return dict(
        path, seal=actual, halted=terminal["halted"], observation=record["observation"], prefix=record["prefix"]
    )


def run_path(
    objects: Path,
    inputs: dict,
    parameters: dict,
    arm: str,
    versions: dict,
    directory: Path,
    binding: dict,
    cutoff: int | None = None,
) -> dict:
    """Run one approved arm in an isolated interpreter, never in the application process."""
    from src.config.evidence import v2_paths

    python, root = v2_paths()
    require(Path(python).is_absolute() and Path(root).is_absolute(), "缺少独立 v2 解释器或源码版本")
    require(not directory.exists(), "禁止重复执行验证路径")
    approval = proof(inputs, parameters, arm, versions, binding, cutoff)
    request = dict(
        objects=str(objects),
        inputs=inputs,
        archive=str(directory),
        approval=approval,
    )
    claim(directory, ".permit", approval)
    try:
        result = subprocess.run(
            [python, "-IB", str(RUNNER), root],
            cwd=root,
            env={},
            capture_output=True,
            input=json.dumps(request).encode(),
            timeout=900,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        raise Invalid("验证路径未完成，请核对独立 v2 及原运行") from None
    reply = parse_record(result.stdout)
    if "error" in reply:
        reason = reply["error"]
        require(isinstance(reason, str) and re.fullmatch(r"[\w .:，、+()-]{1,240}", reason), "独立 v2 拒绝执行")
        raise Invalid(reason)
    return verify(directory, inputs, parameters, versions, binding, arm=arm, cutoff=cutoff, seal=reply["seal"])
