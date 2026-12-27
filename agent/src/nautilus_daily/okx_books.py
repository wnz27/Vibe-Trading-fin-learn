"""Read hourly swap BBOs from OKX's public one-second L2 archives."""

import json
import tarfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from http.client import IncompleteRead
from tempfile import TemporaryFile
from urllib.request import Request, urlopen

from . import okx
from .contract import Record, require, start

CHUNK = 4 * 1024 * 1024


def _part(url: str, tag: str, size: int, offset: int) -> bytes:
    end = min(offset + CHUNK, size) - 1
    span = f"{offset}-{end}"
    request = Request(url, headers={"Range": f"bytes={span}", "If-Match": tag})
    with urlopen(request, timeout=60) as response:
        headers = response.headers
        require(headers["ETag"] == tag and headers["Content-Range"] == f"bytes {span}/{size}", "盘口分段不匹配")
        data = response.read()
        require(len(data) == end - offset + 1, "盘口分段不完整")
        return data


def _download(url: str, output) -> None:
    with urlopen(Request(url, method="HEAD"), timeout=60) as response:
        size = int(response.headers["Content-Length"])
        tag = response.headers["ETag"]

    def fetch(offset: int) -> bytes:
        try:
            return _part(url, tag, size, offset)
        except (IncompleteRead, OSError):
            return _part(url, tag, size, offset)

    with ThreadPoolExecutor(max_workers=4) as pool:
        for part in pool.map(fetch, range(0, size, CHUNK)):
            output.write(part)
    output.seek(0)


def _best(rows: list[Record], side: str) -> Decimal:
    levels = set()
    for row in rows:
        for price, size, *_ in row[side]:
            value, amount = Decimal(price), Decimal(size)
            require(amount >= 0, "盘口数量无效")
            if amount:
                levels.add(value)
            else:
                levels.discard(value)
    require(levels, "盘口缺少报价")
    return max(levels) if side == "bids" else min(levels)


def _quote(snapshot: Record, lines, hour: int, instrument: Record) -> list:
    rows = [snapshot]
    stamp = int(snapshot["ts"])
    if stamp == hour:
        # An exact-hour snapshot predates execution. Apply only its immediate successor.
        change = json.loads(next(lines))
        stamp = int(change["ts"])
        require(change["action"] == "update" and hour < stamp < hour + 2000, "缺少整点后首条增量")
        rows.append(change)
    require(all(r["instId"] == instrument["symbol"] for r in rows), "盘口合约错误")
    bid, ask = _best(rows, "bids"), _best(rows, "asks")
    require(0 < bid < ask, "盘口无效")
    tick = Decimal(instrument["price_step"])
    require(bid % tick == ask % tick == 0, "盘口价格精度错误")
    return [stamp, str(bid), str(ask), "OKX"]


def _snapshots(lines, begin: int, opening: bool, instrument: Record) -> Record:
    quotes = {}
    for line in lines:
        if b'"snapshot"' not in line:
            continue
        row = json.loads(line)
        stamp = int(row["ts"])
        require(begin <= stamp < begin + okx.DAY and row["action"] == "snapshot", "盘口日期或类型错误")
        hour = stamp - stamp % okx.HOUR
        if stamp < hour + 60000 and str(hour) not in quotes:
            quotes[str(hour)] = _quote(row, lines, hour, instrument)
        if opening:
            break
    return quotes


def history(day: date, *, opening: bool = False, instrument: Record = okx.DEFAULT) -> Record:
    """Stream one UTC archive without unpacking exchange-supplied paths to disk."""
    okx.check_swap(instrument)
    name = f"{instrument['symbol']}-L2orderbook-5000lv-{day}"
    url = f"https://static.okx.com/cdn/okx/match/orderbook/pro/L2/5000lv/daily/{day:%Y%m%d}/{name}.tar.gz"
    with urlopen(url, timeout=60) if opening else TemporaryFile() as response:
        if not opening:
            _download(url, response)
        return _read(response, name, day, opening, instrument)


def _read(response, name: str, day: date, opening: bool, instrument: Record) -> Record:
    with tarfile.open(fileobj=response, mode="r|gz") as tar:
        item = tar.next()
        require(item and item.isfile() and item.name == f"{name}.data", "盘口归档文件错误")
        assert item is not None
        lines = tar.extractfile(item)
        assert lines is not None
        with lines:
            return _snapshots(lines, int(start(day).timestamp()) * 1000, opening, instrument)
