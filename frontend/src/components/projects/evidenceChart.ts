import { Vela, type OHLCV } from "@luxalgo/vela";
import { registerRendererLayer, timeframeToMs, unregisterRendererLayer } from "@luxalgo/vela/plugin";
import type { LinkedEvidence } from "@/lib/evidence";

const absent = new Set(["missing", "unconfirmed", "missing_volume", "unknown_availability", "unavailable_at_close"]);

function withGaps(view: LinkedEvidence, data: OHLCV[]) {
  // Vela spaces candles by array index. Only reserve slots for reported missing bars,
  // never for a closed exchange, a halt, or a correction already visible at this cutoff.
  if (!data.length || !view.gaps.length) return data;
  const step = timeframeToMs(view.series.interval);
  const slots = new Map(data.map(bar => [bar.time, bar]));
  for (const gap of view.gaps) {
    if (!absent.has(gap.reason)) continue;
    const start = Math.max(gap.start, data[0].time);
    const end = Math.min(gap.end, data[data.length - 1].time);
    for (let time = start; time < end; time += step) {
      if (!slots.has(time)) slots.set(time, { time, open: NaN, high: NaN, low: NaN, close: NaN });
    }
  }
  return [...slots.values()].sort((a, b) => a.time - b.time);
}

export function evidenceChart(host: HTMLElement, view: LinkedEvidence, data: OHLCV[], paint: (bars: readonly OHLCV[]) => void) {
  // External crosshairs don't emit hover events. Read Vela's rendered frame, at full precision.
  // Vela binds the layer at construction. Scope registration to this synchronous mount.
  const id = "vibe-evidence";
  registerRendererLayer({
    id,
    create: () => ({ mount() {}, render: ({ bars }) => paint(bars) }),
  });
  try {
    return new Vela(host, {
      data: withGaps(view, data), symbol: view.instrument.id, timeframe: view.series.interval, live: false,
      volume: view.series.price_type !== "mark",
      drawings: false, animations: false, priceStyle: "candles", visibleRange: "ALL", height: 280,
      theme: document.documentElement.classList.contains("dark") ? "dark" : "light",
    });
  } finally {
    unregisterRendererLayer(id);
  }
}
