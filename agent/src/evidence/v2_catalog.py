"""Isolated Nautilus v2 entry point. Never import in the Vibe interpreter."""

import json
import sys
from decimal import Decimal
from pathlib import Path

from nautilus_trader.backtest import BacktestEngine, BacktestEngineConfig
from nautilus_trader.common import DataActor
from nautilus_trader.execution import FixedFeeModel
from nautilus_trader.model import (
    AccountType,
    Bar,
    BarType,
    CryptoPerpetual,
    Currency,
    Equity,
    InstrumentId,
    Money,
    OmsType,
    Price,
    Quantity,
    Symbol,
)
from nautilus_trader.persistence import ParquetDataCatalog

MS = 1_000_000
INTERVALS = {"1m": "1-MINUTE", "1h": "1-HOUR", "1d": "1-DAY"}


def _instrument(spec: dict) -> CryptoPerpetual | Equity:
    iid = InstrumentId.from_str(spec["id"])
    symbol = Symbol(spec["symbol"])
    quote = Currency.from_str(spec["quote"])
    tick = Price.from_str(spec["price_step"])
    if spec["product"] == "equity":
        return Equity(iid, symbol, quote, tick.precision, tick, 0, 0)
    step = Quantity.from_str(spec["size_step"])
    return CryptoPerpetual(
        iid,
        symbol,
        Currency.from_str(spec["base"]),
        quote,
        quote,
        False,
        tick.precision,
        step.precision,
        tick,
        step,
        0,
        0,
        min_quantity=Quantity.from_str(spec["min_size"]) if spec.get("min_size") else None,
        max_quantity=Quantity.from_str(spec["max_size"]) if spec.get("max_size") else None,
    )


def _bar_type(item, series: dict) -> BarType:
    price = "MARK" if series["price_type"] == "mark" else "LAST"
    return BarType.from_str(f"{item.id}-{INTERVALS[series['interval']]}-{price}-EXTERNAL")


def load(path: Path, instrument: dict, series: dict) -> tuple[CryptoPerpetual | Equity, list[Bar]]:
    """Return only the declared native instrument and its exact external series."""
    catalog = ParquetDataCatalog(str(path / "catalog"))
    (item,) = catalog.instruments()
    if item.to_dict() != _instrument(instrument).to_dict():
        raise ValueError("instrument round trip mismatch")
    return item, catalog.query_bars([str(_bar_type(item, series))])


def _write(path: Path, instrument: dict, series: dict, rows: list[dict]) -> None:
    folder = path / "catalog"
    folder.mkdir()
    catalog = ParquetDataCatalog(str(folder))
    item = _instrument(instrument)
    catalog.write_instruments([item])
    bar_type = _bar_type(item, series)
    if rows:
        catalog.write_bars(
            [
                Bar(
                    bar_type,
                    *(Price.from_str(row[k]) for k in ("open", "high", "low", "close")),
                    Quantity.from_str(row["volume"] or "0"),
                    row["time"] * MS,
                    row["close_time"] * MS,
                )
                for row in rows
            ]
        )


def values(bar: Bar, mark: bool = False) -> dict:
    """Preserve the native decimal precision observed by a v2 callback."""
    return dict(
        time=bar.ts_event // MS,
        close_time=bar.ts_init // MS,
        open=str(bar.open),
        high=str(bar.high),
        low=str(bar.low),
        close=str(bar.close),
        volume=None if mark else str(bar.volume),
    )


class _Recorder(DataActor):
    """Listen to delivered bars only. No strategy or execution callbacks."""

    bar_type: BarType
    received: list[dict]
    mark: bool

    def on_start(self) -> None:
        self.subscribe_bars(self.bar_type)

    def on_bar(self, bar: Bar) -> None:
        self.received.append(values(bar, self.mark))


def _replay(item, bars: list[Bar], mark: bool) -> list[dict]:
    if not bars:
        return []
    actor = _Recorder()
    actor.bar_type = bars[0].bar_type
    actor.mark = mark
    actor.received = []
    engine = BacktestEngine(BacktestEngineConfig(bypass_logging=True, run_analysis=False))
    try:
        engine.add_venue(
            venue=item.venue,
            oms_type=OmsType.NETTING,
            account_type=AccountType.MARGIN,
            starting_balances=[Money.from_decimal_exact(Decimal(1), item.quote_currency)],
            fee_model=FixedFeeModel(Money.from_decimal_exact(Decimal(0), item.quote_currency)),
            bar_execution=False,
            trade_execution=False,
            frozen_account=True,
        )
        engine.add_instrument(item)
        engine.add_actor(actor)
        engine.add_data(bars)
        engine.run()
        return actor.received
    finally:
        engine.dispose()


def run(
    path: Path, instrument: dict, series: dict, rows: list[dict] | None = None, replay: list[int] | None = None
) -> dict:
    """Write or read a local Catalog and optionally observe a read-only replay."""
    if rows is not None:
        _write(path, instrument, series, rows)
    item, bars = load(path, instrument, series)
    mark = series["price_type"] == "mark"
    result = {"bars": [values(b, mark) for b in bars]}
    if replay is not None:
        opens = set(replay)
        selected = [b for b in bars if b.ts_event // MS in opens]
        try:
            result["engine"] = _replay(item, selected, mark)
        except Exception:
            result.update(engine=[], engine_error="v2 replay failed")
    return result


if __name__ == "__main__":
    print(json.dumps(run(Path(sys.argv[1]), **json.load(sys.stdin)), separators=(",", ":")))
