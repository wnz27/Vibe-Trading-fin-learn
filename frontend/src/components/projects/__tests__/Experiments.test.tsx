import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import type { OHLCV } from "@luxalgo/vela";
import { Projects } from "@/pages/Projects";
import { Evidence } from "../Evidence";
import { Experiments } from "../Experiments";
import * as downloads from "@/lib/download";

// jsdom has no canvas. Exercise the chart adapter and cursor with the renderer boundary
// stubbed here. test/experiments.mjs checks the real Vela frame in Chrome.
let chooseCandle: (cursor: { time: number }) => void;
let paint: (frame: { bars: OHLCV[] }) => void;
vi.mock("@luxalgo/vela/plugin", () => ({
  registerRendererLayer: ({ create }) => { paint = create().render; },
  unregisterRendererLayer: vi.fn(),
}));
vi.mock("@luxalgo/vela", () => ({
  Vela: class {
    market;
    renderer = { set: vi.fn(), onClick: (handler: typeof chooseCandle) => { chooseCandle = handler; }, onCrosshairMove: vi.fn(), setExternalCrosshair: vi.fn() };
    constructor(_host, { symbol, timeframe, data }) {
      this.market = { offline: true, symbol, timeframe };
      paint({ bars: data });
    }
    async ready() {}
    destroy() {}
  },
}));

const project = "prj_1";
const base = "/api/projects/" + project;
const range = { start: 60_000, end: 240_000 };
const [btc, eth] = ["BTC", "ETH"].map(symbol => ({
  instrument: symbol + "-USDT-SWAP.OKX", snapshot_id: symbol + "-1", ...range,
}));
const question = "Do three maker entries cut fees without losing quantity?";
const plan = {
  question, definition: "idea-hash", source: {}, hypothesis: "Maker entries save fees", criteria: "Completion A ≥ B and cost A < B",
  template: "v2", parameters: { maker: "0.00014", parts: 5 }, defaults: { maker: "0.00014", parts: 5 }, rules: {},
  evidence: { support: [], against: [{ note_id: "note_2", revision: 1, text: "Missed tier 3", available_at: "2026-01-02" }],
    unknown: [], scope: "Filed notes" },
  markets: [btc, eth].map(item => ({ instrument: item.instrument, rules: {}, gaps: [],
    inputs: [{ purpose: "trade", ...item, checksum: "hash" }] })),
  issues: [], changes: [], reason: "",
};
const draft = { experiment_id: "exp", question, revision: 1, plan_revision: "note_plan_r1", fingerprint: "f1", status: "draft", plan,
  comparisons: {}, paths: {}, progress: {}, notes: [] };

async function open(load: (url: URL, data?: Record<string, unknown>) => unknown, experiments: unknown[] = [], choices = [btc, eth]) {
  vi.stubGlobal("fetch", async (path: string, options: RequestInit) => {
    const url = new URL(path, "http://localhost");
    if (url.pathname === base) return Response.json({
      project: { project_id: project, name: "Study", status: "active" }, notes: [], ideas: [], links: [],
    });
    if (url.pathname === base + "/experiments" && !options.body) return Response.json({ experiments, choices });
    const result = await load(url, options.body ? JSON.parse(String(options.body)) : undefined);
    return result instanceof Response ? result : Response.json(result);
  });
  render(<MemoryRouter initialEntries={["/projects/" + project]}>
    <Routes><Route path="/projects/:projectId" element={<Projects />} /></Routes>
  </MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "Offline experiments" }));
  return within(await screen.findByRole("dialog"));
}

afterEach(() => vi.unstubAllGlobals());

it("opens the cited note revision and rejects mismatched versions and unsafe news links", async () => {
  const note = { note_id: "note_a", revision: 1, revision_id: "note_a_r1", identity_hash: "first", text: "Marked cost" };
  const news = { source: "Wire", snapshot_id: "news", text: "Changed fees", url: "https://example.org/article" };
  const reads: string[] = [];
  const panel = await open(url => {
    if (url.pathname.startsWith(base + "/experiments/sources/")) {
      reads.push(url.pathname);
      const revision_id = url.pathname.split("/").at(-1);
      return { revision_id, identity_hash: "first", subject: "Research",
        content: revision_id === "note_a_r1" ? "First version" : "Invalid body" };
    }
    return { ...draft, plan: { ...plan, evidence: { ...plan.evidence,
      support: [note, { ...note, revision: 2, revision_id: "note_a_r2", identity_hash: "second" }],
      against: [news, { ...news, url: "javascript:alert(1)" }],
    } } };
  });
  fireEvent.change(await panel.findByLabelText("Research question"), { target: { value: question } });
  fireEvent.click(panel.getByRole("button", { name: "Draft plan" }));
  const [first, second] = await panel.findAllByText("View source");
  expect(panel.queryByText("No matching records")).toBeNull();
  fireEvent.click(first);
  expect(await panel.findByText("First version")).toBeVisible();
  fireEvent.click(second);
  expect(await panel.findByRole("alert")).toHaveTextContent("Gap");
  expect(panel.queryByText("Invalid body")).toBeNull();
  expect(panel.getByRole("link")).toHaveAttribute("href", news.url);
  expect(panel.getByRole("link")).toHaveAttribute("target", "_blank");
  expect(panel.getByRole("link")).toHaveClass("break-all");
  fireEvent.click(first);
  expect(panel.queryByText("First version")).toBeNull();
  fireEvent.click(first);
  expect(panel.getByText("First version")).toBeVisible();
  expect(reads).toEqual(["note_a_r1", "note_a_r2"].map(id => base + "/experiments/sources/" + id));
});

it("records the question and counterevidence without sending an approval", async () => {
  const writes: unknown[] = [];
  const panel = await open((url, body) => {
    writes.push([url.pathname, body]);
    return draft;
  });
  fireEvent.change(await panel.findByLabelText("Research question"), { target: { value: question } });
  fireEvent.click(panel.getByRole("button", { name: "Draft plan" }));
  expect(await panel.findByText("Missed tier 3")).toBeVisible();
  expect(writes).toHaveLength(1);
  expect(writes[0]).toEqual([base + "/experiments", expect.objectContaining({ question })]);
  expect(panel.getByRole("button", { name: "Confirm and backtest offline" })).toBeEnabled();
});

it("locks approval while editing and sends only the latest fingerprint on confirmation", async () => {
  const writes: unknown[] = [];
  const revised = { ...draft, revision: 2, plan_revision: "note_plan_r2", fingerprint: "f2",
    plan: { ...plan, parameters: { maker: "0.00016", parts: 5 }, changes: ["0.00014 → 0.00016"] } };
  const panel = await open((url, body) => {
    writes.push([url.pathname, body]);
    if (url.pathname.endsWith("/revise")) return revised;
    if (url.pathname.endsWith("/confirm")) return { ...revised, status: "running", progress: { "BTC-A": "running" } };
    return draft;
  });
  fireEvent.change(await panel.findByLabelText("Research question"), { target: { value: question } });
  fireEvent.click(panel.getByRole("button", { name: "Draft plan" }));
  fireEvent.click(await panel.findByRole("button", { name: "Edit plan" }));
  expect(panel.queryByRole("button", { name: "Confirm and backtest offline" })).toBeNull();
  fireEvent.change(panel.getByLabelText(/Maker rate/), { target: { value: "0.00016" } });
  fireEvent.change(panel.getByLabelText("Reason for revision"), { target: { value: "Use revised fees" } });
  fireEvent.click(panel.getByRole("button", { name: "Save revision" }));
  expect(await panel.findByText("0.00014 → 0.00016")).toBeVisible();
  expect(panel.getByText(/Plan revision/)).toHaveTextContent("note_plan_r2");
  expect(panel.getByText(/Hypothesis definition/)).toHaveTextContent("idea-hash");
  expect(writes[1]).toEqual([base + "/experiments/exp/revise", {
    question, revision: 1, fingerprint: "f1", snapshots: ["BTC-1", "ETH-1"],
    reason: "Use revised fees", parameters: { maker: "0.00016", parts: 5 },
  }]);
  fireEvent.click(panel.getByRole("button", { name: "Confirm and backtest offline" }));
  expect(await panel.findByText(/BTC-A.*running/)).toBeVisible();
  expect(panel.queryByRole("button", { name: "Edit plan" })).toBeNull();
  expect(panel.getByLabelText("Plans and runs").querySelectorAll("option")).toHaveLength(3);
  expect(writes.slice(2)).toEqual([[base + "/experiments/exp/confirm", { revision: 2, fingerprint: "f2", confirm: true }]]);
});

const original = { ...draft, status: "complete", run_id: "old", report_revision: "report@1", report: "Original report" };

it.each([
  "ETH-B · run_" + "a".repeat(32) + " 原始账本或结束凭据损坏",
  "BTC-USDT-SWAP.OKX A/B · trade · " + "b".repeat(64) + " 缺失、损坏或已撤权",
  "A/B · 原版 strategy " + "c".repeat(64) + " 缺失或损坏",
])("reports the damaged original on reproduction and keeps its report available · %s", async detail => {
  const panel = await open(url => url.pathname.endsWith("/reproduce")
    ? Response.json({ detail }, { status: 409 }) : original, [original]);
  fireEvent.change(await panel.findByLabelText("Plans and runs"), { target: { value: "exp/1/old" } });
  fireEvent.click(await panel.findByRole("button", { name: "Reproduce this version" }));
  expect(await panel.findByRole("alert")).toHaveTextContent(detail);
  expect(panel.getByRole("button", { name: "Export report" })).toBeEnabled();
});

it("pins archive reads to the selected run, ignores late replies and never starts a replay on selection", async () => {
  const late = Promise.withResolvers<unknown>();
  const reads: string[] = [];
  const replay = { ...original, run_id: "new", original_run_id: "old", report: "Repeated report", difference: null };
  const panel = await open((url, body) => {
    expect(body).toBeUndefined();
    reads.push(url.search);
    return url.searchParams.get("run_id") === "old" ? late.promise : replay;
  }, [original, replay]);
  const history = await panel.findByLabelText("Plans and runs");
  fireEvent.change(history, { target: { value: "exp/1/old" } });
  fireEvent.change(history, { target: { value: "exp/1/new" } });
  expect(await panel.findByText("Repeated report")).toBeInTheDocument();
  expect(panel.getByText("Business results match")).toBeVisible();
  await act(async () => late.resolve(original));
  expect(panel.queryByText("Original report")).toBeNull();
  expect(reads).toEqual(["?revision=1&run_id=old", "?revision=1&run_id=new"]);
});

const signal = "BTC-USDT-SWAP.OKX:long:120000";
const decision = { kind: "signal", signal_id: signal, time: 120000, sequence: 1 };
const quote = { ...decision, kind: "quote", time: 120500, sequence: 2 };
const order = { ...quote, kind: "submit", sequence: 3, order_id: "o1", tier: 2 };
const fill = { ...order, kind: "fill", time: 180000, price: "99", quantity: "6", sequence: 4, before: "0", after: "6" };
const cancel = { ...order, kind: "cancel", time: 240000, quantity: "4", sequence: 5 };
const path = { ...range, run_id: "old", freeze_id: "freeze", instrument: btc.instrument, received: { trade: "hash" }, minutes: [], closing: {} };
const table = {
  A: { completion: "53.333333333333333333333", quantity: "16", fee_per_10000: "1.4", planned: "30", fills: 3 },
  B: { completion: "100", quantity: "30", fee_per_10000: "4", planned: "30", fills: 2 },
  delta: { completion: "-46.666666666666666666666", quantity: "-14", fee_per_10000: "-2.6", planned: "0", fills: 1 },
};
const report = {
  ...original, paths: {
    "BTC-A": { ...path, path_id: "a", arm: "A", events: [decision, quote, order, fill, cancel] },
    "BTC-B": { ...path, path_id: "b", arm: "B", events: [decision, quote, { ...order, tier: 1 }] },
  },
  comparisons: { BTC: {
    instrument: btc.instrument, verdict: "本批样本不支持", reasons: ["A 的目标数量完成率低于 B"], included: [signal], excluded: [],
    whole: table, paired: table, anomalies: [{ signal_id: signal, reason: "部分成交后撤余", time: 240000, sequence: 5, arm: "A",
      first_sequence: 3, first_time: 120500, first_arm: "A" }],
  } },
};

it("separates paired quantities and rate differences from path-level evidence and incomplete comparisons", async () => {
  const panel = await open(() => report, [original]);
  fireEvent.change(await panel.findByLabelText("Plans and runs"), { target: { value: "exp/1/old" } });
  expect(await panel.findByText("本批样本不支持")).toBeVisible();
  const paired = within(panel.getByRole("table", { name: "BTC · Matched entries" }));
  expect(paired.getByRole("row", { name: /Completed quantity/ })).toHaveTextContent("16" + "30" + "-14");
  expect(paired.getByRole("row", { name: /Completion rate/ })).toHaveTextContent(/53.33.*%.*100%.*-46.66.*pp/);
  expect(paired.getByRole("row", { name: /Fees per 10,000/ })).toHaveTextContent("1.4" + "4" + "-2.6");
  expect(panel.queryByRole("table", { name: /ETH/ })).toBeNull();
  expect(panel.getByText(/ETH-USDT-SWAP.OKX.*Gap/)).toBeVisible();
});

function candles(snapshot_id = btc.snapshot_id) {
  return {
    snapshot_id, instrument: { id: btc.instrument, venue: "OKX", timezone: "UTC", unit: "BTC", quote: "USDT" },
    series: { ...range, interval: "1m", price_type: "trade" }, gaps: [],
    bars: [60_000, 120_000, 180_000].map(time => ({ time, close_time: time + 60_000, available_at: time + 60_000,
      open: "100", high: "101", low: "99", close: "100", volume: "10" })),
  };
}

it("steps across same-time events without revealing future fills and attaches notes to the selected path", async () => {
  const writes: unknown[] = [];
  const panel = await open((url, body) => {
    if (url.pathname.endsWith("/bars")) {
      expect(url.pathname).toBe(base + "/experiments/exp/runs/old/bars");
      expect(url.searchParams.get("instrument")).toBe(btc.instrument);
      return candles();
    }
    if (body) {
      writes.push([url.pathname, body]);
      return { ...report, notes: [body] };
    }
    return report;
  }, [original]);
  fireEvent.change(await panel.findByLabelText("Plans and runs"), { target: { value: "exp/1/old" } });
  const inspect = await panel.findByRole("button", { name: /部分成交后撤余/ });
  inspect.focus();
  fireEvent.click(inspect);
  const dialog = await screen.findByRole("dialog", { name: "Vela · BTC" });
  const replay = within(dialog);
  const current = () => dialog.querySelector('[aria-current="step"]');
  expect(await replay.findByText(/A #3 · 1970-01-01 00:02:00.500Z · submit/)).toBeVisible();
  expect(replay.queryByText(/B #3/)).toBeNull();
  expect(replay.queryByText(/A #4/)).toBeNull();
  fireEvent.click(replay.getByRole("button", { name: "Next event" }));
  expect(current()).toHaveTextContent(/B #3.*submit/);
  fireEvent.click(replay.getByRole("button", { name: "Next event" }));
  expect(current()).toHaveTextContent(/A #4.*fill/);
  expect(current()).toHaveTextContent("0 → 6");
  expect(within(replay.getByRole("button", { current: "step" })).getByText(signal).textContent).toBe(signal);
  expect(replay.getByRole("button", { name: "Back to report" })).toHaveFocus();
  fireEvent.change(replay.getByLabelText("Review note"), { target: { value: "Incomplete second tier" } });
  fireEvent.click(replay.getByRole("button", { name: "Save note" }));
  expect(await replay.findByText("Note saved")).toBeVisible();
  expect(writes).toEqual([[base + "/experiments/exp/notes", {
    revision: 1, fingerprint: "f1", run_id: "old", path_id: "a", sequence: 4, text: "Incomplete second tier",
  }]]);
  fireEvent.click(replay.getByRole("button", { name: "Back to report" }));
  expect(panel.getByText("本批样本不支持")).toBeVisible();
  expect(inspect).toHaveFocus();
  expect(panel.getByText("Review notes · 1")).toBeVisible();
});

it("counts each trade once in drilldowns while preserving duplicate notifications in replay", async () => {
  const first = { ...fill, leg: "entry", role: "maker", trade_id: "t1", fee: "0.08316" };
  const fills = [
    first, { ...first, sequence: 5 },
    { ...first, trade_id: "t2", sequence: 6, fee: "0.056" },
    { ...first, trade_id: "t3", sequence: 7, fee: "0.084" },
    { ...first, trade_id: "t4", sequence: 8, signal_id: "excluded", fee: "0.123" },
    { ...first, trade_id: "t5", leg: "exit", sequence: 9, fee: "0.123" },
  ];
  const panel = await open(url => url.pathname.endsWith("/bars") ? candles() : ({
    ...report, paths: { ...report.paths, "BTC-A": { ...report.paths["BTC-A"], events: fills } },
  }), [original]);
  fireEvent.change(await panel.findByLabelText("Plans and runs"), { target: { value: "exp/1/old" } });
  const paired = within(await panel.findByRole("table", { name: "BTC · Matched entries" }));
  fireEvent.click(paired.getByRole("button", { name: "A · Fills · 3" }));
  const trades = within(panel.getByRole("region", { name: "BTC · Matched entries · A · Fills" }));
  expect(trades.getAllByRole("button", { name: /trade_id/ })).toHaveLength(3);
  fireEvent.click(paired.getByRole("button", { name: "A · Fees per 10,000 · 1.4" }));
  const events = within(panel.getByRole("region", { name: "BTC · Matched entries · A · Fees per 10,000" }));
  expect(events.getByRole("button", { name: /0.08316/ })).toHaveTextContent(signal);
  expect(events.queryByText(/0.123/)).toBeNull();
  fireEvent.click(events.getByRole("button", { name: /#4.*trade_id t1/ }));
  const replay = within(await screen.findByRole("dialog", { name: "Vela · BTC" }));
  fireEvent.click(await replay.findByRole("button", { name: "Next event" }));
  expect(replay.getByRole("button", { current: "step" })).toHaveTextContent(/A #5.*trade_id t1/);
});

it("refuses the wrong market snapshot rather than guessing an event", async () => {
  const panel = await open(url => url.pathname.endsWith("/bars") ? candles("wrong") : report, [original]);
  fireEvent.change(await panel.findByLabelText("Plans and runs"), { target: { value: "exp/1/old" } });
  fireEvent.click(await panel.findByRole("button", { name: /Included.*BTC/ }));
  const replay = within(await screen.findByRole("dialog", { name: "Vela · BTC" }));
  expect(await replay.findByRole("alert")).toHaveTextContent("Gap");
  expect(replay.queryByRole("button", { name: "Next event" })).toBeNull();
});

it("opens the post-only taker anomaly and distinguishes same-millisecond fills on the closed candle", async () => {
  const maker = { ...fill, role: "maker", trade_id: "t1", quantity: "4", after: "4" };
  const taker = { ...fill, role: "taker", trade_id: "t2", sequence: 5, before: "4", after: "10", fee: "0.2376" };
  const active = { ...fill, role: "taker", tier: 1, quantity: "30", after: "30" };
  const anomaly = { ...report.comparisons.BTC.anomalies[0], reason: "挂单意外吃单", time: 180000 };
  const panel = await open(url => url.pathname.endsWith("/bars") ? candles() : {
    ...report,
    paths: {
      "BTC-A": { ...report.paths["BTC-A"], events: [decision, quote, order, maker, taker] },
      "BTC-B": { ...report.paths["BTC-B"], events: [decision, quote, { ...order, tier: 1 }, active] },
    },
    comparisons: { BTC: { ...report.comparisons.BTC, anomalies: [anomaly] } },
  }, [original]);
  fireEvent.change(await panel.findByLabelText("Plans and runs"), { target: { value: "exp/1/old" } });
  fireEvent.click(await panel.findByRole("button", { name: /A #5.*挂单意外吃单/ }));
  const replay = within(await screen.findByRole("dialog", { name: "Vela · BTC" }));
  expect(await replay.findByLabelText("Vela")).toHaveTextContent("1970-01-01 00:01:00Z");
  expect(replay.queryByText("role taker")).toBeNull();
  fireEvent.click(replay.getByRole("button", { name: "Jump to anomaly" }));
  expect(await replay.findByLabelText("Vela")).toHaveTextContent("1970-01-01 00:02:00Z");
  const current = () => replay.getByRole("button", { current: "step" });
  expect(current()).toHaveTextContent(/A #5.*00:03:00Z.*fill/);
  expect(current()).toHaveTextContent("role taker");
  expect(current()).toHaveTextContent("fee 0.2376");
  expect(current()).toHaveTextContent("4 → 10");
  fireEvent.click(replay.getByRole("button", { name: "First difference" }));
  expect(current()).toHaveTextContent(/A #3.*submit/);
  fireEvent.click(replay.getByRole("button", { name: "Jump to anomaly" }));
  fireEvent.click(replay.getByRole("button", { name: /A #4.*role maker/ }));
  expect(current()).toHaveTextContent("0 → 4");
  expect(replay.queryByText(/A #5|B #4/)).toBeNull();
  fireEvent.click(replay.getByRole("button", { name: "Next event" }));
  expect(current()).toHaveTextContent(/B #4.*role taker/);
  expect(await replay.findByLabelText("Vela")).toHaveTextContent("1970-01-01 00:02:00Z");
});

it("replays an excluded signal with no fills, distinguishing one side skipping from the other being rejected", async () => {
  const skip = { ...decision, sequence: 2, kind: "skip", reason: "busy" };
  const reject = { ...order, tier: 1, time: 120700, sequence: 4, kind: "reject", reason: "venue_rejection" };
  const empty = { fill_rate: null, fills: 0 };
  const panel = await open(url => url.pathname.endsWith("/bars") ? candles() : {
    ...report,
    paths: {
      "BTC-A": { ...report.paths["BTC-A"], events: [decision, skip] },
      "BTC-B": { ...report.paths["BTC-B"], events: [decision, quote, { ...order, tier: 1 }, reject] },
    },
    comparisons: { BTC: {
      instrument: btc.instrument, verdict: "证据不足", reasons: ["无配对样本"], included: [],
      excluded: [{ signal_id: signal, reasons: ["A 跳过 busy"] }], anomalies: [],
      whole: { A: empty, B: { fill_rate: "0", fills: 0 }, delta: empty }, paired: { A: empty, B: empty, delta: empty },
    } },
  }, [original]);
  fireEvent.change(await panel.findByLabelText("Plans and runs"), { target: { value: "exp/1/old" } });
  const whole = within(await panel.findByRole("table", { name: "BTC · Full period" }));
  const rates = within(whole.getByRole("row", { name: /Order fill rate/ })).getAllByRole("cell");
  expect(rates.map(cell => cell.textContent)).toEqual(["No sample", "0%", "No sample"]);
  fireEvent.click(panel.getByRole("button", { name: /Excluded.*BTC.*busy/ }));
  const replay = within(await screen.findByRole("dialog", { name: "Vela · BTC" }));
  expect(await replay.findByLabelText("Vela")).toHaveTextContent("1970-01-01 00:01:00Z");
  const current = () => replay.getByRole("button", { current: "step" });
  expect(current()).toHaveTextContent(/A #1.*signal/);
  expect(replay.queryByText(/busy|venue_rejection/)).toBeNull();
  const next = replay.getByRole("button", { name: "Next event" });
  fireEvent.click(next);
  expect(current()).toHaveTextContent(/B #1.*signal/);
  fireEvent.click(next);
  expect(current()).toHaveTextContent(/A #2.*skip.*busy/);
  expect(replay.queryByText(/venue_rejection/)).toBeNull();
  fireEvent.click(next);
  expect(current()).toHaveTextContent(/B #2.*quote/);
  fireEvent.click(next);
  expect(current()).toHaveTextContent(/B #3.*submit/);
  fireEvent.click(next);
  expect(current()).toHaveTextContent(/B #4.*00:02:00.700Z.*reject.*venue_rejection/);
  expect(next).toBeDisabled();
  expect(replay.queryByText(/ · fill/)).toBeNull();
});

it("ignores late BTC bars after switching runs and selecting an ETH event on the other path", async () => {
  const pending = Promise.withResolvers<unknown>();
  const ethSignal = "ETH-USDT-SWAP.OKX:long:120000";
  const first = { ...decision, signal_id: ethSignal };
  const skip = { ...first, kind: "skip", sequence: 2, reason: "insufficient_margin" };
  const repeat = {
    ...report, run_id: "new", original_run_id: "old", report: "Repeated report",
    paths: {
      ...report.paths,
      "ETH-A": { ...path, run_id: "new", instrument: eth.instrument, path_id: "ETH-A", arm: "A", events: [first] },
      "ETH-B": { ...path, run_id: "new", instrument: eth.instrument, path_id: "ETH-B", arm: "B", events: [first, skip] },
    },
    comparisons: { ...report.comparisons, ETH: {
      ...report.comparisons.BTC, instrument: eth.instrument, included: [],
      anomalies: [{ signal_id: ethSignal, arm: "B", reason: "同信号单侧跳过", sequence: 2, time: 120000,
        first_arm: "B", first_time: 120000, first_sequence: 2 }],
    } },
  };
  const reads: string[] = [];
  const market = candles(eth.snapshot_id);
  const panel = await open((url, body) => {
    expect(body).toBeUndefined();
    if (!url.pathname.endsWith("/bars")) return url.searchParams.get("run_id") === "old" ? report : repeat;
    reads.push(url.pathname + url.search);
    if (url.searchParams.get("instrument") === btc.instrument) return pending.promise;
    return { ...market, instrument: { ...market.instrument, id: eth.instrument, unit: "ETH" },
      bars: market.bars.map(row => ({ ...row, open: "200", high: "201", low: "199", close: "200" })) };
  }, [original, repeat]);
  const history = await panel.findByLabelText("Plans and runs");
  fireEvent.change(history, { target: { value: "exp/1/old" } });
  fireEvent.click(await panel.findByRole("button", { name: /A #5.*部分成交后撤余/ }));
  const btcReplay = within(await screen.findByRole("dialog", { name: "Vela · BTC" }));
  expect(btcReplay.getByRole("progressbar")).toBeVisible();
  fireEvent.click(btcReplay.getByRole("button", { name: "Back to report" }));
  fireEvent.change(history, { target: { value: "exp/1/new" } });
  fireEvent.click(await panel.findByRole("button", { name: /B #2.*同信号单侧跳过/ }));
  const ethReplay = within(await screen.findByRole("dialog", { name: "Vela · ETH" }));
  expect(await ethReplay.findByLabelText("Vela")).toHaveTextContent("200 · 201 · 199 · 200");
  await act(async () => pending.resolve(candles()));
  expect(ethReplay.getByLabelText("Vela")).toHaveTextContent("200 · 201 · 199 · 200");
  expect(ethReplay.getByRole("button", { current: "step" })).toHaveTextContent(/B #2.*insufficient_margin.*ETH-USDT/);
  expect(ethReplay.queryByText(/BTC/)).toBeNull();
  expect(reads).toEqual([
    base + "/experiments/exp/runs/old/bars?instrument=BTC-USDT-SWAP.OKX",
    base + "/experiments/exp/runs/new/bars?instrument=ETH-USDT-SWAP.OKX",
  ]);
  fireEvent.click(ethReplay.getByRole("button", { name: "Back to report" }));
  fireEvent.change(history, { target: { value: "exp/1/old" } });
  expect(await panel.findByText("Original report")).toBeInTheDocument();
  expect(panel.queryByText(/insufficient_margin|Repeated report/)).toBeNull();
});

it("opens the exact original report from a shared snapshot even when its reproduction is listed first", async () => {
  const review = "note_1_r1@stable";
  const market = candles();
  const choice = { snapshot_id: btc.snapshot_id, instrument: market.instrument, in_run: true, series: { ...market.series, ...range } };
  const newer = { ...original, run_id: "new", original_run_id: "old", report_revision: "report@2", report: "New report" };
  const reads: string[] = [];
  vi.stubGlobal("fetch", async (path: string) => {
    const url = new URL(path, "http://localhost");
    if (url.pathname.endsWith("/evidence")) return Response.json({
      ...choice, ...range, cutoff: range.end, status: "linked", filed_reference: review, origin: btc.snapshot_id,
      choices: [choice], bars: [], engine: [], run: null, events: [], gaps: [],
      references: [newer, original].map(({ experiment_id, revision, run_id, report_revision }) => ({
        ...range, experiment_id, revision, run_id, report_revision, snapshot_id: btc.snapshot_id, path_id: "BTC-A", purpose: "trade",
      })),
    });
    if (url.pathname.endsWith("/experiments")) return Response.json({ experiments: [newer, original], choices: [btc, eth] });
    reads.push(url.pathname + url.search);
    return Response.json(url.searchParams.get("run_id") === "old" ? {
      ...report, strategy: { source: "frozen strategy", checksum: "sha", versions: {}, parameters: { maker: "0.00014" } },
    } : newer);
  });
  render(<MemoryRouter><Evidence project={project} reference={review} /></MemoryRouter>);
  fireEvent.click(screen.getByRole("button", { name: "View data evidence" }));
  const row = await screen.findByText(/BTC-A.*report@1/);
  fireEvent.click(within(row).getByRole("button", { name: "Experiment report" }));
  const panel = within(await screen.findByRole("dialog", { name: "Offline experiments" }));
  expect(await panel.findByLabelText("Plans and runs")).toHaveValue("exp/1/old");
  fireEvent.click(await panel.findByText("Strategy source and versions"));
  expect(panel.getByText(/frozen strategy/)).toHaveTextContent("0.00014");
  fireEvent.click(panel.getByText(/Experiment report.*report@1/));
  expect(panel.getByText("Original report")).toBeVisible();
  expect(reads).toEqual([base + "/experiments/exp?revision=1&run_id=old"]);
});

it("refreshes the selected history status when a background run has finished", async () => {
  const panel = await open(() => original, [{ ...original, status: "running" }]);
  const history = await panel.findByLabelText("Plans and runs");
  fireEvent.change(history, { target: { value: "exp/1/old" } });
  expect(await panel.findByText("Original report")).toBeInTheDocument();
  expect(within(history).getByRole("option", { selected: true })).toHaveTextContent("complete");
  expect(panel.queryByRole("progressbar")).toBeNull();
});

it("pins polling to the opened run and updates the report and history together", async () => {
  const pending = { ...draft, run_id: "old", status: "running" };
  let reads = 0;
  const panel = await open((url, body) => {
    expect(body).toBeUndefined();
    expect(url.searchParams.get("run_id")).toBe("old");
    return ++reads === 1 ? pending : original;
  }, [pending]);
  const history = await panel.findByLabelText("Plans and runs");
  fireEvent.change(history, { target: { value: "exp/1/old" } });
  expect(await panel.findByText("Original report", {}, { timeout: 4000 })).toBeInTheDocument();
  expect(within(history).getByRole("option", { selected: true })).toHaveTextContent("complete");
  expect(reads).toBe(2);
});

it("hides results returned for a different run", async () => {
  const panel = await open(() => ({ ...original, run_id: "other" }), [original]);
  fireEvent.change(await panel.findByLabelText("Plans and runs"), { target: { value: "exp/1/old" } });
  expect(await panel.findByRole("alert")).toBeVisible();
  expect(panel.queryByText("Original report")).toBeNull();
  expect(panel.queryByRole("progressbar")).toBeNull();
});

it("shows the source window, changed snapshot and exact citation selected for analysis", async () => {
  const source = { ...range, filed_reference: "review-r1", origin: "before", snapshot_id: "after", cutoff: range.end };
  const cited = { ...plan.evidence.against[0], revision_id: "note_2_r1", line: 2, after_cutoff: true };
  const evidence = { ...plan.evidence, against: [cited, { ...cited, line: 3 }], selected: [cited], unknown: ["No mark"] };
  const panel = await open(() => ({ ...draft, plan: { ...plan, source, evidence } }), [draft]);
  fireEvent.change(await panel.findByLabelText("Plans and runs"), { target: { value: "exp/1/" } });
  const sourceText = await panel.findByText(/review-r1.*after.*Original snapshot.*before/);
  expect(sourceText).toHaveTextContent("[1970-01-01 00:01:00Z, 1970-01-01 00:04:00Z)");
  expect(sourceText.textContent?.endsWith("1970-01-01 00:04:00Z")).toBe(true);
  expect(panel.getByText("No matching records")).toBeVisible();
  expect(panel.getByText("A · Three post-only tiers")).toBeVisible();
  expect(panel.getByText(/Selected for analysis/).parentElement).toHaveTextContent("L2");
  expect(panel.getAllByText(/Available after the cutoff/)).toHaveLength(2);
  expect(panel.getByText(/No mark/)).toBeVisible();
});

it("reports a changed fingerprint instead of leaving a run stuck on old progress", async () => {
  const pending = { ...draft, run_id: "old", status: "running" };
  let reads = 0;
  const panel = await open(() => ++reads === 1 ? pending : { ...original, fingerprint: "changed" }, [pending]);
  fireEvent.change(await panel.findByLabelText("Plans and runs"), { target: { value: "exp/1/old" } });
  expect(await panel.findByRole("alert", {}, { timeout: 3500 })).toBeVisible();
  expect(panel.queryByText("Original report")).toBeNull();
});

async function openRun(load: Parameters<typeof open>[0]) {
  const panel = await open(load, [original]);
  fireEvent.change(await panel.findByLabelText("Plans and runs"), { target: { value: "exp/1/old" } });
  return panel;
}

it("adopts the completed run identity when an older draft is opened after approval", async () => {
  const panel = await open(() => original, [draft]);
  const history = await panel.findByLabelText("Plans and runs");
  fireEvent.change(history, { target: { value: "exp/1/" } });
  expect(await panel.findByText("Original report")).toBeInTheDocument();
  expect(history).toHaveValue("exp/1/old");
  expect(within(history).getByRole("option", { selected: true })).toHaveTextContent("complete");
});

it.each([
  { end: range.end + 60000 },
  { start: range.start - 60000 },
  { run_id: "other" },
  { freeze_id: "other" },
  { received: { trade: "other" } },
])("blocks a replay with conflicting path provenance %j before opening candles", async conflict => {
  const selected = {
    ...report,
    paths: {
      "BTC-A": { ...report.paths["BTC-A"], run_id: "old", freeze_id: "freeze" },
      "BTC-B": { ...report.paths["BTC-B"], run_id: "old", freeze_id: "freeze", ...conflict },
    },
  };
  const bars = vi.fn(() => candles());
  const panel = await openRun(url => url.pathname.endsWith("/bars") ? bars() : selected);
  fireEvent.click(await panel.findByRole("button", { name: /Included.*BTC/ }));
  const replay = within(await screen.findByRole("dialog", { name: "Vela · BTC" }));
  expect(bars).not.toHaveBeenCalled();
  expect(replay.getByRole("alert")).toHaveTextContent("Gap");
});

it.each([
  { start: range.start - 60000 },
  { end: range.end + 60000 },
  { interval: "5m" },
  { price_type: "mark" },
])("requires the frozen one-minute trade window on replay %j", async difference => {
  const market = candles();
  const panel = await openRun(url => url.pathname.endsWith("/bars")
    ? { ...market, series: { ...market.series, ...difference } } : report);
  fireEvent.click(await panel.findByRole("button", { name: /Included.*BTC/ }));
  const replay = within(await screen.findByRole("dialog", { name: "Vela · BTC" }));
  expect(await replay.findByRole("alert")).toHaveTextContent("Gap");
  expect(replay.queryByRole("button", { name: "Next event" })).toBeNull();
});

async function openSignal(market = candles()) {
  const panel = await openRun(url => url.pathname.endsWith("/bars") ? market : report);
  fireEvent.click(await panel.findByRole("button", { name: /Included.*BTC/ }));
  return within(await screen.findByRole("dialog", { name: "Vela · BTC" }));
}

it("plays and pauses one step at a time, stopping at the last event", async () => {
  const replay = await openSignal();
  const button = (name: string) => replay.getByRole("button", { name });
  const current = () => replay.getByRole("button", { current: "step" });
  await replay.findByLabelText("Vela");
  expect(button("Previous event")).toBeDisabled();
  expect(button("Signal")).toBeEnabled();
  expect(replay.queryByText("Jump to anomaly")).toBeNull();
  expect(replay.getByRole("heading", { name: "A · Three post-only tiers" })).toBeVisible();
  vi.useFakeTimers();
  try {
    await act(() => { vi.advanceTimersByTime(1000); });
    expect(current()).toHaveTextContent("A #1");
    fireEvent.click(button("Play"));
    expect(replay.queryByLabelText("Review note")).toBeNull();
    await act(() => { vi.advanceTimersByTime(900); });
    expect(current()).toHaveTextContent("B #1");
    fireEvent.click(button("Pause"));
    await act(() => { vi.advanceTimersByTime(900); });
    expect(current()).toHaveTextContent("B #1");
    fireEvent.click(button("Previous event"));
    expect(current()).toHaveTextContent("A #1");
    fireEvent.click(button("Next event"));
    fireEvent.click(button("Signal"));
    expect(current()).toHaveTextContent("A #1");
    fireEvent.click(button("Play"));
    for (let i = 0; i < 8; i++) await act(() => { vi.advanceTimersByTime(900); });
    expect(current()).toHaveTextContent("A #5");
    expect(button("Play")).toBeDisabled();
    expect(replay.getByLabelText("Review note")).toBeEnabled();
  } finally {
    vi.useRealTimers();
  }
});

it("replaces the quote chart and note when jumping to a later anomaly", async () => {
  const panel = await openRun(url => url.pathname.endsWith("/bars") ? candles() : report);
  fireEvent.click(await panel.findByRole("button", { name: /部分成交后撤余/ }));
  const replay = within(await screen.findByRole("dialog", { name: "Vela · BTC" }));
  fireEvent.click(await replay.findByRole("button", { name: /A #2.*quote/ }));
  expect(await replay.findByLabelText("Vela")).toHaveTextContent("00:01:00Z");
  fireEvent.change(replay.getByLabelText("Review note"), { target: { value: "Quote only" } });
  fireEvent.click(replay.getByRole("button", { name: "Jump to anomaly" }));
  expect(replay.getByLabelText("Review note")).toHaveValue("");
  expect(await replay.findByText(/00:03:00Z/, { selector: "output" })).toBeVisible();
  expect(replay.getAllByLabelText("Vela")).toHaveLength(1);
});

it("keeps the first selected candle until the next completed minute", async () => {
  const events = [decision, quote, order, fill, { ...cancel, time: fill.time + 500 }, { ...cancel, sequence: 6 }];
  const panel = await openRun(url => url.pathname.endsWith("/bars") ? candles() : {
    ...report, paths: { ...report.paths, "BTC-A": { ...report.paths["BTC-A"], events } },
  });
  fireEvent.click(await panel.findByRole("button", { name: /Included.*BTC/ }));
  const replay = within(await screen.findByRole("dialog", { name: "Vela · BTC" }));
  const next = () => fireEvent.click(replay.getByRole("button", { name: "Next event" }));
  await replay.findByLabelText("Vela");
  for (let i = 0; i < 6; i++) next();
  expect(await replay.findByLabelText("Vela")).toHaveTextContent("00:02:00Z");
  act(() => chooseCandle({ time: range.start }));
  expect(replay.getByLabelText("Vela")).toHaveTextContent("00:01:00Z");
  next();
  expect(await replay.findByLabelText("Vela")).toHaveTextContent("00:01:00Z");
  next();
  expect(await replay.findByLabelText("Vela")).toHaveTextContent("00:03:00Z");
});

it.each([
  { time: range.start - 1 },
  { close_time: decision.time + 1 },
  { available_at: decision.time + 1 },
  { close: "100.0000000000000001" },
])("rejects an unaligned, unavailable or lossy candle %j", async delta => {
  const market = candles();
  Object.assign(market.bars[0], delta);
  const replay = await openSignal(market);
  expect(await replay.findByRole("alert")).toHaveTextContent("Gap");
  expect(replay.queryByLabelText("Vela")).toBeNull();
});

it("offers only the source snapshot from the review and clears omitted contracts", async () => {
  const source = { ...range, snapshot_id: eth.snapshot_id, filed_reference: "ref", cutoff: range.end, origin: "first" };
  vi.stubGlobal("fetch", async () => Response.json({ experiments: [], choices: [btc, eth] }));
  render(<MemoryRouter><Experiments project={project} source={source} /></MemoryRouter>);
  const opener = screen.getByRole("button", { name: "Draft offline experiment" });
  opener.focus();
  fireEvent.click(opener);
  expect(await screen.findByLabelText(eth.instrument)).toHaveValue(eth.snapshot_id);
  expect(screen.getByLabelText(btc.instrument)).toHaveValue("");
  expect(screen.getByDisplayValue(/three maker/)).toBeVisible();
  expect(screen.getByText(/Original snapshot.*first/)).toBeVisible();
  fireEvent.keyDown(document, { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(opener).toHaveFocus();
});

it("keeps a partial draft editable without offering approval", async () => {
  const incomplete = { ...plan, markets: [{ ...plan.markets[0], inputs: [], rules: { tick: "0.1", limits: { min: 1 } } }],
    rules: { A: "Only A", B: "Only B", Timing: "After close" }, reason: "Review gap" };
  const panel = await open(() => ({ ...draft, plan: incomplete }), [draft], [btc]);
  expect(panel.getByLabelText(eth.instrument)).toHaveValue("");
  expect(panel.getByLabelText(btc.instrument)).toHaveValue(btc.snapshot_id);
  fireEvent.change(panel.getByLabelText("Plans and runs"), { target: { value: "exp/1/" } });
  expect(await panel.findByRole("button", { name: "Confirm and backtest offline" })).toBeDisabled();
  expect(panel.getByText(/tick 0.1/)).toHaveTextContent('limits {"min":1}');
  expect(panel.getByText(/Reason for revision.*Review gap/)).toBeVisible();
  expect(panel.getByText("Timing · After close")).toBeVisible();
  expect(panel.queryByText(/^[AB] · Only/)).toBeNull();
  expect(panel.queryByLabelText(/Maker rate/)).toBeNull();
  fireEvent.click(panel.getByRole("button", { name: "Edit plan" }));
  expect(panel.getByLabelText(eth.instrument)).toHaveValue("");
  expect(panel.getByLabelText(btc.instrument)).toHaveValue("");
  fireEvent.click(panel.getByRole("button", { name: "Cancel" }));
  expect(panel.getByRole("button", { name: "Edit plan" })).toBeEnabled();
});

it("keeps archived drafts read-only and opens exact filed sources", async () => {
  const filed = { ...plan.evidence.against[0], revision_id: "r7", revision: 7, line: 2, filed_reference: "rev@sha" };
  const evidence = { ...plan.evidence, support: [filed], against: [] };
  const panel = await open(() => ({ ...draft, plan: { ...plan, evidence } }), [draft, { ...draft, revision: 2 }]);
  fireEvent.change(await panel.findByLabelText("Plans and runs"), { target: { value: "exp/1/" } });
  expect(await panel.findByText(/Archived revision/)).toBeVisible();
  expect(panel.queryByText("Edit plan")).toBeNull();
  expect(panel.queryByText("Confirm and backtest offline")).toBeNull();
  expect(panel.getByText(/note_2.*r7.*L2/)).toBeVisible();
  expect(panel.getByRole("link", { name: "View source" })).toHaveAttribute("href", "/projects/prj_1?note=rev%40sha");
});

it("locks pending actions and replaces the confirmed draft with one run", async () => {
  const pending = Promise.withResolvers<unknown>();
  const creation = Promise.withResolvers<unknown>();
  const panel = await open(url => url.pathname.endsWith("/confirm") ? pending.promise : creation.promise);
  fireEvent.change(await panel.findByLabelText("Research question"), { target: { value: question } });
  const create = panel.getByRole("button", { name: "Draft plan" });
  fireEvent.click(create);
  expect(create).toBeDisabled();
  expect(panel.getByRole("progressbar")).toBeVisible();
  await act(async () => creation.resolve(draft));
  const confirm = panel.getByRole("button", { name: "Confirm and backtest offline" });
  const history = panel.getByLabelText("Plans and runs");
  expect(history).toBeEnabled();
  fireEvent.click(confirm);
  expect(confirm).toBeDisabled();
  expect(history).toBeDisabled();
  expect(panel.getByText("Backtesting offline")).toBeVisible();
  await act(async () => pending.resolve(original));
  expect(history).toBeEnabled();
  expect(history).toHaveValue("exp/1/old");
  expect(within(history).getAllByRole("option")).toHaveLength(2);
  expect(panel.queryByText(/Review notes/)).toBeNull();
  expect(panel.queryByRole("progressbar")).toBeNull();
});

it("shows pending history reads and rejects a different experiment at the same revision", async () => {
  const pending = Promise.withResolvers<unknown>();
  const panel = await openRun(() => pending.promise);
  expect(panel.getByRole("progressbar")).toBeVisible();
  await act(async () => pending.resolve({ ...original, experiment_id: "other" }));
  expect(panel.getByRole("alert")).toBeVisible();
  expect(panel.queryByRole("progressbar")).toBeNull();
  expect(panel.queryByText("Original report")).toBeNull();
});

it("does not expose private errors if listing the project fails", async () => {
  vi.stubGlobal("fetch", async () => Response.json({ detail: "private /ledger" }, { status: 409 }));
  render(<MemoryRouter><Experiments project={project} /></MemoryRouter>);
  fireEvent.click(screen.getByRole("button", { name: "Offline experiments" }));
  expect(await screen.findByRole("alert")).not.toHaveTextContent("private");
  expect(screen.queryByRole("progressbar")).toBeNull();
});

it("drills down by tier, role and exit without mixing the matched entry population", async () => {
  const maker = { ...fill, leg: "entry", role: "maker", trade_id: "t1", fee: "0.2" };
  const fills = [
    maker,
    { ...maker, sequence: 5, tier: 1, trade_id: "t2", role: "taker" },
    { ...maker, sequence: 6, tier: 0, trade_id: "t3", leg: "exit" },
  ];
  const values = { ...table, A: { ...table.A, maker: "0.2", vwap: "99", tier2_fills: 1, exit_fills: 1 } };
  const panel = await openRun(() => ({
    ...report, paths: { ...report.paths, "BTC-A": { ...report.paths["BTC-A"], events: [order, ...fills] } },
    comparisons: { BTC: { ...report.comparisons.BTC, whole: values, paired: values } },
  }));
  const whole = within(await panel.findByRole("table", { name: "BTC · Full period" }));
  const selector = panel.getByRole("combobox", { name: "BTC · Full period" });
  expect(within(selector).getByText("A · Tier 1")).toHaveAttribute("value", "tier1_");
  expect(within(selector).getByText("Exits")).toHaveAttribute("value", "exit_");
  expect(panel.getAllByText("Exits")).toHaveLength(1);
  expect(whole.getByRole("row", { name: /Weighted price/ })).toHaveTextContent("USDT/BTC");
  expect(within(whole.getByRole("row", { name: /Weighted price/ })).queryByRole("button")).toBeNull();
  fireEvent.click(whole.getByRole("button", { name: "A · Maker fees · 0.2" }));
  const events = () => panel.getByRole("region", { name: /BTC · Full period/ });
  expect(events()).toHaveTextContent("trade_id t1");
  expect(events()).not.toHaveTextContent(/t2|t3|submit|No matching records/);
  fireEvent.change(selector, { target: { value: "tier2_" } });
  expect(whole.getByRole("row", { name: /Fills/ })).toHaveTextContent("1——");
  fireEvent.click(whole.getByRole("button", { name: "A · Fills · 1" }));
  expect(events()).toHaveTextContent("trade_id t1");
  expect(events()).not.toHaveTextContent(/t2|t3|submit/);
  fireEvent.change(selector, { target: { value: "exit_" } });
  fireEvent.click(whole.getByRole("button", { name: "A · Fills · 1" }));
  expect(events()).toHaveTextContent("trade_id t3");
  expect(events()).not.toHaveTextContent(/t1|t2/);
  fireEvent.click(within(events()).getByRole("button", { name: "Close" }));
  expect(panel.queryByRole("region", { name: /BTC · Full period/ })).toBeNull();
});

it("opens the last wealth minute and can review earlier marks and the original export", async () => {
  const download = vi.spyOn(downloads, "downloadBlob").mockImplementation(() => undefined);
  const minutes = [
    { time: 120000, wealth: "50000", mark: "101", position: "0", floating: "0" },
    { time: 180000, wealth: "50005", mark: "102", position: "6", floating: "5" },
  ];
  const panel = await openRun(() => ({
    ...report, paths: { ...report.paths, "BTC-A": { ...report.paths["BTC-A"], minutes } },
  }));
  const receipt = await panel.findByText("A · Events and receipts · a");
  expect(panel.queryByText(/#1 .* signal/)).toBeNull();
  fireEvent.click(receipt);
  expect(await panel.findByText(/#1 .* signal/)).toBeVisible();
  const slider = panel.getByRole("slider");
  expect(slider).toHaveAttribute("max", "1");
  expect(panel.getByText(/Wealth 50005 USDT/)).toHaveTextContent("Mark 102");
  fireEvent.change(slider, { target: { value: "0" } });
  expect(panel.getByText(/Wealth 50000 USDT/)).toHaveTextContent("Mark 101");
  fireEvent.click(panel.getByRole("button", { name: "Export report" }));
  expect(download).toHaveBeenCalledWith(expect.any(Blob), "old.md");
});

it("keeps the note text after a failed save and closes only the active replay on Escape", async () => {
  const panel = await openRun((url, body) => {
    if (body) return Response.json({ detail: "private /ledger" }, { status: 409 });
    return url.pathname.endsWith("/bars") ? candles() : report;
  });
  fireEvent.click(await panel.findByRole("button", { name: /Included.*BTC/ }));
  const replay = within(await screen.findByRole("dialog", { name: "Vela · BTC" }));
  const note = await replay.findByLabelText("Review note");
  fireEvent.change(note, { target: { value: "Review fee" } });
  fireEvent.click(replay.getByRole("button", { name: "Save note" }));
  expect(await replay.findByText(/Unable to load or save/)).toBeVisible();
  expect(note).toHaveValue("Review fee");
  fireEvent.keyDown(document, { key: "Escape" });
  expect(screen.queryByRole("dialog", { name: "Vela · BTC" })).toBeNull();
  expect(panel.getByText("本批样本不支持")).toBeVisible();
});

it("pins exact signal and anomaly references when more than one signal exists", async () => {
  const second = { ...decision, signal_id: "BTC-USDT-SWAP.OKX:long:240000", time: 240000, sequence: 6 };
  const anomaly = { ...report.comparisons.BTC.anomalies[0], sequence: 99 };
  const panel = await openRun(url => url.pathname.endsWith("/bars") ? candles() : {
    ...report,
    paths: { ...report.paths, "BTC-A": { ...report.paths["BTC-A"], events: [...report.paths["BTC-A"].events, second] } },
    comparisons: { BTC: { ...report.comparisons.BTC, included: [signal, second.signal_id], anomalies: [anomaly] } },
  });
  fireEvent.click(await panel.findByRole("button", { name: /Included.*240000/ }));
  const replay = within(await screen.findByRole("dialog", { name: "Vela · BTC" }));
  expect(await replay.findByRole("button", { current: "step" })).toHaveTextContent(second.signal_id);
  fireEvent.click(replay.getByRole("button", { name: "Back to report" }));
  fireEvent.click(panel.getByRole("button", { name: /部分成交后撤余/ }));
  const broken = within(await screen.findByRole("dialog", { name: "Vela · BTC" }));
  expect(await broken.findByRole("alert")).toHaveTextContent("Gap");
});

it("reports unavailable candles without falling back to a different source", async () => {
  const panel = await openRun(url => url.pathname.endsWith("/bars") ? Response.json({}, { status: 409 }) : report);
  fireEvent.click(await panel.findByRole("button", { name: /Included.*BTC/ }));
  const replay = within(await screen.findByRole("dialog", { name: "Vela · BTC" }));
  expect(await replay.findByRole("alert")).toHaveTextContent("Gap");
});

it("limits drilldowns to paths present in an incomplete archive", async () => {
  const panel = await openRun(() => ({ ...report, paths: { "BTC-A": report.paths["BTC-A"] } }));
  const table = within(await panel.findByRole("table", { name: "BTC · Full period" }));
  expect(table.getByRole("button", { name: "A · Fills · 3" })).toBeEnabled();
  expect(table.queryByRole("button", { name: "B · Fills · 2" })).toBeNull();
});

it("keeps approval blocked on input issues and discards only the selected revision", async () => {
  const evidence = { ...plan.evidence, against: [{ ...plan.evidence.against[0], revision_id: "rev-1" }] };
  const blocked = { ...draft, plan: { ...plan, evidence, issues: ["Mismatched UTC range"],
    markets: plan.markets.map(item => ({ ...item, gaps: ["Missing mark " + item.instrument] })) } };
  const writes: unknown[] = [];
  const panel = await open((url, body) => {
    if (url.pathname.includes("/sources/")) return Response.json({}, { status: 409 });
    if (!body) return blocked;
    writes.push([url.pathname, body]);
    return { ...blocked, status: "discarded" };
  }, [blocked]);
  fireEvent.change(await panel.findByLabelText("Plans and runs"), { target: { value: "exp/1/" } });
  expect(await panel.findByText("Mismatched UTC range")).toBeVisible();
  expect(panel.getByText(/Gap.*Missing mark BTC/)).toBeVisible();
  expect(panel.getByRole("button", { name: "Confirm and backtest offline" })).toBeDisabled();
  fireEvent.click(panel.getByRole("button", { name: "View source" }));
  expect(await panel.findByRole("alert")).toHaveTextContent("Gap");
  fireEvent.click(panel.getByRole("button", { name: "Discard draft" }));
  expect(await panel.findByText(/exp · r1 · discarded/)).toBeVisible();
  expect(panel.queryByText("Edit plan")).toBeNull();
  expect(writes).toEqual([[base + "/experiments/exp/discard", { revision: 1, fingerprint: "f1" }]]);
});

it("only restores the selected incomplete archive without starting a new run", async () => {
  const writes: unknown[] = [];
  const panel = await openRun((url, body) => {
    if (!body) return { ...original, status: "incomplete", report: undefined };
    writes.push([url.pathname, body]);
    return original;
  });
  fireEvent.click(await panel.findByRole("button", { name: "Restore archive" }));
  expect(await panel.findByText("Original report")).toBeInTheDocument();
  expect(writes).toEqual([[base + "/experiments/exp/restore", { revision: 1, fingerprint: "f1", run_id: "old" }]]);
});
