import { StrictMode, Suspense, use, useState } from "react";
import { flushSync } from "react-dom";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { JournalAttribution } from "@/components/portfolio/JournalAttribution";
import { request, personalApi } from "@/lib/api";

vi.mock("@/lib/api", () => ({ request: vi.fn(), personalApi: { list: vi.fn() } }));

vi.mock("@/components/charts/MiniEquityChart", () => ({
  MiniEquityChart: ({ data }: { data: { time: string; equity: number }[] }) =>
    <div aria-label="Return chart">{data.map(point => `${point.time}: ${point.equity}`).join(", ")}</div>,
}));

function openJournal(version?: string) {
  render(<JournalAttribution version={version} />);
  expandJournal();
}

function expandJournal() {
  const panel = screen.getByText("Journal attribution").closest("details")!;
  panel.open = true;
  fireEvent(panel, new Event("toggle"));
}

it("keeps the selected period and clears differences on edit", async () => {
  const scope = { version: "version1", start: "2026-12-07", end: "2026-12-10" };
  const api = vi.mocked(request);
  api.mockResolvedValueOnce({ ...scope, currency: "USD", twr: null, positions: [], curve: [], closing: 1206 })
    .mockResolvedValueOnce({ matched: false, checked: 8, differences: [
      { field: "qty.AAPL.US", journal: "8", statement: "9", difference: "-1" },
    ] });
  openJournal(scope.version);
  const area = await screen.findByLabelText("Statement");
  expect((area as HTMLTextAreaElement).value).toContain("closing,\n");
  expect((area as HTMLTextAreaElement).value).not.toContain("1206");
  area.closest("details")!.open = true;
  fireEvent.change(area, { target: { value: "qty.AAPL.US,9" } });
  fireEvent.submit(area.closest("form")!);
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("qty.AAPL.US"));
  expect(JSON.parse(String(api.mock.calls[1][1]?.body))).toEqual({ ...scope, statement_csv: "qty.AAPL.US,9" });
  fireEvent.change(area, { target: { value: "qty.AAPL.US,8" } });
  expect(screen.queryByRole("status")).toBeNull();
});

it("marks the invalid FX row, submits the selected period and clears stale gains", async () => {
  const api = vi.mocked(request);
  api.mockReset();
  const scope = { version: "v2", start: "2026-12-08", end: "2026-12-09" };
  api.mockResolvedValueOnce({ ...scope, currency: "USD", converted_records: { HKD: 2, EUR: 3 }, opening_close: "2026-12-07", twr: null,
    positions: [], curve: [{ date: scope.start }, { date: scope.end }] })
    .mockRejectedValueOnce(new Error("journal_fx_invalid: expected 2026-12-08,positive_rate"))
    .mockResolvedValueOnce({ currency: "EUR", opening: 200, cash_flow: 0, asset_flow: 0, dividends: 0, fees: 0, price: 40.3,
      net: 50.7, closing: 250.7, fx_effect: 10.4, twr: 0.05, cash_fx: 3.25,
      positions: [{ symbol: "AAPL.US", price: 40.3, fees: 0, dividends: 0, fx_effect: 7.15, net: 47.45 }] });
  openJournal(scope.version);
  const area = await screen.findByLabelText(/Add the reporting currency code/) as HTMLTextAreaElement;
  expect(screen.getByText("HKD → USD · 2")).toBeVisible();
  expect(screen.getByText("EUR → USD · 3")).toBeVisible();
  const template = "USD,\n2026-12-07,\n2026-12-08,\n2026-12-09,";
  expect(area.value).toBe(template);
  expect(area).toHaveAttribute("spellcheck", "false");
  area.closest("details")!.open = true;
  fireEvent.submit(area.form!);
  expect(await screen.findByRole("alert")).toHaveTextContent(scope.start);
  expect(area.value.slice(area.selectionStart, area.selectionEnd)).toBe(scope.start + ",");
  const fx_csv = "USD,EUR\n2026-12-07,1.1\n2026-12-08,1.2\n2026-12-09,1.1";
  fireEvent.change(area, { target: { value: fx_csv } });
  fireEvent.submit(area.form!);
  const summary = await screen.findByRole("status");
  expect(summary).toHaveTextContent("50.70");
  expect(summary).toHaveTextContent("5%");
  expect(within(summary).getByText("Opening value").nextElementSibling).toHaveTextContent(/^200\.00$/);
  expect(within(summary).getByText("Fees").nextElementSibling).toHaveTextContent(/^0\.00$/);
  expect(within(summary).getByText("Closing value").parentElement).toHaveTextContent("250.70");
  expect(within(summary).getByText("FX effect").parentElement).toHaveTextContent("10.40");
  const translated = screen.getByRole("table", { name: /EUR/ });
  expect(translated).toHaveTextContent("AAPL.US");
  expect(translated).toHaveTextContent("7.15");
  expect(translated).toHaveTextContent("47.45");
  expect(translated).toHaveTextContent("Cash FX effect");
  expect(translated).toHaveTextContent("3.25");
  expect(api.mock.calls[2][0]).toBe("/api/portfolio/attribution/fx");
  expect(JSON.parse(String(api.mock.calls[2][1]?.body))).toEqual({ ...scope, fx_csv });
  fireEvent.change(area, { target: { value: template } });
  expect(screen.queryByRole("status")).toBeNull();
  expect(translated).not.toBeInTheDocument();
});

it("adds only session dates, preserves totals and shows the first daily discrepancy", async () => {
  const api = vi.mocked(request);
  api.mockReset();
  const scope = { version: "v3", start: "2026-12-07", end: "2026-12-08" };
  api.mockResolvedValueOnce({ ...scope, currency: "USD", positions: [], twr: null,
    curve: [{ date: scope.start, nav: 1019 }, { date: scope.end, nav: 1364 }] })
    .mockResolvedValueOnce({ matched: false, checked: 12,
      daily: { sessions: 2, mismatched_sessions: 1, first_difference: scope.end },
      differences: [{ field: "daily.2026-12-08.closing_cash", journal: "924", statement: "920", difference: "4" }] })
    .mockRejectedValueOnce(new Error("statement_session_mismatch: 2026-12-07"));
  openJournal(scope.version);
  const box = await screen.findByLabelText("Statement") as HTMLTextAreaElement;
  box.closest("details")!.open = true;
  const totals = box.value.replace("opening,", "opening,1000");
  fireEvent.change(box, { target: { value: totals } });
  const add = screen.getByRole("button", { name: /Add blank rows/ });
  fireEvent.click(add);
  expect(box.value).toBe(totals + "daily,2026-12-07,,\ndaily,2026-12-08,,\n");
  expect(add).toBeDisabled();
  expect(box.selectionStart).toBe(totals.length + "daily,2026-12-07,".length);
  fireEvent.change(box, { target: { value: box.value.replace("07,,", "07,1019,499").replace("08,,", "08,1364,920") } });
  fireEvent.submit(box.form!);
  expect(await screen.findByRole("status")).toHaveTextContent("First difference 2026-12-08");
  expect(screen.getByRole("status")).toHaveTextContent("2026-12-08 · Closing cash");
  fireEvent.change(box, { target: { value: totals + "daily,2026-12-08,1364,920" } });
  fireEvent.submit(box.form!);
  expect(await screen.findByRole("alert")).toHaveTextContent("2026-12-07");
  expect(screen.getByRole("alert").querySelector("bdi")).toHaveTextContent(/^2026-12-07$/);
  expect(screen.queryByRole("status")).toBeNull();
});

it("adds independent holdings rows without copying positions and labels each quantity difference", async () => {
  const api = vi.mocked(request);
  api.mockReset();
  const scope = { version: "v4", start: "2026-12-07", end: "2026-12-08" };
  api.mockResolvedValueOnce({ ...scope, currency: "USD", positions: [], twr: null,
    curve: [{ date: scope.start, nav: 1019 }, { date: scope.end, nav: 1364 }] })
    .mockResolvedValueOnce({ matched: false, checked: 12,
      daily: { fields: ["positions", "qty"], sessions: 2, mismatched_sessions: 1, first_difference: scope.start },
      differences: [{ field: "daily.2026-12-07.qty.AAPL.US", journal: "10", statement: "9", difference: "1" }] });
  openJournal(scope.version);
  const box = await screen.findByLabelText("Statement") as HTMLTextAreaElement;
  box.closest("details")!.open = true;
  const totals = box.value;
  const add = screen.getByRole("button", { name: /Add holdings rows/ });
  fireEvent.click(add);
  expect(box.value).toBe(totals + "holdings,2026-12-07,\nholdings,2026-12-08,\n");
  expect(add).toBeDisabled();
  expect(screen.getByRole("button", { name: /Add blank rows/ })).toBeEnabled();
  const statement_csv = totals + "holdings,2026-12-07,1,AAPL.US,9\nholdings,2026-12-08,1,AAPL.US,8\n";
  fireEvent.change(box, { target: { value: statement_csv } });
  fireEvent.submit(box.form!);
  expect(await screen.findByRole("status")).toHaveTextContent("2026-12-07 · AAPL.US · Quantity");
  expect(JSON.parse(String(api.mock.calls[1][1]?.body))).toEqual({ ...scope, statement_csv });
  fireEvent.change(box, { target: { value: totals } });
  expect(screen.queryByRole("status")).toBeNull();
  expect(add).toBeEnabled();
});

it("checks closing position values separately without pre-filling the journal", async () => {
  const api = vi.mocked(request);
  api.mockReset();
  const scope = { version: "v4", start: "2026-12-07", end: "2026-12-08" };
  api.mockResolvedValueOnce({ ...scope, currency: "USD", positions: [], twr: null,
    curve: [{ date: scope.start, nav: 1019 }, { date: scope.end, nav: 1364 }] })
    .mockResolvedValueOnce({ matched: false, checked: 12,
      daily: { fields: ["positions", "qty", "market_value"], sessions: 2, mismatched_sessions: 1, first_difference: scope.start },
      differences: [{ field: "daily.2026-12-07.market_value.AAPL.US", journal: "520.00", statement: "519.99", difference: "0.01" }] });
  openJournal(scope.version);
  const box = await screen.findByLabelText("Statement") as HTMLTextAreaElement;
  box.closest("details")!.open = true;
  const totals = box.value;
  const add = screen.getByRole("button", { name: /Add quantities and values/ });
  fireEvent.click(add);
  expect(box.value).toBe(totals + "valued,2026-12-07,\nvalued,2026-12-08,\n");
  expect(add).toBeDisabled();
  expect(screen.getByRole("button", { name: /Add holdings rows/ })).toBeDisabled();
  expect(screen.getByRole("button", { name: /Add blank rows/ })).toBeEnabled();
  const statement_csv = totals + "valued,2026-12-07,1,AAPL.US,10,519.99\nvalued,2026-12-08,1,AAPL.US,8,440\n";
  fireEvent.change(box, { target: { value: statement_csv } });
  fireEvent.submit(box.form!);
  expect(await screen.findByRole("status")).toHaveTextContent("2026-12-07 · AAPL.US · Closing market value");
  expect(JSON.parse(String(api.mock.calls[1][1]?.body))).toEqual({ ...scope, statement_csv });
  fireEvent.change(box, { target: { value: totals } });
  expect(screen.queryByRole("status")).toBeNull();
  expect(add).toBeEnabled();
});

it("previews a local file before submission and keeps manual input on invalid files", async () => {
  const api = vi.mocked(request);
  api.mockReset();
  const scope = { version: "v5", start: "2026-12-07", end: "2026-12-08" };
  api.mockResolvedValueOnce({ ...scope, currency: "USD", positions: [], twr: null, curve: [] })
    .mockResolvedValueOnce({ matched: true, checked: 12, differences: [] });
  openJournal(scope.version);
  const box = await screen.findByLabelText("Statement") as HTMLTextAreaElement;
  box.closest("details")!.open = true;
  fireEvent.change(box, { target: { value: "opening,1000" } });
  const select = (data: BlobPart) => fireEvent.change(screen.getByLabelText(/Preview a statement CSV/), {
    target: { files: [new File([data], "statement.csv")] },
  });
  select("\ufeffopening,900\r\nfees,1");
  const preview = await screen.findByDisplayValue("opening,900 fees,1") as HTMLTextAreaElement;
  expect(preview.readOnly).toBe(true);
  expect(box).toHaveAttribute("spellcheck", "false");
  expect(preview).toHaveAttribute("spellcheck", "false");
  expect(api).toHaveBeenCalledTimes(1);
  fireEvent.submit(preview.form!);
  expect(await screen.findByRole("status")).toHaveTextContent("All supplied values match · 12");
  expect(JSON.parse(String(api.mock.calls[1][1]?.body))).toEqual({ ...scope, statement_csv: "opening,900\nfees,1" });
  for (const bad of ["", "0".repeat(131073), "x".repeat(4 * 131072 + 4), "fees,1\0", new Uint8Array([255])]) {
    select(bad);
    await screen.findByRole("alert");
    expect(screen.queryByRole("status")).toBeNull();
    fireEvent.submit(box.form!);
    expect(api).toHaveBeenCalledTimes(2);
  }
  fireEvent.click(screen.getByText("Return to manual entry"));
  expect(box).toBeEnabled();
  expect(box.value).toBe("opening,1000");
});

it("separates transfers from investment results when navigating translated closes", async () => {
  const { SessionAttribution } = await import("@/components/portfolio/SessionAttribution");
  const curve = [
    { date: "2026-12-07", opening: 100, nav: 131, flow: 20, twr: 0.0917, cash_flow: 10, asset_flow: 10,
      fees: 1, price: 3, dividends: 2, net: 11, fx_effect: 7, opening_rate: "1.20", rate: "1.30" },
    { date: "2026-12-08", opening: 131, nav: 81, flow: -50, twr: 0.0917, cash_flow: -50, asset_flow: 0,
      fees: 0, price: 0, dividends: 0, net: 0, fx_effect: 0, opening_rate: "1.30", rate: "1.30" },
  ];
  const view = render(<SessionAttribution curve={curve} currency="USD" />);
  fireEvent.click(screen.getByText("Explain this day · USD"));
  expect(screen.getByText("Net investment P/L").parentElement).toHaveTextContent("0.00");
  expect(screen.getByText("Net cash flows").parentElement).toHaveTextContent("-50.00");
  fireEvent.change(screen.getByRole("slider"), { target: { value: "0" } });
  expect(screen.getByText("Net investment P/L").parentElement).toHaveTextContent("11.00");
  expect(screen.getByText("Fees").parentElement).toHaveTextContent("-1.00");
  expect(screen.getByText("1.20 → 1.30")).toBeVisible();
  expect(screen.getByText("Closing value").parentElement).toHaveTextContent("131.00");
  view.rerender(<SessionAttribution curve={curve.slice(1)} currency="USD" />);
  expect(screen.queryByRole("slider")).toBeNull();
  expect(screen.getByText("Closing value").parentElement).toHaveTextContent("81.00");
});

it("names the market and date of a missing close before displaying gains", async () => {
  vi.mocked(request).mockReset().mockRejectedValueOnce(new Error("journal_missing_close: hk 2025-07-04"));
  openJournal("missing");
  const error = await screen.findByRole("alert");
  expect(error).toHaveTextContent("Missing closing balance");
  expect(error).toHaveTextContent("HK · 2025-07-04");
  expect(screen.queryByLabelText("Statement")).toBeNull();
});

it("compares daily buy and sell totals without copying the journal", async () => {
  const api = vi.mocked(request);
  api.mockReset();
  const scope = { version: "v6", start: "2026-12-07", end: "2026-12-08" };
  api.mockResolvedValueOnce({ ...scope, currency: "USD", positions: [], twr: null,
    curve: [{ date: scope.start, nav: 1019 }, { date: scope.end, nav: 1364 }] })
    .mockResolvedValueOnce({ matched: false, checked: 13,
      daily: { fields: ["trade_groups"], sessions: 2, mismatched_sessions: 1, first_difference: scope.start },
      differences: [{ field: "daily.2026-12-07.sell.gross.AAPL.US", journal: "520.00", statement: "519.99", difference: "0.01" }] });
  openJournal(scope.version);
  const box = await screen.findByLabelText("Statement") as HTMLTextAreaElement;
  box.closest("details")!.open = true;
  const totals = box.value;
  const add = screen.getByRole("button", { name: /Add trade rows/ });
  fireEvent.click(add);
  expect(box.value).toBe(totals + "trades,2026-12-07,\ntrades,2026-12-08,\n");
  expect(add).toBeDisabled();
  expect(screen.getByRole("button", { name: /Add holdings rows/ })).toBeEnabled();
  const statement_csv = totals + "trades,2026-12-07,1,AAPL.US,sell,10,519.99,1\ntrades,2026-12-08,0\n";
  fireEvent.change(box, { target: { value: statement_csv } });
  fireEvent.submit(box.form!);
  expect(await screen.findByRole("status")).toHaveTextContent("2026-12-07 · AAPL.US · Sell · Gross amount");
  expect(JSON.parse(String(api.mock.calls[1][1]?.body))).toEqual({ ...scope, statement_csv });
});

it("checks repeated fills by exact price without filling in unknown days", async () => {
  const api = vi.mocked(request);
  api.mockReset();
  const scope = { version: "v7", start: "2026-12-07", end: "2026-12-08" };
  api.mockResolvedValueOnce({ ...scope, currency: "USD", positions: [], twr: null,
    curve: [{ date: scope.start, nav: 1019 }, { date: scope.end, nav: 1364 }] })
    .mockResolvedValueOnce({ matched: false, checked: 13,
      daily: { fields: ["fill_count"], sessions: 2, mismatched_sessions: 1, first_difference: scope.start },
      differences: [{ field: "daily.2026-12-07.fill|AAPL.US|buy|4|49.9999|0.2", journal: "2", statement: "1", difference: "1" }] });
  openJournal(scope.version);
  const box = await screen.findByLabelText("Statement") as HTMLTextAreaElement;
  box.closest("details")!.open = true;
  const totals = box.value;
  const add = screen.getByRole("button", { name: /Add fill rows/ });
  fireEvent.click(add);
  expect(box.value).toBe(totals + "fills,2026-12-07,\nfills,2026-12-08,\n");
  expect(add).toBeDisabled();
  expect(screen.getByRole("button", { name: /Add trade rows/ })).toBeEnabled();
  const statement_csv = totals + "fills,2026-12-07,1,AAPL.US,buy,4,49.9999,0.20\nfills,2026-12-08,0\n";
  fireEvent.change(box, { target: { value: statement_csv } });
  fireEvent.submit(box.form!);
  const result = await screen.findByRole("status");
  expect(result).toHaveTextContent("Fill count");
  expect(result).toHaveTextContent("AAPL.US · Buy");
  expect(result).toHaveTextContent("Price 49.9999 · Fee 0.2");
  expect(JSON.parse(String(api.mock.calls[1][1]?.body))).toEqual({ ...scope, statement_csv });
});

it("checks dividend credits independently of trades and daily totals", async () => {
  const api = vi.mocked(request);
  api.mockReset();
  const scope = { version: "v7", start: "2026-12-07", end: "2026-12-08" };
  api.mockResolvedValueOnce({ ...scope, currency: "USD", positions: [], twr: null,
    curve: [{ date: scope.start, nav: 1019 }, { date: scope.end, nav: 1364 }] })
    .mockResolvedValueOnce({ matched: false, checked: 13,
      daily: { fields: ["credit_count"], sessions: 2, mismatched_sessions: 1, first_difference: scope.start },
      differences: [{ field: "daily.2026-12-07.credit|AAPL.US|12|0.2", journal: "2", statement: "1", difference: "1" }] });
  openJournal(scope.version);
  const box = await screen.findByLabelText("Statement") as HTMLTextAreaElement;
  box.closest("details")!.open = true;
  const totals = box.value;
  const add = screen.getByRole("button", { name: /Add dividend rows/ });
  fireEvent.click(add);
  expect(box.value).toBe(totals + "credits,2026-12-07,\ncredits,2026-12-08,\n");
  expect(box.selectionStart).toBe(totals.length + "credits,2026-12-07,".length);
  expect(add).toBeDisabled();
  expect(screen.getByRole("button", { name: /Add trade rows/ })).toBeEnabled();
  const statement_csv = totals + "credits,2026-12-07,1,AAPL.US,12,0.20\ncredits,2026-12-08,0\n";
  fireEvent.change(box, { target: { value: statement_csv } });
  fireEvent.submit(box.form!);
  const result = await screen.findByRole("status");
  expect(result).toHaveTextContent("Dividend count");
  expect(result).toHaveTextContent("2026-12-07 · AAPL.US");
  expect(result).toHaveTextContent("Dividends 12 · Fee 0.2");
  expect(JSON.parse(String(api.mock.calls[1][1]?.body))).toEqual({ ...scope, statement_csv });
});

it("identifies the conflicting valuation without exposing account identifiers", async () => {
  const { AttributionError } = await import("@/components/portfolio/SessionAttribution");
  const view = render(<AttributionError message="journal_conflicting_mark: us AAPL.US 2025-07-03" />);
  expect(view.container).toHaveTextContent("Closing prices differ across accounts");
  view.rerender(<AttributionError message="journal_conflicting_split: us AAPL.US 2025-07-03" />);
  expect(view.container).toHaveTextContent("Stock split ratios differ across accounts");
  expect(view.container.querySelector("bdi")).toHaveTextContent("US · AAPL.US · 2025-07-03");
});

const sample = { version: "day/1", start: "2026-12-07", end: "2026-12-10", currency: "USD",
  fees: 12, net: 1234, twr: null, max_drawdown: -0.05, positions: [], curve: [] };
const journal = { version: sample.version, source_id: "local", through: sample.end, market: "us",
  run_id: null, quarters: [], model: null };

it("excludes unverified versions and loads the first usable journal before switching", async () => {
  vi.mocked(personalApi.list).mockResolvedValueOnce([
    { ...journal, version: "broken", error: "journal_evidence_unavailable" },
    journal, { ...journal, version: "another", market: "hk" },
  ]);
  const api = vi.mocked(request).mockReset().mockResolvedValueOnce(sample)
    .mockResolvedValueOnce({ ...sample, version: "another", currency: "HKD" });
  openJournal();
  expect(await screen.findByText("1,234.00")).toBeVisible();
  expect(screen.getByRole("alert")).toHaveTextContent("failed verification");
  const choice = screen.getByLabelText("Journal file");
  expect(choice).toHaveValue(sample.version);
  expect(screen.getByText("Combine journals", { selector: "summary" })).toBeVisible();
  expect(choice.querySelectorAll("option")).toHaveLength(2);
  expect(api.mock.calls[0][0]).toBe("/api/portfolio/attribution?version=day%2F1");
  fireEvent.change(choice, { target: { value: "another" } });
  expect(await screen.findByText(/HKD · 2026-12-07/)).toBeVisible();
  expect(api.mock.calls[1][0]).toBe("/api/portfolio/attribution?version=another");
});

it("links to import when only excluded journals exist and never requests their balances", async () => {
  vi.mocked(personalApi.list).mockResolvedValueOnce([{ ...journal, error: "journal_evidence_unavailable" }]);
  vi.mocked(request).mockReset();
  openJournal();
  expect(await screen.findByRole("link")).toHaveAttribute("href", "/paper-trading?personal");
  expect(screen.queryByLabelText("Journal file")).toBeNull();
  expect(request).not.toHaveBeenCalled();
});

it("reports a failed journal list instead of offering an empty list", async () => {
  vi.mocked(personalApi.list).mockRejectedValueOnce(new Error("offline"));
  openJournal();
  expect(await screen.findByRole("alert")).toHaveTextContent("Check journal balances");
  expect(screen.queryByRole("link")).toBeNull();
});

it("keeps original date bounds, clears edited rows on refresh and rejects a different version", async () => {
  const api = vi.mocked(request).mockReset().mockResolvedValueOnce(sample)
    .mockResolvedValueOnce({ ...sample, start: "2026-12-08", net: 123 })
    .mockResolvedValueOnce({ ...sample, version: "wrong" });
  openJournal(sample.version);
  const start = await screen.findByLabelText("Start date") as HTMLInputElement;
  expect(screen.getByText("-12.00")).toBeVisible();
  expect(screen.getByText(/-5%/)).toBeVisible();
  fireEvent.change(screen.getByLabelText("Statement"), { target: { value: "fees,10" } });
  fireEvent.change(start, { target: { value: "2026-12-08" } });
  fireEvent.submit(start.form!);
  expect(await screen.findByText("123.00")).toBeVisible();
  expect(start.min).toBe(sample.start);
  expect(start.max).toBe(sample.end);
  expect(api.mock.calls[1][0]).toBe("/api/portfolio/attribution?version=day%2F1&start=2026-12-08&end=2026-12-10");
  expect((screen.getByLabelText("Statement") as HTMLTextAreaElement).value).toContain("start,2026-12-08");
  fireEvent.change(start, { target: { value: sample.start } });
  fireEvent.submit(start.form!);
  expect(await screen.findByRole("alert")).toBeVisible();
  expect(screen.queryByLabelText("Statement")).toBeNull();
});

it("highlights the opening rate and clears the annotation on manual edits", async () => {
  vi.mocked(request).mockReset().mockResolvedValueOnce(sample)
    .mockRejectedValueOnce(new Error("journal_fx_invalid: expected opening,positive_rate"))
    .mockRejectedValueOnce(new Error("unknown"));
  openJournal(sample.version);
  const rates = await screen.findByLabelText(/Add the reporting currency code/) as HTMLTextAreaElement;
  rates.closest("details")!.open = true;
  fireEvent.submit(rates.form!);
  expect(await screen.findByRole("alert")).toHaveTextContent("opening");
  expect(rates.value.slice(rates.selectionStart, rates.selectionEnd)).toBe("opening,");
  fireEvent.change(rates, { target: { value: "USD,EUR\nopening,1" } });
  expect(screen.queryByRole("alert")).toBeNull();
  fireEvent.submit(rates.form!);
  expect(await screen.findByRole("alert")).not.toHaveTextContent(/opening|unknown/);
  expect(screen.getByRole("alert").querySelector("bdi")).toBeNull();
});

it("plots time-weighted returns from the opening close and ignores obsolete periods", async () => {
  const prior = Promise.withResolvers<typeof sample>();
  const api = vi.mocked(request).mockReset().mockResolvedValueOnce({
    ...sample, twr: 0.04, opening_close: "2026-12-04",
    curve: [{ date: sample.end, nav: 104, twr: 0.04 }],
  }).mockReturnValueOnce(prior.promise).mockResolvedValueOnce({
    ...sample, start: "2026-12-09", twr: 0.03,
    curve: [{ date: sample.end, nav: 103, twr: 0.03 }],
  });
  openJournal(sample.version);
  expect(await screen.findByLabelText("Return chart")).toHaveTextContent("2026-12-04: 0, 2026-12-10: 0.04");
  expect(screen.getByText("Opening value · 2026-12-04")).toBeVisible();
  expect(screen.queryByText("Closing value · 2026-12-04")).toBeNull();
  const start = screen.getByLabelText("Start date") as HTMLInputElement;
  for (const value of ["2026-12-08", "2026-12-09"]) {
    fireEvent.change(start, { target: { value } });
    fireEvent.submit(start.form!);
  }
  expect(api.mock.calls[1][1]?.signal?.aborted).toBe(true);
  expect(await screen.findByLabelText("Return chart")).toHaveTextContent("2026-12-09: 0, 2026-12-10: 0.03");
  await act(async () => prior.resolve(sample));
  expect(screen.getByLabelText("Return chart")).toHaveTextContent("2026-12-09: 0, 2026-12-10: 0.03");
});

it("preserves the manual draft at the length limit and does not send an oversized template", async () => {
  const api = vi.mocked(request).mockReset().mockResolvedValueOnce({ ...sample, curve: [{ date: sample.end }] });
  openJournal(sample.version);
  const box = await screen.findByLabelText("Statement") as HTMLTextAreaElement;
  box.closest("details")!.open = true;
  const add = screen.getByRole("button", { name: /Add blank rows/ });
  const row = "\ndaily,2026-12-10,,\n";
  const full = "1".repeat(box.maxLength);
  fireEvent.change(box, { target: { value: full } });
  fireEvent.click(add);
  expect(screen.getByRole("alert")).toHaveTextContent("input length");
  expect(box.value).toBe(full);
  const exact = full.slice(row.length);
  fireEvent.change(box, { target: { value: exact } });
  fireEvent.click(add);
  expect(box.value).toBe(exact + row);
  expect(box.selectionStart).toBe(exact.length + "\ndaily,2026-12-10,".length);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(api).toHaveBeenCalledOnce();
});

it("distinguishes buy fees and quantities from individual sell fills", async () => {
  vi.mocked(request).mockReset().mockResolvedValueOnce(sample)
    .mockResolvedValueOnce({ matched: false, checked: 10,
      differences: ["buy.qty.AAPL.US", "buy.fees.MSFT.US", "fill|AAPL.US|sell|1|35|0.1"].map(field => ({
        field: "daily.2026-12-10." + field, journal: "2", statement: "1", difference: "1",
      })),
    }).mockRejectedValueOnce("offline");
  openJournal(sample.version);
  const box = await screen.findByLabelText("Statement") as HTMLTextAreaElement;
  box.closest("details")!.open = true;
  fireEvent.submit(box.form!);
  const status = await screen.findByRole("status");
  expect(status).toHaveTextContent("3 / 10");
  expect(status).toHaveTextContent("AAPL.US · Buy · Quantity");
  expect(status).toHaveTextContent("MSFT.US · Buy · Fees");
  expect(status).toHaveTextContent("2026-12-10 · AAPL.US · Sell");
  fireEvent.submit(box.form!);
  expect(await screen.findByRole("alert")).toHaveTextContent("Check missing or extra dates");
  expect(screen.getByRole("alert").querySelector("bdi")).toBeNull();
  expect(screen.queryByRole("status")).toBeNull();
});

it("accepts a full-length CSV and blocks submission while reading", async () => {
  const api = vi.mocked(request).mockReset().mockResolvedValueOnce(sample);
  openJournal(sample.version);
  const box = await screen.findByLabelText("Statement") as HTMLTextAreaElement;
  box.closest("details")!.open = true;
  const picker = screen.getByLabelText(/Preview a statement CSV/);
  const content = "x".repeat(box.maxLength);
  const reading = Promise.withResolvers<ArrayBuffer>();
  const file = new File([content], "statement.csv");
  vi.spyOn(file, "arrayBuffer").mockReturnValue(reading.promise);
  fireEvent.change(picker, { target: { files: [file] } });
  expect(picker).toBeDisabled();
  expect(box.form!.querySelector("button:not([type])")).toBeDisabled();
  fireEvent.submit(box.form!);
  expect(api).toHaveBeenCalledOnce();
  await act(async () => reading.resolve(new TextEncoder().encode(content).buffer));
  expect(screen.getByLabelText("Statement")).toHaveValue(content);
  expect(picker).toBeEnabled();
  expect(screen.queryByRole("alert")).toBeNull();
});

it("does not select the opening rate for an unknown date and omits missing FX allocations", async () => {
  vi.mocked(request).mockReset().mockResolvedValueOnce(sample)
    .mockRejectedValueOnce(new Error("journal_fx_invalid: expected 2027-01-01,positive_rate"))
    .mockRejectedValueOnce(new Error("journal_fx_invalid: expected opening,positive_rate"))
    .mockResolvedValueOnce({ ...sample, currency: "EUR", fx_effect: 0 });
  openJournal(sample.version);
  const rates = await screen.findByLabelText(/Add the reporting currency code/) as HTMLTextAreaElement;
  rates.closest("details")!.open = true;
  fireEvent.change(rates, { target: { value: "USD,EUR\nopening,1" } });
  fireEvent.submit(rates.form!);
  expect(await screen.findByRole("alert")).toHaveTextContent("2027-01-01");
  expect(rates.selectionStart).toBe(rates.selectionEnd);
  fireEvent.change(rates, { target: { value: "USD,EUR" } });
  fireEvent.submit(rates.form!);
  expect(await screen.findByRole("alert")).toHaveTextContent("opening");
  expect(rates.selectionStart).toBe(rates.value.length);
  fireEvent.submit(rates.form!);
  expect(await screen.findByRole("status")).toHaveTextContent("USD → EUR");
  expect(screen.queryByText(/FX is split by closing value/)).toBeNull();
});

it("only loads a journal on expansion and hides period controls until a single journal is ready", async () => {
  const report = Promise.withResolvers<typeof sample>();
  const list = vi.mocked(personalApi.list).mockReset().mockResolvedValueOnce([journal]);
  vi.mocked(request).mockReset().mockReturnValueOnce(report.promise);
  render(<JournalAttribution />);
  expect(list).not.toHaveBeenCalled();
  expandJournal();
  expect(await screen.findByLabelText("Journal file")).toHaveValue(sample.version);
  expect(screen.queryByText("Combine journals", { selector: "summary" })).toBeNull();
  expect(screen.queryByLabelText("Start date")).toBeNull();
  expect(screen.queryByRole("alert")).toBeNull();
  await act(async () => report.resolve(sample));
  expect(screen.getByLabelText("Start date")).toHaveValue(sample.start);
});

it("locks statement submission until its own comparison finishes", async () => {
  const pending = Promise.withResolvers<unknown>();
  const api = vi.mocked(request).mockReset().mockResolvedValueOnce({ ...sample, curve: [{ date: sample.end }] }).mockReturnValueOnce(pending.promise);
  openJournal(sample.version);
  const box = await screen.findByLabelText("Statement") as HTMLTextAreaElement;
  box.closest("details")!.open = true;
  fireEvent.submit(box.form!);
  expect(box.readOnly).toBe(true);
  expect(screen.getByRole("button", { name: /Add blank rows/ })).toBeDisabled();
  expect(screen.getByLabelText(/Preview a statement CSV/)).toBeDisabled();
  fireEvent.submit(box.form!);
  expect(api).toHaveBeenCalledTimes(2);
  await act(async () => pending.resolve({ matched: true, checked: 3, differences: [] }));
  expect(box.readOnly).toBe(false);
  expect(screen.getByRole("status")).toHaveTextContent("All supplied values match · 3");
});

it("rejects oversized statement files before allocating a buffer", async () => {
  vi.mocked(request).mockReset().mockResolvedValueOnce(sample);
  openJournal(sample.version);
  const picker = await screen.findByLabelText(/Preview a statement CSV/);
  picker.closest("details")!.open = true;
  const limit = 4 * 131072 + 3;
  for (const size of [limit, limit + 1]) {
    const file = new File(["x".repeat(size)], "statement.csv");
    const read = vi.spyOn(file, "arrayBuffer");
    fireEvent.change(picker, { target: { files: [file] } });
    await screen.findByRole("alert");
    expect(read).toHaveBeenCalledTimes(size === limit ? 1 : 0);
  }
});

it("shows a generic balance error for an unrecognised period failure", async () => {
  vi.mocked(request).mockReset().mockRejectedValueOnce(null);
  openJournal(sample.version);
  expect(await screen.findByRole("alert")).toHaveTextContent("Check journal balances");
  expect(screen.queryByLabelText("Statement")).toBeNull();
});

it.each(["failure", "empty result"])("ignores a late journal list %s after StrictMode restarts the request", async outcome => {
  const previous = Promise.withResolvers<typeof journal[]>();
  const oldPeriod = Promise.withResolvers<typeof sample>();
  const list = vi.mocked(personalApi.list).mockReset().mockReturnValueOnce(previous.promise).mockResolvedValueOnce([journal]);
  vi.mocked(request).mockReset().mockReturnValueOnce(oldPeriod.promise).mockResolvedValueOnce(sample);
  render(<StrictMode><JournalAttribution /></StrictMode>);
  expandJournal();
  expect(await screen.findByLabelText("Start date")).toHaveValue(sample.start);
  expect(list).toHaveBeenCalledTimes(2);
  await act(async () => {
    if (outcome === "failure") previous.reject(new Error("stale list"));
    else previous.resolve([]);
    oldPeriod.reject(new Error("stale period"));
  });
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByLabelText("Journal file")).toHaveValue(sample.version);
  expect(screen.getByLabelText("Start date")).toHaveValue(sample.start);
});

// A synchronous page transition can suspend the form between click capture and the button handler.
async function openInterruptibleStatement() {
  const resume = Promise.withResolvers<void>();
  vi.mocked(request).mockReset().mockResolvedValueOnce({ ...sample, curve: [{ date: sample.end }] });

  function Page() {
    const [loading, setLoading] = useState(false);
    if (loading) use(resume.promise);
    return <div onClickCapture={event => {
      if (event.target instanceof HTMLButtonElement) flushSync(() => setLoading(true));
    }}>
      <JournalAttribution version={sample.version} />
    </div>;
  }

  render(<Suspense fallback={<p>Loading page</p>}><Page /></Suspense>);
  expandJournal();
  const draft = await screen.findByLabelText("Statement");
  draft.closest("details")!.open = true;
  fireEvent.change(draft, { target: { value: "fees,7" } });

  return async (name: RegExp) => {
    const button = screen.getByRole("button", { name });
    await act(async () => { fireEvent.click(button); });
    expect(screen.getByText("Loading page")).toBeVisible();
    await act(async () => resume.resolve());
    expect(screen.getByLabelText("Statement")).toHaveValue("fees,7");
    expect(request).toHaveBeenCalledTimes(1);
  };
}

it("clears a suspended file picker on return to manual entry and allows the same CSV again", async () => {
  const user = userEvent.setup();
  const interrupt = await openInterruptibleStatement();
  const picker = screen.getByLabelText(/Preview a statement CSV/);
  const csv = new File(["fees,0"], "statement.csv");
  await user.upload(picker, csv);
  expect(await screen.findByDisplayValue("fees,0")).toBeVisible();
  expect(picker).not.toHaveValue("");
  await interrupt(/Return to manual entry/);
  expect(picker).toHaveValue("");
  await user.upload(picker, csv);
  expect(await screen.findByDisplayValue("fees,0")).toBeVisible();
});

it("ignores a row insertion while the form is suspended and allows a retry", async () => {
  const interrupt = await openInterruptibleStatement();
  await interrupt(/Add blank rows/);
  fireEvent.click(screen.getByRole("button", { name: /Add blank rows/ }));
  expect(screen.getByLabelText("Statement")).toHaveValue("fees,7\ndaily,2026-12-10,,\n");
});
