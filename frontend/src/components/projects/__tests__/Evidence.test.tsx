import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router";
import { NotePanel } from "../NotePanel";

// The external renderer needs real canvas and pointer events (covered in test/evidence.mjs).
vi.mock("@luxalgo/vela", () => ({ Vela: class { constructor() { throw new Error("Canvas unavailable"); } } }));

const reference = "note_123456789abc_r1@" + "b".repeat(64);
const project = "prj_123456789abc";
const note = {
  revision_id: reference.split("@")[0], identity_hash: "b".repeat(64), revision_number: 1,
  note_id: "note_123456789abc", project_id: project, subject: "Day two", content: "Original",
  verification_status: "unverified", evidence: [],
};

function Draft() {
  const { state } = useLocation();
  return state?.paperDraft && <output aria-label="Research draft">{state.paperDraft}</output>;
}

async function openReview(load: (url: URL) => unknown) {
  vi.stubGlobal("fetch", async (path: string) => {
    const url = new URL(path, "http://localhost");
    return Response.json(url.pathname.includes("/notes/") ? { note, revisions: [note] } : await load(url));
  });
  render(<MemoryRouter>
    <NotePanel projectId={project} noteId={reference} onClose={vi.fn()} onChanged={vi.fn()} />
    <Draft />
  </MemoryRouter>);
  const trigger = await screen.findByRole("button", { name: "View data evidence" });
  expect(screen.queryByRole("dialog", { name: "View data evidence" })).toBeNull();
  trigger.focus();
  fireEvent.click(trigger);
  return within(await screen.findByRole("dialog"));
}

afterEach(() => vi.unstubAllGlobals());

it("opens the exact filed revision and leaves the report readable without a link", async () => {
  const review = await openReview(url => {
    expect(url.pathname).toBe("/api/projects/" + project + "/evidence");
    expect(url.searchParams.get("filed_reference")).toEqual(reference);
    return { status: "unlinked", reason: "Missing receipt" };
  });
  expect(await review.findByText(/Missing receipt/)).toBeVisible();
  expect(review.getByRole("heading")).toHaveTextContent(note.revision_id);
  fireEvent.keyDown(document, { key: "Escape" });
  expect(screen.getByText("Original")).toBeVisible();
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.getByRole("button", { name: "View data evidence" })).toHaveFocus();
});

const range = { start: 60_000, end: 180_000, cutoff: 180_000 };
const series = { ...range, interval: "1m", price_type: "trade", adjustment: "na", source: "Offline" };
const choices = ["A", "B", "C"].map(symbol => ({
  snapshot_id: symbol + "-1", series, in_run: symbol === "A",
  instrument: { symbol, id: symbol + ".VENUE", name: symbol, venue: "VENUE", product: "perpetual",
    quote: "USD", unit: symbol, raw_unit: "contract", timezone: "UTC", price_step: "0.1", size_step: "1" },
}));
function view(index: number) {
  return {
    ...choices[index], ...range, origin: "A-1", choices, filed_reference: reference, status: "linked",
    bars: [], engine: [], run: null, references: [],
    gaps: [{ ...range, reason: "Missing bars " + index }],
    events: [{ kind: "news", source: "news", purpose: "review", snapshot_id: "news" + index, coverage: "partial",
      ...range, records: [{ id: "event", title: "Headline " + index, published_at: 60000, available_at: 120000 }] }],
  };
}

it("discards an invalid draft when returning to the already selected original review", async () => {
  const review = await openReview(() => view(0));
  const start = await review.findByLabelText("Start (UTC)");
  fireEvent.change(start, { target: { value: "1970-01-01T00:03" } });
  fireEvent.click(review.getByRole("button", { name: "Read interval" }));
  expect(review.getByRole("alert")).toHaveTextContent("The end must be after the start.");

  fireEvent.click(review.getByRole("button", { name: "Back to original review" }));
  expect(await review.findByText("Headline 0")).toBeVisible();
  expect(review.getByLabelText("Start (UTC)")).toHaveValue("1970-01-01T00:01");
  expect(review.queryByRole("alert")).toBeNull();
});

it("switches once, drops late arrivals and restores the original revision and range", async () => {
  const lateA = Promise.withResolvers<unknown>();
  const lateB = Promise.withResolvers<unknown>();
  let refreshA = true;
  const review = await openReview(url => {
    const id = url.searchParams.get("snapshot_id");
    if (!id) return view(0);
    expect(Object.fromEntries(url.searchParams)).toMatchObject({ filed_reference: reference, start: "60000", end: "180000", cutoff: "180000" });
    if (id === "A-1" && refreshA) {
      refreshA = false;
      return lateA.promise;
    }
    if (id === "B-1") return lateB.promise;
    return view(id === "C-1" ? 2 : 0);
  });
  expect(await review.findByText("Headline 0")).toBeVisible();
  const picker = review.getByRole("combobox", { name: "Instrument and snapshot" });
  expect(review.queryByText("Not used by the original run")).toBeNull();
  expect(review.getByText("No linked run")).toBeVisible();
  fireEvent.click(review.getByRole("button", { name: "Refresh" }));
  fireEvent.change(picker, { target: { value: "B-1" } });
  expect(review.queryByText("Headline 0")).toBeNull();
  fireEvent.change(picker, { target: { value: "C-1" } });
  expect(await review.findByText("Headline 2")).toBeVisible();
  await act(async () => lateB.resolve(view(1)));
  expect(review.queryByText("Headline 1")).toBeNull();
  expect(review.getByText(/Missing bars 2/)).toBeVisible();
  expect(review.queryByRole("link", { name: /Draft research/ })).toBeNull();
  expect(review.getByText("Not used by the original run")).toBeVisible();
  fireEvent.click(review.getByRole("button", { name: "Back to original review" }));
  expect(await review.findByText("Headline 0")).toBeVisible();
  await act(async () => lateA.resolve({ ...view(0), events: [], gaps: [{ ...range, reason: "Stale A" }] }));
  expect(review.queryByText(/Stale A/)).toBeNull();
  expect(review.getByText("Headline 0")).toBeVisible();
  expect(picker).toHaveValue("A-1");
});

it.each([0, 1, 2])("only drafts research for selection %i on explicit request", async index => {
  const bar = { time: 60000, close_time: 120000, published_at: 120000, available_at: 120000, trade_date: "1970-01-01",
    open: "101", high: "102", low: "99", close: "100", raw_volume: "5", volume: "0.05" };
  const review = await openReview(url => {
    const selected = choices.findIndex(item => item.snapshot_id === (url.searchParams.get("snapshot_id") ?? "A-1"));
    return { ...view(selected), bars: [bar], engine: [bar], events: [], gaps: [],
      run: selected === 1 ? null : { series_id: "daily-" + selected, fills: [], positions: [],
        inputs: [{ ...range, snapshot_id: choices[selected].snapshot_id, purpose: "trade", checksum: "check" }] },
    };
  });
  const picker = await review.findByRole("combobox");
  if (index) fireEvent.change(picker, { target: { value: choices[index].snapshot_id } });
  const link = await review.findByRole("link", { name: /Draft research/ });
  expect(screen.queryByLabelText("Research draft")).toBeNull();
  expect(link).toHaveAttribute("href", "/");
  fireEvent.click(link);
  const draft = await screen.findByLabelText("Research draft");
  expect(draft).toHaveTextContent(choices[index].instrument.id);
  expect(draft).toHaveTextContent(choices[index].snapshot_id);
  expect(draft).toHaveTextContent("[1970-01-01 00:01:00Z, 1970-01-01 00:03:00Z)");
  if (index === 1) expect(draft).not.toHaveTextContent("daily-");
  else expect(draft).toHaveTextContent("Daily ledger reference (read-only) · daily-" + index);
  if (index !== 0) expect(draft).not.toHaveTextContent(choices[0].instrument.id);
});

it("shows actual disclosure coverage and affected fields without treating incomplete searches as empty", async () => {
  const review = await openReview(() => ({
    ...view(0), events: [{ ...view(0).events[0], actual_start: 90000, actual_end: 150000, records: [],
      limitation: "Truncated by source", previous: "old", reason: "Updated",
      changes: { start: 90000, end: 120000, fields: ["title", "summary"] },
    }],
  }));
  expect(await review.findByText(/Truncated by source/)).toBeVisible();
  expect(review.getByText(/Actual coverage/)).toHaveTextContent("[1970-01-01 00:01:30Z, 1970-01-01 00:02:30Z)");
  expect(review.getByText(/title, summary/)).toHaveTextContent("[1970-01-01 00:01:30Z, 1970-01-01 00:02:00Z)");
  expect(review.queryByText("No matching disclosures")).toBeNull();
});

it("shows the requested window, preserves usable bars when v2 fails, and follows only that snapshot's references", async () => {
  const review = await openReview(url => {
    const cutoff = Number(url.searchParams.get("cutoff") ?? 180000);
    return {
      ...view(0), cutoff, gaps: [], bars: cutoff >= 120000 ? [{
        time: 60000, close_time: 120000, published_at: 120000, available_at: 120000, trade_date: "1970-01-01",
        open: "101", high: "102", low: "99", close: "100", raw_volume: "5", volume: "0.05",
      }] : [], engine_error: "Missing receipt", references: [{
        ...range, filed_reference: reference, purpose: "input", run_id: "rd2", snapshot_id: "A-1",
      }],
    };
  });
  expect(await review.findByText(/v2.*Missing receipt/)).toBeVisible();
  expect(await review.findByText(/Vela.*Chart unavailable/)).toBeVisible();
  expect(review.getByRole("cell", { name: "0.05" })).toBeVisible();
  expect(review.getByRole("link", { name: /note_123456789abc_r1/ })).toHaveAttribute("href",
    "/projects/" + project + "?note=" + encodeURIComponent(reference));
  fireEvent.change(review.getByLabelText("Decision cutoff (UTC)"), { target: { value: "1970-01-01T00:01:59" } });
  fireEvent.click(review.getByRole("button", { name: "Read interval" }));
  expect(await review.findByText(/No available bars/)).toBeVisible();
  expect(review.queryByRole("cell", { name: "0.05" })).toBeNull();
});

it("distinguishes exchange closures and late corrections from contemporaneous v2 readings", async () => {
  const row = { time: 60000, published_at: 130000, available_at: 130000, close_time: 120000, trade_date: "1970-01-01",
    open: "101", high: "102", low: "99", close: "100.1", raw_volume: "5", volume: "0.05" };
  const next = { ...row, time: 120000, close_time: 180000, available_at: 180000, volume: "0.07" };
  const review = await openReview(() => ({
    ...view(0), bars: [row, next], engine: [next],
    coverage: { expected: 2, actual: 2, duplicates: 0, closures: [{ status: "halt", start: 0, end: 60000 }] },
  }));
  expect(await review.findByText(/Trading halt/)).toBeVisible();
  const rows = review.getAllByRole("row").slice(-2);
  expect(within(rows[0]).getByText("No matching bar")).toBeVisible();
  expect(within(rows[1]).getAllByText("0.07")).toHaveLength(2);
});

it("keeps replay diagnostics and the original input visible together", async () => {
  const bar = { time: 60000, close_time: 120000, published_at: 120000, available_at: 120000, trade_date: "1970-01-01",
    open: "101", high: "102", low: "99", close: "100.1", raw_volume: "5", volume: "0.05" };
  const review = await openReview(() => ({
    ...view(0), gaps: [], bars: [bar], engine: [{ ...bar, close: "100.2" }], original_engine: [{ ...bar, close: "100" }],
    engine_error: "Receipt mismatch",
  }));
  expect(await review.findByText(/Receipt mismatch/)).toBeVisible();
  const first = review.getByText(/First difference/);
  expect(first).toHaveTextContent("A-1 · 1970-01-01 00:01:00Z · close");
  expect(first).toHaveTextContent("Original input 100 · Vibe 100.1 · v2 100.2 · Vela —");
  expect(review.getByRole("cell", { name: "100.2" })).toBeVisible();
  expect(review.queryByRole("link", { name: /Draft research/ })).toBeNull();
});

it("drafts an ETH comparison with its original reference and selected cutoff, then returns to the review", async () => {
  const instrument = { ...choices[0].instrument, id: "ETH-USDT-SWAP.OKX", venue: "OKX", unit: "ETH",
    name: "Ethereum perpetual", symbol: "ETH-USDT-SWAP" };
  const snapshot_id = "ETH-1";
  const selected = { ...choices[0], snapshot_id, instrument, in_run: false };
  const review = await openReview(url => {
    if (url.pathname.endsWith("/experiments")) return {
      choices: [{ instrument: instrument.id, snapshot_id, ...range }], experiments: [],
    };
    return { ...view(0), choices: [choices[0], selected],
      ...(url.searchParams.get("snapshot_id") === snapshot_id ? selected : {}) };
  });
  expect(await review.findByRole("option", { name: /Ethereum perpetual.*ETH-USDT-SWAP/ })).toHaveValue(snapshot_id);
  expect(review.queryByRole("button", { name: "Draft offline experiment" })).toBeNull();
  fireEvent.change(review.getByLabelText("Instrument and snapshot"), { target: { value: snapshot_id } });
  fireEvent.click(await review.findByRole("button", { name: "Draft offline experiment" }));
  const draft = within(await screen.findByRole("dialog", { name: "Offline experiments" }));
  expect(await draft.findByLabelText(instrument.id)).toHaveValue(snapshot_id);
  expect(draft.getByText(/Original snapshot/)).toHaveTextContent(reference);
  expect(draft.getByText(/Original snapshot/)).toHaveTextContent("1970-01-01 00:03:00Z");
  fireEvent.click(draft.getByRole("button", { name: "Close" }));
  expect(review.getByLabelText("Instrument and snapshot")).toHaveValue("ETH-1");
});

it.each([
  ["filed reference", { filed_reference: "other" }],
  ["original snapshot", { origin: "B-1" }],
  ["missing choice", { choices: [choices[0]] }],
  ["instrument", { instrument: choices[0].instrument }],
  ["selected snapshot", { ...choices[2] }],
  ["start", { start: 0 }],
  ["end", { end: 240000 }],
  ["cutoff", { cutoff: 120000 }],
] as const)("rejects a different %s and recovers on a return to the original", async (_, mismatch) => {
  const review = await openReview(url => url.searchParams.get("snapshot_id") === "B-1"
    ? { ...view(1), ...mismatch } : view(0));
  fireEvent.change(await review.findByLabelText("Instrument and snapshot"), { target: { value: "B-1" } });
  expect(await review.findByRole("alert")).toHaveTextContent("The response does not match this selection.");
  expect(review.queryByText(/Headline/)).toBeNull();
  fireEvent.click(review.getByRole("button", { name: "Back to original review" }));
  expect(await review.findByText("Headline 0")).toBeVisible();
  expect(review.queryByRole("alert")).toBeNull();
});

it("keeps the filed note readable when evidence loading fails", async () => {
  const review = await openReview(() => { throw new Error("offline"); });
  expect(await review.findByRole("alert")).toHaveTextContent("Evidence unavailable");
  fireEvent.click(review.getByRole("button", { name: "Close" }));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.getByText("Original")).toBeVisible();
});

it("ignores a failed request after switching to another snapshot", async () => {
  const late = Promise.withResolvers<unknown>();
  const review = await openReview(url => {
    const id = url.searchParams.get("snapshot_id");
    return id === "B-1" ? late.promise : view(id === "C-1" ? 2 : 0);
  });
  const picker = await review.findByLabelText("Instrument and snapshot");
  fireEvent.change(picker, { target: { value: "B-1" } });
  expect(review.getByRole("progressbar")).toBeVisible();
  fireEvent.change(picker, { target: { value: "C-1" } });
  expect(await review.findByText("Headline 2")).toBeVisible();
  await act(async () => late.reject(new Error("offline")));
  expect(review.queryByRole("alert")).toBeNull();
  expect(review.getByText("Headline 2")).toBeVisible();
});

it("only reports an empty search for complete disclosures without limitations", async () => {
  const news = { ...view(0).events[0], coverage: "complete", records: [] };
  const review = await openReview(() => ({
    ...view(0), events: [news, { ...news, snapshot_id: "limited", limitation: "Restricted" },
      { ...news, snapshot_id: "partial", coverage: "partial" }],
  }));
  expect(await review.findByText("No matching disclosures")).toBeVisible();
  expect(review.getByText("Restricted")).toBeVisible();
  expect(review.getByText("Restricted")).toHaveClass("text-warning");
});

it("shows corrected financial data and the news summary without an empty search message", async () => {
  const news = view(0).events[0];
  const review = await openReview(() => ({
    ...view(0), events: [
      { ...news, coverage: "complete", records: [{ ...news.records[0], summary: "Corrected filing", url: "https://news.example/item" }] },
      { ...news, snapshot_id: "filing", kind: "fundamentals", coverage: "complete", records: [{
        id: "report-1", issuer: "Issuer", period: "Q2", metric: "Profit", value: "18", unit: "USD",
        url: "https://issuer.example/report", first_published_at: 0,
        published_at: 60000, available_at: 90000, collected_at: 120000,
      }] },
    ],
  }));
  expect(await review.findByText("Issuer Q2 Profit 18 USD")).toBeVisible();
  expect(review.queryByText("No matching disclosures")).toBeNull();
  expect(review.getByText("Corrected filing")).toBeVisible();
  expect(review.getByText("Corrected filing")).toHaveRole("paragraph");
  const times = review.getByText(/issuer.example/);
  expect(times).toHaveTextContent("First published 1970-01-01 00:00:00Z");
  expect(times).toHaveTextContent("Published 1970-01-01 00:01:00Z · Available 1970-01-01 00:01:30Z · Collected 1970-01-01 00:02:00Z");
});

it("shows frozen run inputs, observations and the referenced experiment revision", async () => {
  const review = await openReview(() => ({
    ...view(0), run: {
      series_id: "daily", study_date: "1970-01-01", revision: 2, run_id: "source-run", parameters: { count: 3 },
      inputs: [{ ...range, snapshot_id: "A-1", purpose: "trade", checksum: "frozen-input" }],
      fills: [], positions: [], observations: {
        book: [{ time: 0, available_at: 60000, bid: "99", ask: "101" }],
        funding: [{ time: 60000, available_at: 120000, rate: "0.005" }],
      },
    },
    references: [{ ...range, snapshot_id: "A-1", purpose: "trade", run_id: "run", experiment_id: "plan", revision: 3,
      path_id: "A", report_revision: "report-3", original_run_id: "first-run" }],
  }));
  fireEvent.click(await review.findByText(/Run and frozen inputs.*daily.*r2/));
  expect(review.queryByText("No linked run")).toBeNull();
  expect(review.getByText(/SHA-256 · frozen-input/)).toBeVisible();
  expect(review.getByText('{"count":3}')).toBeVisible();
  fireEvent.click(review.getByText("Best bid / ask · 1"));
  expect(review.getByText(/99 \/ 101 USD/)).toBeVisible();
  fireEvent.click(review.getByText("Funding rate · 1"));
  expect(review.getByText(/0.005 · Available/)).toHaveTextContent("1970-01-01 00:02:00Z");
  expect(review.getByText(/A · report-3 first-run/)).toHaveTextContent("Decision cutoff (UTC) 1970-01-01 00:03:00Z");
  expect(review.getByRole("button", { name: "Experiment report" })).toBeVisible();
});

it.each([
  [0, 180000, "1970-01-01T00:00", "1970-01-01T00:03"],
  [60000, 240000, "1970-01-01T00:01", "1970-01-01T00:04"],
] as const)("expands to [%i, %i) without moving the decision cutoff", async (start, end, from, to) => {
  const review = await openReview(url => ({
    ...view(0), start: Number(url.searchParams.get("start") ?? range.start),
    instrument: { ...choices[0].instrument, multiplier: "0.05" },
    end: Number(url.searchParams.get("end") ?? range.end), cutoff: Number(url.searchParams.get("cutoff") ?? range.cutoff),
    series: { ...series, start, end, factor: { version: "split-1", base_date: "1970-01-01", published_at: 0, effective_at: 60000 } },
  }));
  expect(await review.findByText(/Adjustment factor · split-1/)).toHaveTextContent("Effective 1970-01-01 00:01:00Z");
  expect(review.getByText(/Rules/)).toHaveTextContent("1 contract = 0.05 A");
  fireEvent.click(review.getByRole("button", { name: "Read snapshot range" }));
  expect(await review.findByText("Headline 0")).toBeVisible();
  expect(review.getByLabelText("Start (UTC)")).toHaveValue(from);
  expect(review.getByLabelText("End, exclusive (UTC)")).toHaveValue(to);
  expect(review.getByLabelText("Decision cutoff (UTC)")).toHaveValue("1970-01-01T00:03");
  expect(review.queryByText("Read snapshot range")).toBeNull();
});

it("withholds trade quantity conversions and comparisons for a mark price series", async () => {
  const selected = { ...choices[0], series: { ...series, price_type: "mark" },
    instrument: { ...choices[0].instrument, id: "BTC-USDT-SWAP.OKX", multiplier: "0.01", unit: "BTC" } };
  const review = await openReview(() => ({ ...view(0), ...selected, choices: [selected] }));
  expect(await review.findByText(/Rules/)).not.toHaveTextContent("1 contract =");
  expect(review.queryByRole("button", { name: "Draft offline experiment" })).toBeNull();
});

it("withholds a research draft for a fully closed interval even without gaps", async () => {
  const review = await openReview(() => ({
    ...view(0), gaps: [], coverage: { expected: 0, actual: 0, duplicates: 0, closures: [{ ...range, status: "closed" }] },
  }));
  expect(await review.findByText(/Market closed/)).toBeVisible();
  expect(review.queryByRole("link", { name: /Draft research/ })).toBeNull();
});
