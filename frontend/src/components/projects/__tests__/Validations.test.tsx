import { fireEvent, render, screen, within } from "@testing-library/react";
import { Experiments } from "../Experiments";
import { Validations } from "../Validations";

const project = "prj_1";
const base = "/api/projects/" + project;
const url = base + "/validations";
const source = { experiment_id: "exp", revision: 2, run_id: "old", report_revision: "report@1" };
const experiment = {
  ...source, plan: { question: "Maker vs taker?", hypothesis: "Lower fees", criteria: "Same volume", source: {},
    markets: [], defaults: {}, evidence: { support: [], against: [], unknown: [] }, parameters: { volume: "2" }, rules: {}, issues: [], changes: [] },
  progress: {}, notes: [], status: "complete", report: "Original report",
};
const day = 86_400_000;
const choices = [1, 2, 3].map(i => ({ id: "w" + i, start: i * day, end: (i + 1) * day, fingerprint: "checksum" + i }));
const draft = {
  validation_id: "val_1", revision: 1, status: "draft", fingerprint: "draft-1", reason: "", question: "Maker vs taker?",
  source: { ...source, freeze_id: "frozen", hypothesis: "Lower fees", criteria: "Same volume", parameters: { volume: "2" },
    results: { BTC: { pairs: 1, conclusion: "Unsupported" } }, development_end: "1970-01-01", reproduced: true },
  identities: { BTC: { instrument: "BTC-USDT-SWAP.OKX", path_id: "BTC-A", source_hash: "code", parameters_hash: "params", assumptions_hash: "rules" } },
  issues: ["Missing risk criteria"], criteria: {}, windows: [], holdout: null, roster: [], qualifications: {},
};
const writes: unknown[] = [];
function server(respond: (path: string, body?: object) => unknown, validations: unknown[] = []) {
  vi.stubGlobal("fetch", async (path: string, options: RequestInit) => {
    if (path === base + "/experiments" && !options.body) return Response.json({ experiments: [experiment], choices: [] });
    if (path.startsWith(base + "/experiments/exp?")) return Response.json(experiment);
    if (path === url && !options.body) return Response.json({ validations, choices });
    const body = options.body ? JSON.parse(String(options.body)) : undefined;
    if (body) writes.push([path, body]);
    const result = await respond(path, body);
    return result instanceof Response ? result : Response.json(result);
  });
}
afterEach(() => { vi.unstubAllGlobals(); writes.length = 0; });

it("starts from the specified P3 report and leaves missing criteria unapproved", async () => {
  server(() => draft);
  render(<Experiments project={project} initial={source} />);
  fireEvent.click(screen.getByRole("button", { name: "Experiment report" }));
  fireEvent.click(await screen.findByRole("button", { name: "Start validation" }));
  const panel = within(await screen.findByRole("dialog", { name: "Strategy review" }));
  expect(await panel.findByText("Missing risk criteria")).toBeVisible();
  expect(panel.getByText(/BTC.*Matched entries.*Unsupported/)).toHaveTextContent(/BTC.*1/);
  expect(panel.getByText("Lower fees · Same volume")).toHaveTextContent("Same volume");
  expect(panel.getByLabelText(/Max. drawdown/)).toHaveValue("");
  expect(panel.queryByRole("button", { name: "Confirm criteria and validate" })).toBeNull();
  expect(writes).toEqual([[url, source]]);
});

it.each([
  ["原实验存在未解决的复现差异", "原实验存在未解决的复现差异"],
  ["broker statement for Alice", "Unable to verify this version"],
])("shows only review diagnostics after a conflict (%s)", async (detail, expected) => {
  server(() => Response.json({ detail }, { status: 409 }));
  render(<Validations project={project} source={source} />);
  fireEvent.click(screen.getByRole("button", { name: "Start validation" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(expected);
});

const criteria = {
  development_end: "1970-01-01", basis: "No other sample", observation_days: 2, regime_pct: "0.05",
  regimes: { up: 1, down: 1, flat: 0 }, cutoff_minutes: 300,
  min_pairs: 2, min_closed: 2, min_common_days: 3, final_min_pairs: 2, final_min_closed: 2, passing_windows: 2,
  min_return_pct: "0", min_excess_pp: "1", max_drawdown_pct: "20", recovery_minutes: 3, recovery_required: true,
  parameter: "volume", low: "1.8", high: "2.2", maker_bps: "1", taker_bps: "1", slippage_bps: "2",
  max_drop_pp: "2", max_drawdown_increase_pp: "2", scenario_windows: 2,
};
const plan = { ...draft, revision: 2, fingerprint: "fresh", criteria, issues: [], windows: choices.slice(0, 2),
  holdout: choices[2], reason: "Initial limits", notes: [] };
const waiting = { ...plan, status: "waiting", roster: ["BTC"], lock_id: "locked",
  approval: { owner: "owner", approved_at: "2026-01-02" } };
const receipt = { ...waiting, status: "complete", receipt: "R", report_revision: "val_r2" };
const click = async (name: string) => fireEvent.click(await screen.findByRole("button", { name }));

async function review(item = plan) {
  render(<Validations project={project} />);
  await click("Strategy review");
  fireEvent.change(await screen.findByLabelText("Validation revisions"), { target: { value: item.validation_id + "/" + item.revision } });
  await screen.findByText(/BTC.*Matched entries.*Unsupported/);
}

it("submits a new revision before approval and sends the read-only roster only on the second click", async () => {
  const revised = { revision: 3, fingerprint: "exact" };
  server(path => {
    if (path.endsWith("/revise")) return { ...plan, ...revised };
    if (path.endsWith("/confirm")) return { ...waiting, ...revised };
    if (path.endsWith("/final")) return { ...receipt, ...revised };
    return plan;
  }, [plan]);
  await review();
  await click("Revise criteria");
  expect(screen.queryByRole("button", { name: "Confirm criteria and validate" })).toBeNull();
  fireEvent.change(screen.getByLabelText(/Max. drawdown/), { target: { value: "19.9900" } });
  fireEvent.change(screen.getByLabelText("Reason for revision"), { target: { value: "Tighter limit" } });
  await click("Save revision");
  await click("Confirm criteria and validate");
  expect(await screen.findByText(/single use/)).toBeVisible();
  expect(writes).toEqual([
    [url + "/val_1/revise", { revision: 2, fingerprint: "fresh", reason: "Tighter limit", windows: ["w1", "w2"], holdout: "w3",
      criteria: { ...criteria, max_drawdown_pct: "19.9900" } }],
    [url + "/val_1/confirm", { ...revised, confirm: true }],
  ]);
  expect(screen.queryByRole("checkbox", { name: /BTC/ })).toBeNull();
  await click("Lock roster and activate holdout");
  expect(writes[2]).toEqual([url + "/val_1/final", { ...revised, lock_id: "locked", confirm: true, roster: ["BTC"] }]);
});

it("offers no holdout action with an empty list", async () => {
  const screened = { ...waiting, status: "screened", roster: [] };
  server(() => screened, [screened]);
  await review();
  expect(screen.queryByRole("button", { name: "Lock roster and activate holdout" })).toBeNull();
  expect(screen.getByText("No candidates passed screening.")).toBeVisible();
  expect(writes).toHaveLength(0);
});

it("checks the exact retained identity again after suspension and fails closed on a missing receipt", async () => {
  const qualified = { ...receipt, qualifications: { BTC: { status: "active", history: [] } } };
  const suspended = { ...receipt, qualifications: { BTC: { status: "suspended", history: [
    { before: "active", after: "suspended", reason: "Review correction", time: "2026-01-03", owner: "owner" },
  ] } } };
  let checks = 0;
  server(path => {
    if (path.endsWith("/qualification")) return suspended;
    if (path.endsWith("/check")) return ++checks === 1 ? { allowed: true, reason: "Confirmed", status: "active", report_revision: "val_r2" }
      : Response.json({}, { status: 503 });
    return qualified;
  }, [qualified]);
  await review();
  await click("BTC · Check P5 eligibility");
  expect(await screen.findByText(/Allowed.*Confirmed/)).toBeVisible();
  expect(writes[0]).toEqual([url + "/val_1/check", { revision: 2, receipt: "R", ...draft.identities.BTC }]);
  fireEvent.change(screen.getByLabelText("BTC · Reason for change"), { target: { value: "Review correction" } });
  await click("Suspend");
  expect(await screen.findByRole("button", { name: "Resume" })).toBeVisible();
  expect(writes[1]).toEqual([url + "/val_1/qualification", {
    revision: 2, fingerprint: "fresh", base: "BTC", action: "suspend", reason: "Review correction",
  }]);
  expect(screen.queryByText(/Allowed/)).toBeNull();
  await click("BTC · Check P5 eligibility");
  expect(await screen.findByText(/Denied.*Unable to verify/)).toBeVisible();
  expect(writes).toHaveLength(3);
});

const peak = 3 * day + 60_000;
const drop = { peak_time: peak, peak: "110", trough_time: peak + 60_000, trough: "88", recovery_time: peak + 180_000,
  depth_pct: "20", minutes: 3, from_trough_minutes: 2 };
const arm = { path_id: "a", return_pct: "10", max_drawdown_pct: "20", deepest: drop, slowest: drop,
  drawdowns: [drop], closed: 2, open: 0, candidates: 2, submitted: 3, unfilled: 3, fill_rate: "0", completion: "0",
  fee_per_10000: null, paired: { submitted: 3, unfilled: 3, fill_rate: "0", completion: "0", fee_per_10000: null } };
const result = {
  ...receipt, stages: { final: { run_id: "run_final", access: [] } },
  final: {
    checks: { BTC: [] }, verdicts: { BTC: "fail" },
    rows: [{ window: "w3", scenario: "original", base: "BTC", start: 3 * day, end: 4 * day, pairs: 2, excluded: [],
      A: arm, B: { ...arm, path_id: "b" }, cash_pct: "0", excess_pp: "6", verdict: "fail", reason: "",
      checks: [{ metric: "A 最大回撤", unit: "%", value: "20", threshold: "19.99", delta: "0.01", status: "fail",
        operator: "<=", required: true, reason: "未达标" }] }],
    portfolio: { common_days: 0, missing_days: [], loss_days: 0, correlation: null, reason: "缺另一候选", days: [] },
  },
};

function replay(snapshot: string) {
  const shared = { instrument: "BTC-USDT-SWAP.OKX", start: 3 * day, end: 4 * day, freeze_id: result.fingerprint,
    run_id: "run_final", received: { trade: "abc" }, events: [{ time: peak, sequence: 1, kind: "OrderPlaced" }],
    minutes: ["110", "88", "99", "110"].map((wealth, i) => ({ time: peak + i * 60_000, wealth, mark: "100" })) };
  return {
    view: { snapshot_id: snapshot, instrument: { id: shared.instrument }, bars: [],
      series: { start: shared.start, end: shared.end, price_type: "trade", interval: "1m" }, gaps: [] },
    input: { snapshot_id: "original", checksum: "abc", start: shared.start, end: shared.end },
    paths: [{ ...shared, arm: "A", path_id: "a" }, { ...shared, arm: "B", path_id: "b" }],
  };
}

it("navigates both ledgers independently of a missing candle when replay bindings match", async () => {
  server(path => path.includes("/replay?") ? replay("original") : result, [result]);
  await review();
  fireEvent.click(screen.getByText("BTC · w3 · Original"));
  await click("Vela · A · Trough");
  const timeline = within(await screen.findByRole("dialog", { name: /Vela/ }));
  expect(await timeline.findAllByText(/88 USDT/)).toHaveLength(2);
  expect(timeline.getByRole("alert")).toBeVisible();
  await click("A · Recovery");
  expect(timeline.getByRole("slider")).toHaveValue(String(drop.recovery_time));
  fireEvent.click(timeline.getByRole("button", { name: /B #1/ }));
  expect(timeline.getByRole("slider")).toHaveValue(String(peak));
  expect(timeline.getByRole("button", { name: /B #1/ })).toHaveAttribute("aria-current", "step");
  expect(writes).toHaveLength(0);
});

it("preserves a failed window and refuses to draw a substituted trade snapshot", async () => {
  const reads: string[] = [];
  server(path => {
    if (!path.includes("/replay?")) return result;
    reads.push(path);
    return replay("other");
  }, [result]);
  await review();
  expect(screen.getByText(/缺另一候选/)).toBeVisible();
  fireEvent.click(screen.getByText("BTC · w3 · Original"));
  expect(screen.getByRole("row", { name: /A 最大回撤/ })).toHaveTextContent(/19.99.*20.*0.01.*未达标/);
  expect(screen.getByText("Paired entries").closest("table")).toHaveTextContent(/0%.*No sample/);
  expect(reads).toHaveLength(0);
  await click("Vela · A · Trough");
  expect(await screen.findByRole("alert")).toHaveTextContent("Gap");
  expect(reads).toEqual([url + "/val_1/replay?revision=2&window=w3&scenario=original&base=BTC"]);
});

it("separates a prefix difference from approval, registration and first read times", async () => {
  const failed = { ...plan, status: "failed", exposure_end: "1970-01-03",
    difference: { window: "w1", field: "price", original: "90", replay: "91", time: day + 60_000, path_id: "BTC-A" },
    stages: { rolling: { run_id: "run_study", registered_at: "2026-01-10T10:01:00Z", access: [
      { window: "w1", opened_at: "2026-01-10T10:02:00Z", warmup: { start: 0, end: day } },
    ] } } };
  server(() => failed, [failed]);
  await review();
  expect(screen.getByText(/BTC-A.*price/)).toHaveTextContent(/90.*91/);
  expect(screen.getByText(/Exposed through/)).toHaveTextContent("1970-01-03");
  fireEvent.click(screen.getByText("Registrations and access"));
  expect(screen.getByText(/run_study/)).toHaveTextContent(/2026-01-10T10:01:00Z/);
  expect(screen.getByText(/2026-01-10T10:02:00Z/)).toHaveTextContent(/1970-01-01.*1970-01-02/);
  expect(writes).toHaveLength(0);
});

it("can refresh an interrupted run and restore publication without confirming again", async () => {
  const running = { ...waiting, status: "running" };
  server(path => path.endsWith("/restore") ? { ...running, status: "failed", error: "Execution interrupted" } : running, [running]);
  await review();
  await click("Refresh status");
  await click("Restore publication");
  expect(await screen.findByText("Execution interrupted")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Lock roster and activate holdout" })).toBeNull();
  expect(writes).toEqual([[url + "/val_1/restore", { revision: 2, fingerprint: "fresh" }]]);
});

it("compares two approved revisions without running the older one", async () => {
  const newer = { ...waiting, revision: 3, fingerprint: "new", reason: "Change risk", criteria: { ...criteria, max_drawdown_pct: "18" } };
  server(path => path.endsWith("revision=3") ? newer : waiting, [waiting, newer]);
  await review(newer);
  await click("Compare r2 → r3");
  expect(await screen.findByText(/Max. drawdown.*20.*18/)).toBeVisible();
  expect(writes).toHaveLength(0);
});

it("keeps the report available but offers no state changes when the latest qualification is unreadable", async () => {
  const unknown = { ...receipt, qualifications: { BTC: { status: "unknown", history: [] } } };
  server(() => unknown, [unknown]);
  await review();
  expect(screen.getByText(/BTC-USDT-SWAP.OKX.*Unknown/)).toBeVisible();
  expect(screen.getByRole("button", { name: "Export review" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "Resume" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Revoke" })).toBeNull();
  expect(writes).toHaveLength(0);
});

it("rejects a non-boolean admission even with a matching active receipt", async () => {
  const malformed = { allowed: "false", status: "active", reason: "Malformed", report_revision: "val_r2" };
  server(path => path.endsWith("/check") ? malformed : receipt, [receipt]);
  await review();
  await click("BTC · Check P5 eligibility");
  expect(await screen.findByText(/Denied.*Unable to verify/)).toBeVisible();
  expect(screen.queryByText(/Allowed/)).toBeNull();
});

it("drops a prior allow when refreshing the report fails", async () => {
  let reads = 0;
  server(path => {
    if (path.endsWith("/check")) return { allowed: true, reason: "Confirmed", status: "active", report_revision: "val_r2" };
    return ++reads === 1 ? receipt : Response.json({}, { status: 409 });
  }, [receipt]);
  await review();
  await click("BTC · Check P5 eligibility");
  expect(await screen.findByText(/Allowed.*Confirmed/)).toBeVisible();
  await click("Refresh status");
  expect(await screen.findByRole("alert")).toHaveTextContent("Unable to verify");
  expect(screen.queryByText(/Allowed.*Confirmed/)).toBeNull();
});

it("keeps edits unapproved if saving returns the previous revision", async () => {
  server(() => plan, [plan]);
  await review();
  await click("Revise criteria");
  fireEvent.change(screen.getByLabelText("Reason for revision"), { target: { value: "New sample" } });
  await click("Save revision");
  expect(await screen.findByRole("alert")).toHaveTextContent("Unable to verify");
  expect(screen.getByLabelText("Reason for revision")).toHaveValue("New sample");
  expect(screen.queryByRole("button", { name: "Confirm criteria and validate" })).toBeNull();
});

it("shows aggregate counts and joint losses without changing individual decisions", async () => {
  const day = { pnl: "-3", return_pct: "-0.3", weight_pct: "50" };
  const aggregate = { ...result, rolling: { ...result.final, verdicts: { BTC: "pass" },
    checks: { BTC: [{ metric: "Matched windows", required: true, value: 2, total: 3, unknown: 1, status: "pass",
      operator: ">=", threshold: 2, worst_window: "w2" }] },
    portfolio: { correlation: "0.71", common_days: 3, missing_days: ["1970-01-02"], loss_days: 1,
      worst_day: { date: "1970-01-03", BTC: "-3", ETH: "-3" },
      days: [{ date: "1970-01-03", BTC: day, ETH: day }] },
  } };
  server(() => aggregate, [aggregate]);
  await review();
  expect(screen.getByRole("row", { name: /Matched windows/ })).toHaveTextContent(/2 \/ 3.*Unknown 1.*w2/);
  expect(screen.getByText(/Worst joint day/)).toHaveTextContent("BTC -3 / ETH -3 USDT");
  expect(screen.getByText(/Missing days/)).toHaveTextContent("1970-01-02");
  fireEvent.click(screen.getByText(/Absolute exposure share/));
  expect(screen.getByText(/ETH · -3 USDT/)).toHaveTextContent("50%");
  expect(writes).toHaveLength(0);
});

it("appends a trimmed review note and clears the old selection on snapshot lookup", async () => {
  server(path => {
    if (path.endsWith("/notes")) return { ...receipt, notes: [{ time: "2026-01-03", text: "Watch costs" }] };
    if (path === url + "?snapshot_id=other") return { validations: [], choices };
    return receipt;
  }, [receipt]);
  await review();
  fireEvent.change(screen.getByLabelText("Review note"), { target: { value: " Watch costs " } });
  await click("Save note");
  expect(await screen.findByText(/2026-01-03 · Watch costs/)).toBeVisible();
  fireEvent.click(screen.getByText(/Revisions · 1/));
  fireEvent.change(screen.getByLabelText("Find by snapshot ID"), { target: { value: "other" } });
  await click("Search");
  expect(await screen.findByText("No validation revisions found.")).toBeVisible();
  await click("Search");
  expect(screen.getByText("No validation revisions found.")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Export review" })).toBeNull();
  expect(writes).toEqual([[url + "/val_1/notes", { revision: 2, fingerprint: "fresh", text: "Watch costs" }]]);
});

it("requires a holdout before approving even if the server omitted the blocking issue", async () => {
  const missing = { ...plan, holdout: null };
  server(() => missing, [missing]);
  await review();
  expect(screen.queryByRole("button", { name: "Confirm criteria and validate" })).toBeNull();
  expect(screen.getByRole("button", { name: "Save revision" })).toBeVisible();
  expect(writes).toHaveLength(0);
});
