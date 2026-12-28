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
  fireEvent.click(await screen.findByRole("button", { name: "View data evidence" }));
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
  fireEvent.keyDown(document, { key: "Escape" });
  expect(screen.getByText("Original")).toBeVisible();
  expect(screen.queryByRole("dialog")).toBeNull();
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
});

it("drafts an ETH comparison with its original reference and selected cutoff, then returns to the review", async () => {
  const instrument = { ...choices[0].instrument, id: "ETH-USDT-SWAP.OKX", venue: "OKX", unit: "ETH" };
  const snapshot_id = "ETH-1";
  const selected = { ...choices[0], snapshot_id, instrument, in_run: false };
  const review = await openReview(url => {
    if (url.pathname.endsWith("/experiments")) return {
      choices: [{ instrument: instrument.id, snapshot_id, ...range }], experiments: [],
    };
    return { ...view(0), choices: [choices[0], selected],
      ...(url.searchParams.get("snapshot_id") === snapshot_id ? selected : {}) };
  });
  fireEvent.change(await review.findByLabelText("Instrument and snapshot"), { target: { value: snapshot_id } });
  fireEvent.click(await review.findByRole("button", { name: "Draft offline experiment" }));
  const draft = within(await screen.findByRole("dialog", { name: "Offline experiments" }));
  expect(await draft.findByLabelText(instrument.id)).toHaveValue(snapshot_id);
  expect(draft.getByText(/Original snapshot/)).toHaveTextContent(reference);
  expect(draft.getByText(/Original snapshot/)).toHaveTextContent("1970-01-01 00:03:00Z");
  fireEvent.click(draft.getByRole("button", { name: "Close" }));
  expect(review.getByLabelText("Instrument and snapshot")).toHaveValue("ETH-1");
});
