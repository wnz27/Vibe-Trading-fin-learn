"""Render validated fields locally. Model output is a selection of supported explanations."""

import json
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal, localcontext
from typing import NotRequired, TypedDict

from .contract import BALANCE, DIAGNOSTIC, VALUATION, Record, digest, number, require


MODEL_TIMEOUT_SECONDS = 45


class ReviewEntry(TypedDict):
    """Local filing payload persisted before saving a project note."""

    project_id: str
    job: str
    research_date: str
    manual: bool
    run_now: NotRequired[bool]
    checked_at: str
    generated_at: str
    summary: Record | None
    previous: str | None
    fingerprint: str
    choices: list[str]
    error: str
    reason: str
    outcome: str
    local_rules: NotRequired[bool]
    project_revision: NotRequired[str]


def _connection(settings: dict[str, str]):
    from src.providers.registry import get_provider_capabilities
    from src.providers.selection import configured_selection, validate_model_selection
    selection = configured_selection(settings)
    require(
        get_provider_capabilities(selection.provider).backend
        in ("openai_compatible", "anthropic", "deepseek"),
        "请先配置可用的对话模型或选择仅事实版",
    )
    _, config = validate_model_selection(selection.to_dict(), settings=settings)
    pin = f"{config.provider}/{config.model} · {digest({'url': config.base_url})[:12]}"
    return pin, config


def saved_pin() -> str:
    """Only an explicitly saved API connection can activate daily model access."""
    from src.providers.settings import SettingsStore

    store = SettingsStore()
    try:
        if not store.path.is_file():
            return ""
        pin, config = _connection(store.read())
        return pin if config.api_key else ""
    except (OSError, ValueError, RuntimeError):
        return ""


def authorized_model() -> tuple[str, Callable[[Record], str]]:
    """Pin the configured model and endpoint. Exclude agents and tool-capable CLI sessions."""
    from src.providers.settings import current_settings

    pin, config = _connection(current_settings())

    def choose(facts: Record) -> str:
        from src.config.accessor import get_env_config
        from src.product.tool_policy import ToolPolicy
        from src.providers.chat import ChatLLM

        options = config.options.model_copy(
            update={"max_retries": 0, "timeout_seconds": MODEL_TIMEOUT_SECONDS}
        )
        client = ChatLLM(
            policy=ToolPolicy.from_config(get_env_config()),
            snapshot=replace(config, options=options),
        )
        try:
            reply = client.chat(
                [
                    {
                        "role": "user",
                        "content": "从候选解释中选出最能说明当日财富变动的 1 至 3 项，按复查价值排序。只返回对应键的 JSON 字符串数组。"
                        + json.dumps(facts, ensure_ascii=False),
                    }
                ],
                timeout=MODEL_TIMEOUT_SECONDS,
            )
            if (
                reply.has_tool_calls
                or reply.content_filter_triggered
                or reply.finish_reason not in ("stop", "end_turn")
                or not isinstance(reply.content, str)
            ):
                return ""
            return reply.content
        finally:
            client.close()

    return pin, choose


def _options(data: Record) -> dict[str, tuple[str, str]]:
    with localcontext() as ctx:
        ctx.prec = 96
        floating = Decimal(data["closing"]["floating"]) - Decimal(
            data["opening"]["floating"]
        )
    if data["fills"]:
        execution = (
            f'提交 {data["submitted"]} 笔（`submitted`），逐笔成交 {data["fills"]} 次（`fills`）。一次提交可分多笔成交。',
            "用事件序号核实每笔成交与当时盘口，未核实时不推断真实成交。",
        )
    else:
        execution = (
            "成交为零（`fills`），无法仅凭成交次数判断当日盈亏。",
            "核对是否有跨日持仓，并检查浮盈变化和实际入账的资金费。",
        )
    result = {"execution": execution}
    if floating:
        result["floating"] = (
            f"浮盈变化为 {number(floating)} USDT（`closing.floating − opening.floating`）。期初浮盈已计入期初财富，不能重复计入今日收益。",
            "核对两端标记价，摘要无法证明盘中估值轨迹。",
        )
    funding = Decimal(data["funding"])
    if funding:
        result["funding"] = (
            f'当日实际{"支付" if funding.is_signed() else "收取"}资金费 {data["funding"].lstrip("-")} USDT（`funding`）。费率更新本身不改变财富。',
            "对照结算事件确认入账时间和方向，摘要未列各次费率。",
        )
    if Decimal(data["maker"]) or Decimal(data["taker"]):
        result["fees"] = (
            f'当日扣除 Maker 费用 {data["maker"]} 和 Taker 费用 {data["taker"]} USDT（`maker`、`taker`）。平仓毛利尚未扣除这些费用。',
            "按成交角色复核费率，汇总费用无法确定各笔成本。",
        )
    if Decimal(data["topup"]) or Decimal(data["withdrawn"]):
        result["transfers"] = (
            f'补份 {data["topup"]} 和提现 {data["withdrawn"]} USDT（`topup`、`withdrawn`）只改变余额分布，不计入策略损益。',
            "对照划转前后余额，摘要无法确认每笔处理时延。",
        )
    return result


def local_choices(data: Record) -> list[str]:
    """Prefer actual valuation and cash movements over generic execution context."""
    options = _options(data)
    return [key for key in ("floating", "funding", "fees", "transfers", "execution") if key in options][:3]


def _facts(data: Record) -> Record:
    fields = ("fills", "submitted", "gross", "maker", "taker", "funding", "topup", "withdrawn", "wealth_delta")
    facts = {key: data[key] for key in fields}
    for name in ("opening", "closing"):
        facts[name] = {key: data[name][key] for key in BALANCE if key in data[name]}
    return facts


def explain(data: Record, pin: str) -> tuple[list[str], str]:
    """Return only grounded explanation IDs, never a model-generated number or claim."""
    if not pin:
        return [], "未授权模型解释"
    try:
        current, choose = authorized_model()
        if current != pin:
            return [], "模型授权已变化"
        facts = _facts(data)
        options = _options(facts)
        raw = choose(dict(facts=facts, choices=options))
    except Exception:
        return [], "模型未返回可核实结果，请先核对请求记录"
    return _checked_choices(raw, options)


def _checked_choices(raw: str, options: dict[str, tuple[str, str]]) -> tuple[list[str], str]:
    try:
        keys = json.loads(raw)
        if (
            isinstance(keys, list)
            and 1 <= len(keys) <= 3
            and all(isinstance(k, str) and k in options for k in keys)
            and len(set(keys)) == len(keys)
        ):
            return keys, ""
    except (ValueError, TypeError, RecursionError):
        pass
    return [], "模型输出未通过证据核验"


def _activity_lines(data: Record, entry: ReviewEntry) -> list[str]:
    day = entry["research_date"]
    lines = [f'分钟点 {data["minute_count"]}，对账差额 {data["difference"]} USDT。']
    if entry.get("local_rules"):
        lines.append("本地规则解释，未调用模型。")
    if entry["error"]:
        lines.append(f'仅事实版 · {entry["error"]}，解释缺失。')
    lines += [
        "",
        "## 活动与财富对账（USDT）",
        f'信号 {data["signals"]} · 提交 {data["submitted"]} · 成交 {data["fills"]} · 平仓 {data["closed"]} · 胜率（比例）{data["win_rate"] or "无样本"}',
        "",
        "| 时点 | 场内权益 | 储备 | 累计提现 | 浮盈 | 总财富 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for key, label in (("opening", "期初"), ("closing", "期末")):
        lines.append(
            f"| {label} | " + " | ".join(data[key][k] for k in BALANCE) + " |"
        )
    lines += [
        "",
        f'补份 {data["topup"]} · 提现 {data["withdrawn"]}（内部划转）',
        f'净变动 **{data["wealth_delta"]}** = 毛盈亏 {data["gross"]} + 浮盈变化（{data["closing"]["floating"]} − {data["opening"]["floating"]}）'
        f' − Maker {data["maker"]} − Taker {data["taker"]} + 资金费（{data["funding"]}）',
        "",
        "## 值得复查的变化" if entry["choices"] else "## 解释缺失",
    ]
    options = _options(data)
    lines.extend(f"- {day} UTC · {options[k][0]}" for k in entry["choices"])
    lines += ["", "## 待验证问题"]
    lines.extend(f"- {options[k][1]}" for k in entry["choices"])
    if not entry["choices"]:
        lines.append("核对原始凭据，确认模型请求状态后可补充解释。")
    return lines


def _gap_lines(data: Record, entry: ReviewEntry) -> list[str]:
    day = entry["research_date"]
    interval = f'{data["gap_start"]} 至 {data["gap_end"]}' if data else f"{day} UTC 全日"
    affected = (
        "分钟覆盖、估值和盈亏归因"
        if data.get("affected") == VALUATION
        else "活动、估值、胜率及盈亏归因"
    )
    return [
        f'缺口 · {entry["error"]}。最后检查 {entry["checked_at"]}。',
        f"影响区间 {interval}。{affected}无法核实。",
        f"核对来源结束登记、发布目录与读取权限，修复后在 Automations 选择 {day} 补报。",
    ]


def _evidence_lines(data: Record, entry: ReviewEntry) -> list[str]:
    day = entry["research_date"]
    lines = ["", "## 证据索引", f'任务 `{entry["job"]}` · 研究日 {day} UTC']
    if data:
        lines += [
            f'区间 ({data["period_start"]}, {data["period_end"]}] · 发布 {data["published_at"]}',
            f'输入 r{data["revision"]} · 指纹 `{entry["fingerprint"]}`',
        ]
        if data["run_id"]:
            span = data["event_range"]
            lines += [
                f'运行 `{data["run_id"]}` · 路径 `{data["path_id"]}` · 事件 '
                + (
                    f"{span[0]}–{span[1]}"
                    if span
                    else ("未知" if data["status"] == "gap" else "无")
                ),
                f'引擎 {data["engine_version"]} · 冻结 `{data["freeze_id"]}`',
            ]
    return lines


def _mode(binding: Record, entry: ReviewEntry) -> str:
    if binding["mode"] == "diagnostic":
        return "历史诊断模拟"
    if entry.get("run_now"):
        return "手动模拟"
    return "历史补报 · 模拟" if entry["manual"] else "每日模拟"


def render(binding: Record, entry: ReviewEntry) -> str:
    """Produce the exact Markdown saved by Projects and exported by Reports."""
    data = entry["summary"] or {}
    day = entry["research_date"]
    if binding.get("pending"):
        return "\n".join([
            f'# {day} UTC｜{binding["series_id"]} · 正式来源待接入 · 待核实',
            f'数据截止 未知 · 生成 {entry["generated_at"]}',
            "",
            "## 数据质量",
            *_gap_lines({}, entry),
            "正式来源须由项目所有者重新预览并确认后才能读取。未调用模型。",
            *_evidence_lines({}, entry),
        ])
    lines = [
        f'# {day} UTC｜{binding["path_id"]} · {_mode(binding, entry)} · 待核实',
        "",
        f'来源 {binding["source_task"]} · 序列 {binding["series_id"]} · 策略版本 `{binding["strategy_version"]}`',
        f'数据截止 {data.get("data_as_of") or "未知"} · 生成 {entry["generated_at"]}',
        "",
        "## 数据质量",
    ]
    if binding["mode"] == "diagnostic":
        lines.extend(data.get("warnings", [DIAGNOSTIC]))
    if entry.get("previous"):
        lines.append(
            f'[前版 `{entry["previous"]}`](/projects/{entry["project_id"]}?note={entry["previous"]}) · {entry["reason"]}'
        )
    if entry["outcome"] == "gap":
        lines.extend(_gap_lines(data, entry))
    else:
        lines.extend(_activity_lines(data, entry))
    lines.extend(_evidence_lines(data, entry))
    return "\n".join(lines)
