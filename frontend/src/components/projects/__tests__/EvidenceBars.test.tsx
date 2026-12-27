import { fireEvent, render, screen, within } from "@testing-library/react";
import type { OHLCV } from "@luxalgo/vela";
import type { LinkedEvidence } from "@/lib/evidence";
import "@/i18n/evidence";
import { EvidenceBars } from "../EvidenceBars";

let paint: (args: { bars: OHLCV[] }) => void;
let hover: (event: { ohlc: OHLCV | null }) => void;
let plotted: OHLCV[];
let change: (bars: OHLCV[]) => OHLCV[];

vi.mock("@luxalgo/vela/plugin", () => ({
  registerRendererLayer: ({ create }) => { paint = create().render; },
  unregisterRendererLayer: vi.fn(),
  timeframeToMs: () => 60000,
}));

vi.mock("@luxalgo/vela", () => ({
  Vela: class {
    market = { offline: true, timeframe: "1m", symbol: "A.VENUE" };
    renderer = {
      set: vi.fn(), onClick: vi.fn(), setExternalCrosshair: vi.fn(),
      onCrosshairMove: cb => { hover = cb; },
    };
    constructor(_host, { data }) { plotted = change(data); }
    async ready() { paint?.({ bars: plotted }); }
    destroy() {}
  },
}));

const first = { time: 60000, close_time: 120000, published_at: null, available_at: 120000, trade_date: "1970-01-01",
  open: "100", high: "103", low: "98", close: "101", raw_volume: "12", volume: "0.12" };
const second = { ...first, time: 720000, close_time: 780000, available_at: 780000, close: "100", volume: "0.05" };
const bars = [first, second];
const view: LinkedEvidence = {
  status: "linked", filed_reference: "test", snapshot_id: "S1", origin: "S1", choices: [],
  instrument: { symbol: "A", id: "A.VENUE", name: "A", venue: "VENUE", product: "perpetual",
    quote: "USD", unit: "A", raw_unit: "contract", timezone: "UTC", price_step: "0.1", size_step: "1",
    version: "1", multiplier: "0.01", calendar: "UTC" },
  series: { start: first.time, end: second.close_time, interval: "1m", price_type: "trade", adjustment: "na", source: "offline" },
  start: first.time, end: second.close_time, cutoff: second.close_time,
  bars, engine: bars, references: [], events: [], gaps: [{ start: first.close_time, end: second.time, reason: "missing" }],
  run: {
    run_id: "run", path_id: "path", freeze_id: "id", engine: "v2", strategy_version: "v", parameters: {},
    series_id: "daily", study_date: "1970-01-01", revision: 1, inputs: [], positions: [],
    fills: [second.close_time, second.time].map((time, sequence) => ({ time, sequence, price: "100", before: "0", after: "1" })),
  },
};

beforeEach(() => { change = data => data; });

it("shows both close times, flags an early v2 close without a receipt, and leaves unknown publication time unknown", async () => {
  render(<EvidenceBars view={{ ...view, engine: [first, { ...second, close_time: second.time }] }} />);
  await screen.findByLabelText("Vela");
  expect(screen.getByRole("alert")).toHaveTextContent("S1 · 1970-01-01 00:12:00Z · close_time");
  expect(screen.getAllByRole("columnheader", { name: "Close (UTC)" })).toHaveLength(2);
  const row = within(screen.getAllByRole("row").at(-1)!);
  expect(row.getAllByRole("cell", { name: "1970-01-01 00:12:00Z" })).toHaveLength(3);
  expect(row.getByText("Time unknown")).toBeVisible();
});

it("uses the rendered candle for fills, reselecting the same fill, and table navigation", async () => {
  change = data => data.map(bar => bar.time === second.time ? { ...bar, close: 100.1 } : bar);
  render(<EvidenceBars view={view} />);
  const output = await screen.findByLabelText("Vela");
  const fill = screen.getByRole("button", { name: /#0/ });
  for (let i = 0; i < 2; i++) {
    hover({ ohlc: plotted[0] });
    expect(output).toHaveTextContent("101 · 0.12");
    fireEvent.click(fill);
    expect(output).toHaveTextContent("100.1 · 0.05");
    expect(screen.getByRole("alert")).toHaveTextContent("Vibe 100 · v2 100 · Vela 100.1");
  }
  fireEvent.click(screen.getAllByRole("row").at(-2)!);
  expect(output).toHaveTextContent("101 · 0.12");
  fireEvent.click(screen.getByRole("button", { name: /#1/ }));
  expect(output).not.toHaveTextContent("0.12");
  expect(screen.queryByRole("row", { selected: true })).toBeNull();
});

it("clears the readout when Vela did not render the selected candle", async () => {
  change = data => data.slice(0, 1);
  render(<EvidenceBars view={view} />);
  const output = await screen.findByLabelText("Vela");
  hover({ ohlc: plotted[0] });
  fireEvent.click(screen.getByRole("button", { name: /#0/ }));
  expect(output).toHaveTextContent("No matching bar");
  expect(output).not.toHaveTextContent("0.12");
});

it.each(["missing", "unconfirmed", "missing_volume", "unknown_availability", "unavailable_at_close"])(
  "keeps ten blank minutes for %s and clears the readout in empty space", async reason => {
  render(<EvidenceBars view={{ ...view, gaps: [{ ...view.gaps[0], reason }] }} />);
  const output = await screen.findByLabelText("Vela");
  expect(plotted.map(row => row.time)).toEqual(Array.from({ length: 12 }, (_, i) => (i + 1) * 60000));
  for (const empty of [...plotted.slice(1, -1), null]) {
    hover({ ohlc: plotted[0] });
    expect(output).toHaveTextContent("101 · 0.12");
    hover({ ohlc: empty });
    expect(output.textContent).not.toMatch(/ · |NaN/);
  }
  expect(screen.queryByRole("alert")).toBeNull();
});

it("does not turn an exchange closure or an available late correction into missing prices", async () => {
  render(<EvidenceBars view={{ ...view, gaps: [{ start: second.time, end: second.close_time, reason: "unavailable_at_close" }],
    coverage: { expected: 2, actual: 2, duplicates: 0, closures: [{ start: first.close_time, end: second.time, status: "closed" }] },
  }} />);
  await screen.findByLabelText("Vela");
  expect(plotted.map(row => row.time)).toEqual([first.time, second.time]);
});
