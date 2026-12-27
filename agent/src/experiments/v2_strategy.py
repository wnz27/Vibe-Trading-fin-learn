"""Fixed-budget comparison for the independent v2 development engine only."""

from __future__ import annotations

from bisect import bisect_right
from decimal import Decimal
from operator import attrgetter
from typing import TYPE_CHECKING, Any, Literal

from examples.backtest.perp_tranche.catalog import USDT
from examples.backtest.perp_tranche.execution import Short, Vault, checked
from examples.backtest.perp_tranche.market import HOUR, MINUTE, MS
from examples.backtest.perp_tranche.replay import Impact, Trial, _Playback, result
from examples.backtest.perp_tranche.risk import CAP, LEVERAGE, align, budget
from examples.backtest.perp_tranche.signals import Settings
from nautilus_trader.backtest import BacktestEngine, BacktestEngineConfig
from nautilus_trader.execution import LatencyModel, MakerTakerFeeModel
from nautilus_trader.model import (
    AccountType,
    Bar,
    BookOrder,
    BookType,
    LimitOrder,
    Money,
    OmsType,
    OrderBook,
    OrderSide,
    Price,
    Quantity,
    StandardMarginModel,
    TimeInForce,
)

from src.evidence import v2_catalog
from src.nautilus_daily.contract import Invalid, Record

if TYPE_CHECKING:
    from examples.backtest.perp_tranche.replay import Result, Tape
    from nautilus_trader.common import TimeEvent


class MinuteLatency(LatencyModel):
    """Hold the single IOC in the matching queue until a full minute closes."""

    def __init__(self, strategy: Comparison) -> None:
        self.strategy = strategy

    def get_insert_latency(self, command: object, now: int) -> int:
        """Return the delay in nanoseconds until the venue can process this order."""
        s = self.strategy
        if s.arm == "B" and s.active and now == s.quote[0]:
            start = (now + s.delay + MINUTE - 1) // MINUTE * MINUTE
            return start + MINUTE - now
        # A protective order sent at a close cannot use the next minute's
        # extrema until a whole subsequent bar lies after its arrival.
        if s.mark_time == now and s.limits and not s.exiting:
            return MINUTE
        return s.delay

    def get_update_latency(self, command: object, now: int) -> int:
        """Apply protection updates on a complete minute boundary."""
        return MINUTE

    def get_delete_latency(self, command: object, now: int) -> int:
        """Use the approved submission delay for cancellations."""
        return self.strategy.delay


class MinuteLiquidity(Impact):
    """Share a single rounded participation limit across this path's entry fills."""

    def _book(self, instrument, order, bid, ask):
        s = self.strategy
        if not s.roles.get(order.client_order_id, "").startswith("entry"):
            return super()._book(instrument, order, bid, ask)
        now = s.clock.timestamp_ns()
        book = OrderBook(instrument.id, BookType.L3_MBO)
        bars = s.trial.tape.bars[MINUTE]
        bar = bars[bisect_right(bars, now, key=attrgetter("ts_init")) - 1]
        sent = s.submissions[order.client_order_id]
        if bar.ts_init != now or bar.ts_event < sent + s.delay or now > sent + 2 * HOUR:
            return book
        if now != self.minute:
            self.minute = now
            self.available = align(bar.volume.as_decimal() * self.costs.participation, s.rules.step, False)
        buy = order.side == OrderSide.BUY
        price = self._price(instrument, order, bar, buy, bid, ask)
        if price is not None:
            self._liquidity(book, instrument, order, price, buy, now)
        return book

    def _price(self, instrument, order, bar, buy, bid, ask):
        if isinstance(order, LimitOrder):
            touch = ask if buy else bid
            if touch is None or touch == order.price:
                return None
            price = order.price
        else:
            base = bar.close.as_decimal()
            px = align(base * (1 + self.rate if buy else 1 - self.rate), self.strategy.rules.tick, buy)
            price = Price.from_decimal_dp(px, instrument.price_precision)
        return price

    def _liquidity(self, book, instrument, order, price, buy, now):
        s = self.strategy
        size = min(self.available, order.leaves_qty.as_decimal())
        if size:
            self.available -= size
            # Two synthetic counterparties share the available close volume.
            # v2 decides trade IDs, exact quantities, prices and commissions.
            first = align(size * Decimal("0.4"), s.rules.step, False) if not isinstance(order, LimitOrder) else size
            for i, part in enumerate((first, size - first), 1):
                if part:
                    qty = Quantity.from_decimal_dp(part, instrument.size_precision)
                    book.add(
                        BookOrder(OrderSide.SELL if buy else OrderSide.BUY, price, qty, i),
                        flags=0,
                        sequence=i,
                        ts_event=now,
                    )


class Comparison(Short):
    """Preserve upstream closed-bar signals, protection, funding and tranche accounting."""

    arm: Literal["A", "B"]
    target: Decimal
    delay: int

    def __init__(self, trial: Trial) -> None:
        super().__init__(trial)
        self.received: list[Record] = []
        self.marks: dict[int, tuple[Decimal, Decimal]] = {}
        self.gap: str | None = None

    def record(self, ts: int, kind: str, **values: Any) -> None:
        """Treat intentional taker fills in the control arm as expected."""
        if kind == "fill" and self.arm == "B" and values["role"].startswith("entry"):
            values["unexpected_taker"] = False
        super().record(ts, kind, **values)

    @checked
    def on_bar(self, bar: Bar) -> None:
        """Capture received trade minutes for the input checksum."""
        if self.frames[bar.bar_type] == MINUTE:
            self.received.append(v2_catalog.values(bar))
        super().on_bar(bar)

    def value(self, ts: int) -> None:
        """Keep the mark and net position behind each wealth observation."""
        super().value(ts)
        self.marks[ts] = self.mark, self.net

    def _decide(self, event):
        ts = event["ts"]
        if any((self.active, self.vault.halted, self.vault.pending, ts >= self.trial.stop)):
            reason = "end" if ts >= self.trial.stop else "halted" if self.vault.halted else "busy"
            self.events.append(dict(ts=ts, kind="skip", group=ts, reason=reason))
            return
        if ts not in self.trial.tape.quotes:
            direction = "long" if event["side"] == 1 else "short"
            self.gap = self.gap or f"{self.item.id}:{direction}:{ts // MS}"
            return
        super()._decide(event)

    def _enter(self, ts):
        self.waiting = False
        _, bid, ask, _ = self.quote
        self.record(ts, "quote", bid=bid, ask=ask)
        free = self._account().balance_free(USDT).as_decimal()
        if ts >= self.trial.stop or budget(free) < self.target or self.target > CAP * self.cash():
            self.active = False
            self.record(ts, "skip", reason="end" if ts >= self.trial.stop else "insufficient_margin")
            return
        buy = self.side > 0
        plan = self._entry_plan(free, buy, bid, ask)
        if not plan:
            self.active = False
            self.record(ts, "skip", reason="contract_limits")
            return
        self.record(
            ts,
            "plan",
            legs=len(plan),
            budget=self.target,
            loss=self.target - sum(p * q for p, q in plan),
            reason="contract_limits" if self.arm == "A" and len(plan) < 3 else "approved",
        )
        if self.arm == "A":
            self._alert("expire", ts + 2 * HOUR)
        self._send_entries(ts, plan, buy)

    def _entry_plan(self, free, buy, bid, ask):
        if self.arm == "A":
            return self.rules.split(
                free,
                self.cash(),
                self.side,
                Decimal(bid if buy else ask),
                self.signal["price"],
                self.signal["atr"],
                self.target,
            )
        else:
            price = Decimal(ask if buy else bid)
            qty = align(self.target / price, self.rules.step, False)
            return [(price, qty)] if self.rules.minimum <= qty <= self.rules.maximum else []

    def _send_entries(self, ts, plan, buy):
        for i, (price, qty) in enumerate(plan, 1):
            args = (
                self.item.id,
                OrderSide.BUY if buy else OrderSide.SELL,
                Quantity.from_decimal_dp(qty, self.item.size_precision),
            )
            if self.arm == "A":
                order = self.order_factory.limit(
                    *args, Price.from_decimal_dp(price, self.item.price_precision), post_only=True
                )
            else:
                order = self.order_factory.market(*args, time_in_force=TimeInForce.IOC)
            self._send(ts, f"entry{i}", order, price)

    @checked
    def on_order_event(self, event: Any) -> None:
        """Include the revised order quantities in the native event trace."""
        super().on_order_event(event)
        if type(event).__name__ == "OrderUpdated":
            order = self.cache.order(event.client_order_id)
            self.events[-1].update(total=order.quantity.as_decimal(), leaves=order.leaves_qty.as_decimal())

    def _latency(self):
        ts = self.clock.timestamp_ns() + self.delay
        if ts != self.flush_at:
            self.flush_at = ts
            self._alert(f"settle{ts}", ts)

    @checked
    def on_time_event(self, event: TimeEvent) -> None:
        """Record arrival independently of the later matching instant."""
        ts = event.ts_event
        if ts == self.flush_at:
            for key, role in self.live.items():
                if self.submissions[key] + self.delay == ts:
                    self.record(ts, "arrive", order=str(key), role=role)
        super().on_time_event(event)


def replay(
    tape: Tape, start: int, end: int, parameters: Record, arm: Literal["A", "B"]
) -> tuple[Result, list[Record], dict[int, tuple[Decimal, Decimal]]]:
    """Run one development path on a fresh margin venue.

    Args:
        tape: Frozen native streams and contract rules.
        start: End of warmup in UTC nanoseconds.
        end: Last eligible close in UTC nanoseconds.
        parameters: Approved sizing, signal and execution settings.
        arm: Passive ladder (A) or market IOC (B).

    Returns:
        Native result, received trade minutes and mark/position pairs by close.

    Raises:
        Invalid: A confirmed signal lacks the required quote.
    """
    settings = Settings(
        parts=parameters["parts"], **{k: Decimal(parameters[k]) for k in ("take", "impact", "volume", "body", "taker")}
    )
    vault = Vault(Decimal(parameters["capital"]), settings.parts)
    strategy = Comparison(Trial(tape, settings, vault, start, end, False))
    strategy.arm = arm
    strategy.target = Decimal(parameters["budget"])
    strategy.delay = parameters["latency_ms"] * MS
    engine = BacktestEngine(BacktestEngineConfig(bypass_logging=True, run_analysis=False))
    try:
        liquidity = MinuteLiquidity(strategy)
        liquidity.arrivals = None  # No depth or additional spread impact inferred from BBO prices.
        engine.add_venue(
            venue=tape.item.venue,
            oms_type=OmsType.NETTING,
            account_type=AccountType.MARGIN,
            starting_balances=[Money.from_decimal_exact(vault.unit, USDT)],
            base_currency=USDT,
            default_leverage=Decimal(LEVERAGE),
            margin_model=StandardMarginModel(),
            liquidation_enabled=True,
            latency_model=MinuteLatency(strategy),
            fee_model=MakerTakerFeeModel(Decimal(parameters["maker"]), settings.taker),
            fill_model=liquidity,
            modules=[vault],
            bar_adaptive_high_low_ordering=True,
            liquidity_consumption=True,
        )
        engine.add_instrument(tape.item)
        engine.add_strategy(strategy)
        playback = _Playback(engine, tape, strategy, liquidity, False)
        # P2 quotes can coincide with confirmation or arrive several bars later.
        # Deliver every close through visibility before refreshing the post-only
        # price check. The order still has its full submission delay to travel.
        for signal, book in sorted((tape.arrivals or {}).items()):
            if book.ts_init > end:
                break
            playback._minutes(book.ts_init)
            if strategy.group == signal and strategy.active:
                engine.add_data([book])
                engine.run(streaming=True)
                engine.clear_data()
        playback._minutes(end)
        if strategy.gap:
            raise Invalid(f"缺少信号盘口 {strategy.gap}")
        return result(strategy), strategy.received, strategy.marks
    finally:
        engine.dispose()
