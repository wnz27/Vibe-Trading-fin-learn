"""Project note and reverse links for one isolated experiment run."""

from decimal import Decimal

from src.projects.shared import get_store
from src.evidence.store import EvidenceStore
from .research import explanation, note_reference

METRICS = {
    "candidates": "候选",
    "skipped": "跳过",
    "downgraded": "降档",
    "rejected": "拒绝",
    "canceled": "撤单",
    "full": "完全成交",
    "partial": "部分成交",
    "unfilled": "未成交",
    "pending": "未结",
    "pending_quantity": "未结数量",
    "vwap": "入场加权均价",
    "exit_vwap": "退出加权均价",
    "exit_quantity": "退出量",
    "exit_fills": "退出成交笔数",
    "unused_budget": "未用预算",
    "rounding_quantity": "取整差额",
    "submitted": "提交委托",
    "filled_orders": "有成交的委托",
    "fills": "逐笔成交",
    "planned": "计划量",
    "quantity": "实际成交量",
    "canceled_quantity": "撤余量",
    "fill_rate": "订单成交率 (%)",
    "completion": "目标数量完成率 (%)",
    "notional": "成交金额",
    "maker": "入场 Maker",
    "taker": "入场 Taker",
    "fee_per_10000": "每万元入场手续费",
    "exit_maker": "退出 Maker",
    "exit_taker": "退出 Taker",
    "funding": "净资金费",
    "gross": "已实现毛盈亏",
    "floating": "浮盈变化",
    "opening": "期初财富",
    "closing": "期末财富",
    "wealth_delta": "财富变动",
    "difference": "对账差额",
}


def _display(value) -> str:
    if value is None:
        return "无样本"
    if isinstance(value, str) and len(value.partition(".")[2]) > 10:
        return f"{Decimal(value):.10f}"
    return str(value)


def _timings(events: list[dict]) -> list[str]:
    times: dict[str, dict] = {}
    for event in events:
        if event.get("leg") == "entry":
            times.setdefault(event["order_id"], {}).setdefault(event["kind"], event["time"])
    lines = []
    for order, at in times.items():
        if "arrive" not in at:
            continue
        elapsed = at["arrive"] - at["submit"]
        end = at.get("fill", at.get("cancel"))
        wait = f"{end - at['arrive']} ms" if end is not None else "未撮合"
        lines.append(f"- B · {order} · 委托延迟 {elapsed} ms · 等待分钟收盘 {wait}")
    return lines


def _tables(lines: list[str], result: dict) -> dict:
    citations = {}
    for section, label in (("whole", "整段"), ("paired", "同信号入场")):
        table = result[section]
        lines.extend(["", f"### {label}", "", "| 指标 | A | B | A − B |", "|---|---:|---:|---:|"])
        for field, name in METRICS.items():
            if field in table["A"]:
                values = " | ".join(_display(table[k][field]) for k in ("A", "B", "delta"))
                lines.append(f"| {name} | {values} |")
                if section == "paired" and field in {"fee_per_10000", "completion"}:
                    citations[field] = len("\n".join(lines).splitlines())
    return citations


def _research_notes(lines: list[str], plan: dict, run: dict, comparisons: dict) -> None:
    lines.extend(["", "## 研究依据与反证", plan["evidence"]["scope"]])
    for side, label in (("support", "支持线索"), ("against", "反例")):
        lines.extend(
            f"- {label} · {note_reference(c['revision_id'])} L{c['line']} · {c['text']}" for c in plan["evidence"][side]
        )
    if remarks := explanation(plan["evidence"], comparisons):
        lines.extend(["", "## 解释", *remarks])
    lines.extend(["", *plan["evidence"]["unknown"], "下一步按事件核对未成交原因、有效盘口与资金费结算。"])
    if "original_run_id" in run:
        lines.append(
            f"原运行 {note_reference(run['original_run_id'])} · "
            + ("业务结果一致" if run["status"] == "complete" and run["difference"] is None else "复现未通过")
        )


def render(state: dict, run: dict, archive: dict) -> tuple[str, dict]:
    """Write facts from the verified paths before adding attributed explanations."""
    comparisons = archive["comparisons"]
    citations: dict[str, dict] = {}
    plan = state["plan"]
    lines = [
        f"# {plan['question']}",
        "",
        plan["hypothesis"],
        plan["criteria"],
        "",
        f"方案 {note_reference(state['plan_revision'])} · 冻结 {note_reference(state['freeze_id'])} · "
        f"运行 {note_reference(run['run_id'])}",
        "开发区间离线模拟。金额单位 USDT，费率与完成率之差以百分点计。结论按未舍入值计算。",
        plan["rules"]["模拟"],
        f"延迟 {plan['parameters']['latency_ms']} ms，滑点比例 {plan['parameters']['impact']}，"
        f"分钟参与率 {plan['parameters']['participation']}，Maker {plan['parameters']['maker']}，Taker {plan['parameters']['taker']}。",
    ]
    for base in ("BTC", "ETH"):
        lines.extend(["", f"## {base} · OKX 永续", ""])
        if base not in comparisons:
            lines.extend([f"缺口 · {key} · {value}" for key, value in run["progress"].items() if key.startswith(base)])
            continue
        result = comparisons[base]
        lines.extend(
            [result["verdict"], *result["reasons"], f"配对 {len(result['included'])} · 排除 {len(result['excluded'])}"]
        )
        citations[base] = _tables(lines, result)
        lines.extend(_timings(archive["paths"][base + "-B"]["events"]))
        for row in result["excluded"]:
            lines.append(f"- 排除 {row['signal_id']} · {'、'.join(row['reasons'])}")
        for event in result["anomalies"]:
            lines.append(f"- 待核对 {base}-{event['arm']} #{event['sequence']} · {event['reason']}")
    _research_notes(lines, plan, run, comparisons)
    return "\n".join(lines), citations


def publish(store: EvidenceStore, state: dict, run: dict, result: dict) -> str:
    """Idempotent across a crash between the note and the PostgreSQL publication."""
    plan, project = state["plan"], state["plan"]["project_id"]
    body, metric_lines = render(state, run, result)
    note, _ = get_store().save_note(
        project_id=project,
        subject="P3 · " + note_reference(run["run_id"]),
        source="user",
        data_as_of=run["created_at"],
        content=body,
        run_id=run["run_id"],
        idea_id=state["idea_id"],
        verification_status="unverified",
    )
    inputs: list[dict] = []
    for m in plan["markets"]:
        paths = [key for key, p in result["paths"].items() if p["instrument"] == m["instrument"]]
        if paths:
            inputs.extend(dict(i, paths=paths) for i in m["inputs"])
    source = plan["source"]
    citations = []
    if source.get("snapshot_id"):
        series = store.get(project, source["snapshot_id"])["identity"]["series"]
        start, end = max(series["start"], source["start"]), min(series["end"], source["end"])
        if start < end:
            citations.append(dict(snapshot_id=source["snapshot_id"], start=start, end=end, purpose="citation"))
    for citation in plan["evidence"]["support"] + plan["evidence"]["against"]:
        if "event_id" in citation:
            data = store.get(project, citation["snapshot_id"])
            at = store.records(data)[citation["line"] - 1]["available_at"]
            citations.append(dict(snapshot_id=data["id"], start=at, end=at + 1, purpose="citation"))
    links = dict(
        version=1,
        status=run["status"],
        experiment_id=state["experiment_id"],
        revision=state["revision"],
        freeze_id=state["freeze_id"],
        fingerprint=state["fingerprint"],
        run_id=run["run_id"],
        original_run_id=run.get("original_run_id"),
        report_revision=note.revision_id,
        report_hash=note.identity_hash,
        metric_lines=metric_lines,
        inputs=inputs,
        citations=citations,
        source_reference=source.get("filed_reference", ""),
        cutoff=plan["markets"][0]["end"],
    )
    return store.register_experiment(project, links, result)
