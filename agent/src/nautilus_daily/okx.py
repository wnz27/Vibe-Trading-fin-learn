"""Public BTC swap observations. All timestamps at this boundary are UTC milliseconds."""

import json
from datetime import date
from decimal import Decimal
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .contract import Record, require, start

INSTRUMENT = "BTC-USDT-SWAP"
HOUR = 3600000
DAY = 24 * HOUR
FILTERS = dict(
    instId=INSTRUMENT,
    state="live",
    ctType="linear",
    settleCcy="USDT",
    ctValCcy="BTC",
    ctVal="0.01",
    ctMult="1",
    tickSz="0.1",
    lotSz="0.01",
    minSz="0.01",
    maxMktSz="35000",
)
TICK = Decimal(FILTERS["tickSz"])
CONTRACT = Decimal(FILTERS["ctVal"])
STEP = CONTRACT * Decimal(FILTERS["lotSz"])


def fetch(endpoint: str, **params) -> list:
    """Read public data only, without account configuration or credentials."""
    query = urlencode(dict(instId=INSTRUMENT, **params))
    request = Request(
        f"https://www.okx.com/api/v5/{endpoint}?{query}",
        headers={"User-Agent": "Vibe-Trading/1.0 (public market research)"},
    )
    with urlopen(request, timeout=15) as response:
        body = json.load(response)
    require(body["code"] == "0", f"OKX {endpoint} 请求失败")
    return body["data"]


def _trade_units(contracts: Decimal, volume: Decimal, prices: tuple[Decimal, ...]) -> None:
    require(volume == contracts * CONTRACT and volume % STEP == 0, "成交量单位不一致")
    require(all(price % TICK == 0 for price in prices), "成交价格精度错误")


def _closed(row: list, stamp: int, period: int, mark: bool) -> list:
    require(len(row) == (6 if mark else 9) and row[-1] == "1", "K 线未确认")
    require(int(row[0]) == stamp, f"K 线不连续 {stamp}")
    volume = "0" if mark else row[6]  # BTC, not contracts
    o, high, low, c, v = map(Decimal, [*row[1:5], volume])
    require(all(x.is_finite() for x in (o, high, low, c, v)), "行情非有限数")
    require(0 < low <= min(o, c) <= max(o, c) <= high and v >= 0, "行情范围无效")
    if not mark:
        _trade_units(Decimal(row[5]), v, (o, high, low, c))
    return [stamp + period, *row[1:5], volume]


def candles(begin: int, end: int, bar: str, *, mark: bool = False) -> list:
    """Enforce a complete descending grid before returning ascending closed candles."""
    endpoint = "market/history-mark-price-candles" if mark else "market/history-candles"
    period = {"1m": 60000, "1H": HOUR}[bar]
    result = []
    while end > begin:
        page = fetch(endpoint, bar=bar, after=end, limit=100 if mark else 300)
        require(page, f"缺少行情 {end}")
        for row in page:
            if int(row[0]) < begin:
                require(end == begin, "行情缺少开始边界")
                break
            end -= period
            result.append(_closed(row, end, period, mark))
    return result[::-1]


def settlements(begin: int) -> list:
    """Require actual eight-hour settlements including both day boundaries."""
    rows = fetch("public/funding-rate-history", after=begin + DAY + 1, limit=4)
    result = []
    for stamp, row in zip(range(begin, begin + DAY + 1, 8 * HOUR), reversed(rows), strict=True):
        require(row["instId"] == INSTRUMENT and int(row["fundingTime"]) == stamp, "资金费时间错误")
        require(Decimal(row["realizedRate"]).is_finite(), "资金费率无效")
        result.append([stamp, row["realizedRate"]])
    return result


def quote(hour: int) -> list:
    """Only a book observed in the first minute after an hourly decision is eligible."""
    (book,) = fetch("market/books", sz=1)
    stamp = int(book["ts"])
    bid, ask = book["bids"][0][0], book["asks"][0][0]
    require(hour < stamp < hour + 60000, "盘口不在决策后的首分钟")
    require(0 < Decimal(bid) < Decimal(ask), "盘口无效")
    require(all(Decimal(p) % TICK == 0 for p in (bid, ask)), "盘口价格精度错误")
    return [stamp, bid, ask, "OKX"]


def snapshot(day: date, first: date) -> Record:
    """Freeze one research day and acquire indicator warmup only once."""
    (item,) = fetch("public/instruments", instType="SWAP")
    require(FILTERS.items() <= item.items(), "OKX 合约规格变化，请另建序列")
    begin = int(start(day).timestamp()) * 1000
    return dict(
        day=str(day),
        instrument=item,
        funding=settlements(begin),
        warmup=candles(begin - 90 * DAY, begin, "1H") if day == first else [],
        trades=candles(begin, begin + DAY, "1m"),
        marks=candles(begin, begin + DAY, "1m", mark=True),
    )
