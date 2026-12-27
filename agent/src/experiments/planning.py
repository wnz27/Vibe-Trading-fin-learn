"""Bind a question to cited research material and explicit historical inputs."""

import re
from typing import Any

from src.evidence.index import Unavailable
from src.evidence.store import EvidenceStore
from src.memory.store import find_sensitive
from src.nautilus_daily.contract import Invalid, require

from . import inputs, research

HYPOTHESIS = "同信号三档只挂单的目标数量完成率不低于一次市价入场，且每万元入场手续费更低。"
CRITERIA = (
    "按合约分别比较同信号、同预算、A 提交三档、B 提交一笔且两侧入场均已终结的样本，含拒单和零成交。"
    "完成率较低或单位手续费不低即反驳。缺必要分母且无法判定时证据不足。资金费与财富仅作整段解释。"
)


def public_text(text: str) -> str:
    """Keep private account details, local paths and credentials out of research notes."""
    require(
        text.strip()
        and not find_sensitive(text)
        and not re.search(
            r"[/\\](?:Users|home|private|tmp|var|root)[/\\]|(?:账户号|账号|订单号|account[_ -]?id|order[_ -]?id|api[_ -]?key)\s*[:=：]",
            text,
            re.I,
        ),
        "请仅提交脱敏的研究文本",
    )
    return text.strip()


def issues(question: str) -> list[str]:
    """List unsupported requests without authorizing a different experiment."""
    missing = []
    if re.search(r"(?:[一二四五六七八九十]|(?<![0-9])(?:[0124-9]|[1-9][0-9]+))\s*档", question):
        missing.append("首版只比较三档挂单与一笔主动入场，不支持指定其他档数")
    symbols = re.findall(r"(?<![a-z])[A-Z]{2,10}(?![a-z])", question)
    if set(symbols) - {"BTC", "ETH", "USDT", "SWAP", "OKX", "ATR", "EMA", "IOC", "A", "B"} or re.search(
        r"\b(?:sol|doge|xrp|bnb|ada|ltc|trx|bch)\b|期权|季度合约|币本位|均线交叉|网格|套利", question, re.I
    ):
        missing.append("首版标的和信号仅支持 BTC、ETH 的 OKX USDT 永续短线动量")
    if not re.search(r"三档|挂单|maker|post.only|tranche", question, re.I):
        missing.append("首版需明确三档只挂单与一次主动入场对照")
    if not re.search(r"费|成本|成交|完成率|fee|cost|fill", question, re.I):
        missing.append("需指定入场手续费或目标数量完成率问题")
    if re.search(
        r"实盘|交易授权|执行代码|脚本|现货|留出集|binance|paper|live trading|import |exec\(|https?://|python|shell",
        question,
        re.I,
    ):
        missing.append("只支持 OKX BTC、ETH 永续开发区间的离线模板")
    return missing


def inventory(store: EvidenceStore, project: str) -> list[dict]:
    """Never use a quote, mark or warmup catalog as a selectable trade series."""
    if not store.dsn:
        return []
    try:
        data = store.find(project, kind="catalog")
    except Unavailable:
        return []
    choices = []
    for row in sorted(data, key=lambda m: m["published_at"], reverse=True):
        inst, series = row["identity"]["instrument"], row["identity"]["series"]
        if inst["id"] not in ("BTC-USDT-SWAP.OKX", "ETH-USDT-SWAP.OKX"):
            continue
        if series["interval"] == "1m" and series["price_type"] == "trade" and series["source"] == "OKX":
            choices.append(dict(snapshot_id=row["id"], instrument=inst["id"], start=series["start"], end=series["end"]))
    return choices


def _changes(prior: dict, question: str, parameters: dict, markets: list[dict]) -> list[str]:
    changes = []
    for k, value in parameters.items():
        if prior["parameters"].get(k) != value:
            changes.append(f"{k} · {prior['parameters'].get(k)} → {value}")
    if prior["question"] != question:
        changes.append(f"{prior['question']} → {question}")
    if prior["markets"] != markets:
        previous = {i["snapshot_id"] for m in prior["markets"] for i in m["inputs"]}
        current = {i["snapshot_id"] for m in markets for i in m["inputs"]}
        changes += ["− " + k for k in sorted(previous - current)] + ["+ " + k for k in sorted(current - previous)]
    return changes


def _whole_days(market: dict) -> bool:
    start, end = market["start"], market["end"]
    day = 86_400_000
    return not start % day and not end % day and end - start <= 245 * day


def _windows(markets: list[dict], source: dict, changes: list[str], errors: list[str]) -> None:
    if source.get("origin") and source["origin"] != source["snapshot_id"]:
        changes.append(f"原复盘 {source['origin']} → 所选证据 {source['snapshot_id']}")
    if len({(m["start"], m["end"]) for m in markets}) > 1:
        errors.append("两份合约须选择同一个开发区间")
    for m in markets:
        if not _whole_days(m):
            errors.append("开发区间需为 UTC 整日且不超过 245 天")
        if source and (source.get("start"), source.get("end")) != (m["start"], m["end"]):
            changes.append(f"{m['instrument']} 开发区间采用整份快照 {m['start']}–{m['end']}，与提问窗口不同")


def _environment(markets: list[dict], errors: list[str]) -> dict:
    from .execution import versions

    frozen = {}
    if not any(not m["gaps"] for m in markets):
        errors.append("无完整的五类冻结输入")
    if len(markets) != 2:
        errors.append("请选择 BTC、ETH 两份合约")
    else:
        try:
            frozen = versions()
        except Invalid as exc:
            errors.append(str(exc))
    return frozen


def _snapshots(prior: dict | None, source: dict) -> list[str] | None:
    if not prior:
        return [source["snapshot_id"]] if source.get("snapshot_id") else None
    return [i["snapshot_id"] for m in prior["markets"] for i in m["inputs"] if i["purpose"] == "trade"]


def proposal(
    store: EvidenceStore,
    project: str,
    question: str,
    *,
    prior: dict | None = None,
    reason: str = "",
    parameters: dict | None = None,
    snapshots: list[str] | None = None,
    **source: Any,
) -> dict:
    """Recalculate the proposal, never carrying approval into an edit."""
    from .v2_template import DEFAULTS, RULES, validate

    question = public_text(question)
    parameters = DEFAULTS if parameters is None else parameters
    try:
        validate(parameters)
    except ValueError as exc:
        raise Invalid(str(exc)) from None
    if prior:
        source = prior["source"]
        reason = public_text(reason)
    errors = issues(question)
    source = inputs.source_view(store, project, source)
    if snapshots is None:
        snapshots = _snapshots(prior, source)
    markets = inputs.select(store, project, inventory(store, project), snapshots)
    changes = _changes(prior, question, parameters, markets) if prior else []
    _windows(markets, source, changes, errors)
    frozen = _environment(markets, errors)
    if prior and prior["versions"] != frozen:
        changes.append("执行环境或策略版本变更")
    return dict(
        project_id=project,
        versions=frozen,
        question=question,
        hypothesis=HYPOTHESIS,
        criteria=CRITERIA,
        template="okx-momentum-v1",
        parameters=parameters,
        defaults=DEFAULTS,
        rules=RULES,
        markets=markets,
        evidence=research.evidence(
            project, errors + [m["instrument"] + " · " + gap for m in markets for gap in m["gaps"]], question, markets
        ),
        source=source,
        issues=errors,
        reason=reason,
        changes=changes,
    )
