"""Public linear swap observations. All timestamps at this boundary are UTC milliseconds."""

import json
import re
from datetime import date
from decimal import Decimal
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .contract import Record, digest, number, require, start

# Original P1 binding. Only series without an explicit instrument use these filters.
INSTRUMENT = "BTC-USDT-SWAP"
HOUR = 3600000
DAY = 24 * HOUR
BAR_MS = {"1m": 60000, "1H": HOUR}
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


def definition(filters: Record) -> Record:
    """Register the trading rules from an OKX public instruments response."""
    base, quote, symbol = filters["ctValCcy"], filters["settleCcy"], filters["instId"]
    require(
        re.fullmatch(r"[A-Z0-9]{2,16}", base)
        and quote == "USDT"
        and symbol == f"{base}-{quote}-SWAP"
        and filters["state"] == "live"
        and filters["ctType"] == "linear"
        and filters["ctMult"] == "1",
        "OKX 合约标识或类型不符",
    )
    face, tick, lot, minimum, maximum = (Decimal(filters[k]) for k in ("ctVal", "tickSz", "lotSz", "minSz", "maxMktSz"))
    require(all(n.is_finite() and n > 0 for n in (face, tick, lot, minimum, maximum)), "OKX 合约规格无效")
    require(minimum <= maximum and minimum % lot == maximum % lot == 0, "OKX 合约数量步长错误")
    return dict(
        id=f"{symbol}.OKX",
        name=symbol,
        symbol=symbol,
        venue="OKX",
        product="perpetual",
        base=base,
        quote=quote,
        unit=base,
        raw_unit="contracts",
        multiplier=number(face),
        price_step=number(tick),
        size_step=number(face * lot),
        min_size=number(face * minimum),
        max_size=number(face * maximum),
        timezone="UTC",
        calendar="UTC-24x7",
        version=digest({key: filters[key] for key in FILTERS}),
    )


DEFAULT = definition(FILTERS)


def check_swap(instrument: Record) -> None:
    """Reject incompatible identities before issuing any public data request."""
    base = instrument["base"]
    symbol = f"{base}-USDT-SWAP"
    require(
        re.fullmatch(r"[A-Z0-9]{2,16}", base)
        and instrument["product"] == "perpetual"
        and instrument["venue"] == "OKX"
        and instrument["id"] == f"{symbol}.OKX"
        and instrument["symbol"] == symbol
        and instrument["quote"] == "USDT"
        and instrument["unit"] == base
        and instrument["raw_unit"] == "contracts"
        and instrument["timezone"] == "UTC",
        "OKX 合约标识或类型不符",
    )


def fetch(endpoint: str, *, instId: str = INSTRUMENT, **params: str | int) -> list:
    """Read public data only, without account configuration or credentials."""
    query = urlencode(dict(instId=instId, **params))
    request = Request(
        f"https://www.okx.com/api/v5/{endpoint}?{query}",
        headers={"User-Agent": "Vibe-Trading/1.0 (public market research)"},
    )
    with urlopen(request, timeout=15) as response:
        body = json.load(response)
    require(body["code"] == "0", f"OKX {endpoint} 请求失败")
    return body["data"]


def _closed(row: list, stamp: int, mark: bool, instrument: Record) -> Record:
    require(len(row) == (6 if mark else 9) and row[-1] == "1", "K 线未确认")
    require(int(row[0]) == stamp, f"K 线不连续 {stamp}")
    o, high, low, c = map(Decimal, row[1:5])
    require(all(x.is_finite() for x in (o, high, low, c)), "行情非有限数")
    require(0 < low <= min(o, c) <= max(o, c) <= high, "行情范围无效")
    if not mark:
        raw, volume = Decimal(row[5]), Decimal(row[6])
        require(
            raw.is_finite()
            and volume.is_finite()
            and volume >= 0
            and volume == raw * Decimal(instrument["multiplier"])
            and volume % Decimal(instrument["size_step"]) == 0,
            "成交量单位不一致",
        )
        require(all(p % Decimal(instrument["price_step"]) == 0 for p in (o, high, low, c)), "成交价格精度错误")
    return dict(
        time=stamp,
        open=row[1],
        high=row[2],
        low=row[3],
        close=row[4],
        confirmed=True,
        raw_volume=None if mark else row[5],
        volume=None if mark else row[6],
    )


def market_rows(instrument: Record, begin: int, end: int, *, bar: str = "1m", mark: bool = False) -> list[Record]:
    """Collect a full opening-time grid for publication, retaining source quantities."""
    check_swap(instrument)
    endpoint = "market/history-mark-price-candles" if mark else "market/history-candles"
    period = BAR_MS[bar]
    require(begin < end and begin % period == end % period == 0, "行情区间不匹配")
    result = []
    while end > begin:
        page = fetch(endpoint, instId=instrument["symbol"], bar=bar, after=end, limit=100 if mark else 300)
        require(page, f"缺少行情 {end}")
        for row in page:
            if int(row[0]) < begin:
                require(end == begin, "行情缺少开始边界")
                break
            end -= period
            result.append(_closed(row, end, mark, instrument))
    return result[::-1]


def candles(
    begin: int, end: int, bar: str, *, mark: bool = False, instrument: Record = DEFAULT, contracts: list | None = None
) -> list:
    """Retain P1's close-stamped tuple format and a separate original volume column."""
    rows = market_rows(instrument, begin, end, bar=bar, mark=mark)
    period = BAR_MS[bar]
    if contracts is not None:
        contracts.extend(r["raw_volume"] for r in rows)
    return [[r["time"] + period, r["open"], r["high"], r["low"], r["close"], r["volume"] or "0"] for r in rows]


def settlements(begin: int, instrument: Record = DEFAULT) -> list:
    """Require actual eight-hour settlements including both day boundaries."""
    rows = fetch("public/funding-rate-history", instId=instrument["symbol"], after=begin + DAY + 1, limit=4)
    result = []
    for stamp, row in zip(range(begin, begin + DAY + 1, 8 * HOUR), reversed(rows), strict=True):
        require(row["instId"] == instrument["symbol"] and int(row["fundingTime"]) == stamp, "资金费时间错误")
        require(Decimal(row["realizedRate"]).is_finite(), "资金费率无效")
        result.append([stamp, row["realizedRate"]])
    return result


def quote(hour: int, instrument: Record = DEFAULT) -> list:
    """Only a book observed in the first minute after an hourly decision is eligible."""
    (book,) = fetch("market/books", instId=instrument["symbol"], sz=1)
    stamp = int(book["ts"])
    bid, ask = book["bids"][0][0], book["asks"][0][0]
    require(hour < stamp < hour + 60000, "盘口不在决策后的首分钟")
    require(0 < Decimal(bid) < Decimal(ask), "盘口无效")
    require(all(Decimal(p) % Decimal(instrument["price_step"]) == 0 for p in (bid, ask)), "盘口价格精度错误")
    return [stamp, bid, ask, "OKX"]


def snapshot(day: date, first: date, instrument: Record = DEFAULT) -> Record:
    """Freeze one research day and acquire indicator warmup only once."""
    (item,) = fetch("public/instruments", instId=instrument["symbol"], instType="SWAP")
    require(definition(item) == instrument, "OKX 合约规格变化，请另建序列")
    begin = int(start(day).timestamp()) * 1000
    raw: Record = {"warmup": [], "trades": []}
    return dict(
        day=str(day),
        instrument=item,
        contracts=raw,
        funding=settlements(begin, instrument),
        warmup=(
            candles(begin - 90 * DAY, begin, "1H", instrument=instrument, contracts=raw["warmup"])
            if day == first
            else []
        ),
        trades=candles(begin, begin + DAY, "1m", instrument=instrument, contracts=raw["trades"]),
        marks=candles(begin, begin + DAY, "1m", mark=True, instrument=instrument),
    )
