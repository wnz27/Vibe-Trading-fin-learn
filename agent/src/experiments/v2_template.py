"""Approved development strategy settings, shared with the isolated v2 process."""

import re
from decimal import Decimal

DEFAULTS = dict(
    capital="50000",
    budget="3030",
    parts=5,
    volume="2",
    body="0.60",
    take="0.035",
    maker="0.00014",
    taker="0.0004",
    impact="0",
    participation="0.05",
    latency_ms=200,
)
RULES = {
    "模板": "OKX 分份动量 v1 · BTC、ETH USDT 本位永续 · UTC 开盘 [起点, 终点)，开发区间 ≤245 天",
    "资金": "capital USDT 分 parts 份，交易 1 份，15 倍杠杆、预留 1.5%、维持保证金 0.5%、敞口 ≤ 账户权益 35 倍。每次 budget USDT，不足则跳过。结清后低于 0.15 份补至 1 份，储备不足停止。达 3 份提走超额。",
    "方向": "从 UTC 零点起算，90 天小时预热。日收高于上升 EMA20 且收于上半区做多，低于下降 EMA20 或前收高于均线且阴线收破前三日低点做空。",
    "脉冲": "小时量 ≥ 前 20 小时均量 × volume，实体 ≥ 振幅 × body 且 ≥ 前 ATR14 × 多 1 / 空 1.2。参数固定，不按收益或信号数调整。",
    "确认": "随后第 2–5 小时平均振幅 ≤ 脉冲的 65%，顺向收盘不弱于脉冲且突破此前确认窗收盘，做多要求至少半数阳线。反向刺穿实体 38.2% 或空头收回 20% 失效。",
    "过滤": "最近两根 4h 阴线上影 ≥ 2 倍实体禁多，下影 ≥ 2.5 倍且量 ≥ 前 20 根均量两倍禁空。最新可见费率 × 方向 ≥ 0.03% 禁入，持仓中或有未结单跳过。",
    "时钟": "同刻费率、日、4h、小时、分钟、标记价。收盘确认后 1 小时内首条可见买卖一提交，latency_ms 毫秒到达，首根开盘不早于到达的分钟线开始撮合。",
    "A": "三档等额 Post Only，首档多买一空卖一，余档收盘 ∓ 0.15 / 0.30 × ATR14。按首档至少 10 / 5 / 1 步和合约约束降档，买下卖上对齐，数量向下。提交 2h 或退出撤余。",
    "B": "多卖一空买一折算，数量向下。单笔市价 IOC，首根完整分钟收盘撮合一次，模拟两份同价流动性（首份 40% 向下取整），余量取消。",
    "退出": "首笔成交后按实际数量与均价止损 2.5%、止盈 take 比例、最长持有 24h。期末不强平，标记价估值。",
    "模拟": "maker、taker 为成交额费率，impact 为主动成交不利滑点比例。入场可用分钟量 × participation，穿价才成交，触价不保证成交。开盘后先近端极值再远端、收盘。无真实排队或深度保证。",
    "资金费": "冻结 OKX 资金费 · 00/08/16 UTC 结算，(起点, 终点]，净收为正，按实际可用时刻参与过滤。",
}


def validate(parameters: dict) -> None:
    """Only expose typed numerical inputs with bounded, exchange-safe precision."""
    if not isinstance(parameters, dict) or parameters.keys() != DEFAULTS.keys():
        raise ValueError("参数与模板不匹配")
    for key, default in DEFAULTS.items():
        value = parameters[key]
        if type(value) is not type(default):
            raise ValueError(f"{key} 类型错误")
        if isinstance(value, str):
            _decimal_parameter(key, value)
    if not 1 <= parameters["parts"] <= 100 or not 1 <= parameters["latency_ms"] < 60000:
        raise ValueError("本金份数需为 1–100，延迟需为 1–59999 毫秒")
    if Decimal(parameters["capital"]) * 10**8 % parameters["parts"]:
        raise ValueError("每份本金须精确到 USDT 最小单位")


def _decimal_parameter(key: str, value: str) -> None:
    if not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,8})?", value):
        raise ValueError(f"{key} 需为非负十进制数")
    amount = Decimal(value)
    if key not in ("maker", "taker", "impact") and not amount:
        raise ValueError(f"{key} 必须大于零")
    if key in ("take", "impact") and amount >= 1:
        raise ValueError(f"{key} 比例须低于 1")
    if key not in ("capital", "budget", "volume") and amount > 1:
        raise ValueError(f"{key} 比例不可超过 1")
