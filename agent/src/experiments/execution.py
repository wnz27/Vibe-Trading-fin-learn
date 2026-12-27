"""Fixed offline handoff. No caller-provided code, module, pathname or command."""

import hashlib
import json
import re
import subprocess
from pathlib import Path

from src.config.evidence import v2_paths
from src.evidence.store import EvidenceStore
from src.nautilus_daily.contract import Invalid, digest, parse_record, require
from src.projects.store import canonical_json

from . import inputs, metrics, v2_template

HERE = Path(__file__).parent
FILES = ("strategy", "template", "runner")


def _sha(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _call(request: dict) -> dict:
    python, root = v2_paths()
    require(Path(python).is_absolute() and Path(root).is_absolute(), "缺少独立 v2 解释器或源码版本")
    try:
        result = subprocess.run(
            [python, "-IB", str(HERE / "v2_runner.py"), root],
            cwd=root,
            env={},
            input=canonical_json(request).encode(),
            capture_output=True,
            timeout=900,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        raise Invalid("独立 v2 未完成，检查本机环境及原运行") from None
    payload = parse_record(result.stdout)
    if "error" in payload:
        reason = payload["error"]
        require(isinstance(reason, str) and re.fullmatch(r"[\w .:，、+()-]{1,240}", reason), "独立 v2 拒绝执行")
        raise Invalid(reason)
    return payload


def versions() -> dict:
    """Freeze both the execution environment and the code producing the comparison."""
    runtime = _call({})
    require(
        runtime.keys()
        == {"engine", "git", "sources", "lock", "runtime", "native", "template", "strategy", "runner", "adapter"}
        and runtime["engine"].startswith("2.")
        and all(re.fullmatch(r"[\w.+-]{1,128}", v) for v in runtime.values()),
        "非预期独立 v2 版本",
    )
    return dict(
        runtime=runtime,
        generator=_sha(Path(__file__)),
        comparison=_sha(HERE / "metrics.py"),
        verification=_sha(HERE / "verification.py"),
    )


def validate(store: EvidenceStore, project: str, plan: dict) -> None:
    """Validate the approved environment, parameters and input grants before running."""
    require(
        plan["versions"] == versions()
        and plan["rules"] == v2_template.RULES
        and plan["defaults"] == v2_template.DEFAULTS,
        "引擎、依赖、模板或分析版本变更，需新修订",
    )
    v2_template.validate(plan["parameters"])
    for market in plan["markets"]:
        inputs.load(store, project, market, verify=not market["gaps"])


def strategy(folder: Path, plan: dict, *, generate: bool) -> dict:
    """Instantiate only the approved template with a separately sealed parameter block."""
    runtime = plan["versions"]["runtime"]
    if generate:
        folder.mkdir(mode=0o700)
    for name in FILES:
        path = folder / f"v2_{name}.py"
        if generate:
            path.write_bytes((HERE / path.name).read_bytes())
        require(path.is_file() and _sha(path) == runtime[name], f"A/B · 原版 {name} {runtime[name]} 缺失或损坏")
    params = folder / "parameters.json"
    expected = canonical_json(plan["parameters"])
    if generate:
        params.write_text(expected, encoding="utf8")
    require(params.is_file() and params.read_text() == expected, "A/B · 原版策略参数变化或缺失")
    return dict(
        source=(folder / "v2_strategy.py").read_text(),
        checksum=runtime["strategy"],
        versions=dict(plan["versions"], parameters=_sha(params)),
        parameters=json.loads(expected),
    )


def _binding(directory: Path, state: dict) -> dict:
    return dict(run_id=directory.parent.name, path_id=directory.name, freeze_id=state["freeze_id"])


def _verify_files(directory: Path, proof: dict) -> None:
    require(set(proof["files"]) == {"events.jsonl", "wealth.csv.gz", "terminal.json", "metrics.json"}, "缺少账本文件")
    for name, checksum in proof["files"].items():
        require(_sha(directory / name) == checksum, "原始账本校验失败")


def path_result(directory: Path, state: dict, market: dict, arm: str, *, seal: str | None = None) -> tuple[dict, str]:
    """Before publication bind the public result to its private completion receipt."""
    proof = parse_record((directory / "receipt.json").read_bytes())
    path = parse_record((directory / "result.json").read_bytes())
    actual = digest(proof)
    require(
        proof["binding"] == _binding(directory, state)
        and (seal is None or actual == seal)
        and digest(path) == proof["result"]
        and proof["arm"] == arm == path["arm"],
        "路径或结果回执不符",
    )
    _verify_inputs(proof, path, state["plan"], market)
    _verify_files(directory, proof)
    metrics.verify(path)
    return path, actual


def _verify_inputs(proof: dict, path: dict, plan: dict, market: dict) -> None:
    require(
        path["instrument"] == market["instrument"]
        and (path["start"], path["end"]) == (market["start"], market["end"])
        and proof["versions"] == plan["versions"]["runtime"]
        and proof["parameters"] == plan["parameters"]
        and all(path[k] == plan["parameters"][k] for k in ("budget", "capital"))
        and proof["received"] == path["received"] == {v["purpose"]: v["checksum"] for v in market["inputs"]},
        "输入、策略或结果回执不符",
    )


def run_path(store: EvidenceStore, project: str, state: dict, market: dict, arm: str, directory: Path) -> str:
    """Execute one frozen path and return its independently verified seal."""
    manifests = inputs.load(store, project, market, verify=True)
    parameters = strategy(directory.parent.parent / state["freeze_id"], state["plan"], generate=False)["parameters"]
    request = dict(
        objects=str(store.root / "objects"),
        inputs=manifests,
        parameters=parameters,
        arm=arm,
        versions=state["plan"]["versions"]["runtime"],
        archive=str(directory),
        binding=_binding(directory, state),
    )
    result = _call(request)
    (directory / "result.json").write_text(canonical_json(result))
    return path_result(directory, state, market, arm)[1]


def _lifecycle(folder: Path, end: int):
    """Compare native transitions locally. Never expose native IDs or free-form rejection text."""
    ids: dict[str, dict[str, int]] = {"order": {}, "trade": {}}
    with (folder / "events.jsonl").open() as stream:
        for event in map(json.loads, stream):
            for name, identifiers in ids.items():
                if name in event:
                    event[name] = identifiers.setdefault(event[name], len(identifiers) + 1)
            # Engine diagnostics may include native IDs. The published event
            # already carries the verified business reason for a rejection.
            if event["kind"].startswith("Order"):
                event.pop("reason", None)
            event["time"] = event["ts"] // 1_000_000
            yield event
    terminal = parse_record((folder / "terminal.json").read_bytes())
    terminal["pending"] = {str(ids["order"][key]): role for key, role in terminal["pending"].items()}
    yield dict(time=end, terminal=terminal)


def compare_archives(before: Path, after: Path, original: dict, replay: dict) -> dict | None:
    """Compare private lifecycle and terminal state alongside the published result."""

    def enriched(folder: Path, archive: dict) -> dict:
        paths = {
            key: dict(path, lifecycle=_lifecycle(folder / key, path["end"])) for key, path in archive["paths"].items()
        }
        return dict(paths=paths, comparisons=archive["comparisons"])

    return metrics.difference(enriched(before, original), enriched(after, replay))
