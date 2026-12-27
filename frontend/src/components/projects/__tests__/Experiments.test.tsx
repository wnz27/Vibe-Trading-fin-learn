import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import type { OHLCV } from "@luxalgo/vela";
import { Projects } from "@/pages/Projects";
import { Evidence } from "../Evidence";

// jsdom has no canvas. Exercise the chart adapter and cursor with the renderer boundary
// stubbed here. test/experiments.mjs checks the real Vela frame in Chrome.
let paint: (frame: { bars: OHLCV[] }) => void;
vi.mock("@luxalgo/vela/plugin", () => ({
  registerRendererLayer: ({ create }) => { paint = create().render; },
  unregisterRendererLayer: vi.fn(),
}));
vi.mock("@luxalgo/vela", () => ({
  Vela: class {
    market;
    renderer = { set: vi.fn(), onClick: vi.fn(), onCrosshairMove: vi.fn(), setExternalCrosshair: vi.fn() };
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

async function open(load: (url: URL, data?: Record<string, unknown>) => unknown, experiments: unknown[] = []) {
  vi.stubGlobal("fetch", async (path: string, options: RequestInit) => {
    const url = new URL(path, "http://localhost");
    if (url.pathname === base) return Response.json({
      project: { project_id: project, name: "Study", status: "active" }, notes: [], ideas: [], links: [],
    });
    if (url.pathname === base + "/experiments" && !options.body) return Response.json({ experiments, choices: [btc, eth] });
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
  const panel = await open(url => {
    if (url.pathname.startsWith(base + "/experiments/sources/")) {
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
  fireEvent.click(first);
  expect(await panel.findByText("First version")).toBeVisible();
  fireEvent.click(second);
  expect(await panel.findByRole("alert")).toHaveTextContent("Gap");
  expect(panel.queryByText("Invalid body")).toBeNull();
  expect(panel.getByRole("link")).toHaveAttribute("href", news.url);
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
const path = { ...range, instrument: btc.instrument, received: { trade: "hash" }, minutes: [], closing: {} };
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
    series: { interval: "1m", price_type: "trade" }, gaps: [],
    bars: [60_000, 120_000, 180_000].map(time => ({ time, close_time: time + 60_000,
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
  fireEvent.click(await panel.findByRole("button", { name: /部分成交后撤余/ }));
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
  fireEvent.change(replay.getByLabelText("Review note"), { target: { value: "Incomplete second tier" } });
  fireEvent.click(replay.getByRole("button", { name: "Save note" }));
  expect(await replay.findByText("Note saved")).toBeVisible();
  expect(writes).toEqual([[base + "/experiments/exp/notes", {
    revision: 1, fingerprint: "f1", run_id: "old", path_id: "a", sequence: 4, text: "Incomplete second tier",
  }]]);
  fireEvent.click(replay.getByRole("button", { name: "Back to report" }));
  expect(panel.getByText("本批样本不支持")).toBeVisible();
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
  fireEvent.click(replay.getByRole("button", { name: /A #4.*role maker/ }));
  expect(current()).toHaveTextContent("0 → 4");
  expect(replay.queryByText(/A #5|B #4/)).toBeNull();
  fireEvent.click(replay.getByRole("button", { name: "Next event" }));
  expect(current()).toHaveTextContent(/B #4.*role taker/);
  expect(replay.getByLabelText("Vela")).toHaveTextContent("1970-01-01 00:02:00Z");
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
      "ETH-A": { ...path, instrument: eth.instrument, path_id: "ETH-A", arm: "A", events: [first] },
      "ETH-B": { ...path, instrument: eth.instrument, path_id: "ETH-B", arm: "B", events: [first, skip] },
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
});

it("shows the source window, changed snapshot and exact citation selected for analysis", async () => {
  const source = { ...range, filed_reference: "review-r1", origin: "before", snapshot_id: "after", cutoff: range.end };
  const cited = { ...plan.evidence.against[0], revision_id: "note_2_r1", line: 2, after_cutoff: true };
  const evidence = { ...plan.evidence, against: [cited, { ...cited, line: 3 }], selected: [cited], unknown: ["No mark"] };
  const panel = await open(() => ({ ...draft, plan: { ...plan, source, evidence } }), [draft]);
  fireEvent.change(await panel.findByLabelText("Plans and runs"), { target: { value: "exp/1/" } });
  expect(await panel.findByText(/review-r1.*after.*Original snapshot.*before/)).toBeVisible();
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
