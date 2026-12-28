import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { vi, expect, it } from "vitest";
import { AutomationPanel, ResearchControls } from "../AutomationPanel";
import { request } from "@/lib/api";

vi.mock("@/lib/api", () => ({ request: vi.fn() }));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

const task = {
  id: "paper:one",
  revision: "reviewed",
  kind: "paper",
  label: "First account",
  enabled: 1,
  ai: 0,
  due: 2_000_000_000,
  queued: 0,
  running: false,
  host: "api",
  details: { last_success: "2026-12-11" },
  history: [],
};

function respond(changes = {}) {
  vi.mocked(request).mockResolvedValueOnce({
    tasks: [{ ...task, ...changes }],
    total: 1,
    allowed: true,
    paper_allowed: true,
    research: { executable: true },
  });
}

it("shows first-run status, then pauses without promising another date", async () => {
  respond({ details: {} });
  render(<AutomationPanel account="one" />);
  expect(await screen.findByText("automation.never")).toBeVisible();
  expect(screen.getByText("automation.on · automation.api")).toBeVisible();
  const next = new Date(task.due * 1000).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
  expect(screen.getByText(next)).toBeVisible();
  expect(request).toHaveBeenLastCalledWith("/api/automations?key=paper%3Aone");
  vi.mocked(request).mockResolvedValueOnce({ accepted: true });
  respond({ enabled: 0 });
  fireEvent.click(screen.getByText("automation.pause"));
  expect(screen.getByText("automation.check")).toBeDisabled();
  expect(await screen.findByText("automation.resume")).toBeVisible();
  expect(screen.getByText("—")).toBeVisible();
  expect(request).toHaveBeenCalledWith(
    "/api/automations?key=paper%3Aone&action=pause&revision=reviewed",
    { method: "POST" },
  );
});

it("keeps historical progress separate from offline execution", async () => {
  respond({
    host: null,
    history: [{ seq: 1, ended: 1_790_000_000, outcome: "settled", calls: 0 }],
  });
  render(<AutomationPanel account="one" />);
  expect(await screen.findByText("automation.offline")).toBeVisible();
  expect(screen.getByText("paper.settledThrough 2026-12-11")).toBeVisible();
  expect(screen.getByText("—")).toBeVisible();
  expect(screen.getByText(/· paper.daily_settled/)).toBeVisible();
  expect(screen.getByText("paper.advance")).toBeEnabled();
  expect(screen.getByText("automation.unknown")).toBeVisible();
});

it("keeps thesis review dates visible and excludes AI diagnosis", async () => {
  respond({
    id: "thesis:AAPL",
    kind: "thesis",
    label: "AAPL",
    details: {
      horizons: { "1M": "2026-07-01", "3M": "2026-09-01" },
      reviews: ["| 1M | 2026-07-01 | +1% |"],
    },
  });
  render(
    <MemoryRouter>
      <AutomationPanel />
    </MemoryRouter>,
  );
  await waitFor(() => expect(screen.getByText(/✓ 1M/)).toBeVisible());
  expect(screen.getByRole("cell", { name: "+1%" })).toBeVisible();
  expect(screen.getAllByRole("cell").map(cell => cell.textContent)).toEqual(["1M", "2026-07-01", "+1%", "—", "—"]);
  expect(screen.getByText(/3M/)).toBeVisible();
  expect(screen.getByText("automation.check")).toBeEnabled();
  expect(screen.queryByRole("checkbox")).toBeNull();
});

it.each([undefined, ["incomplete"]])("keeps unreviewed horizons visible for missing or malformed rows (%s)", async reviews => {
  respond({ kind: "thesis", details: { horizons: { "1M": "2026-07-01" }, reviews } });
  render(<AutomationPanel />);
  expect(await screen.findByText("1M · 2026-07-01")).toBeVisible();
  expect(screen.queryByText(/✓/)).toBeNull();
});

it("sends the reviewed revision when controlling research", async () => {
  const refresh = vi.fn().mockResolvedValue(undefined);
  vi.mocked(request).mockResolvedValueOnce({});
  render(<ResearchControls id="daily" revision="reviewed" failed={false} refresh={refresh} />);
  expect(screen.queryByRole("alert")).toBeNull();
  fireEvent.click(screen.getByText("automation.pause"));
  expect(screen.getByText("automation.pause")).toBeDisabled();
  await waitFor(() => expect(refresh).toHaveBeenCalled());
  expect(screen.getByText("automation.pause")).toBeEnabled();
  expect(request).toHaveBeenCalledWith(
    "/scheduled-runs/daily/automation?action=pause&revision=reviewed",
    { method: "POST" },
  );
});

it("retries an unavailable snapshot without claiming an empty list or exposing diagnostics", async () => {
  vi.mocked(request).mockRejectedValueOnce(new Error("/private/path"))
    .mockResolvedValueOnce({ total: 0, tasks: [], research: { enabled: false, running: false } });
  render(<AutomationPanel />);
  expect(await screen.findByText("connection.requestFailed")).toBeVisible();
  expect(screen.queryByText(/private|automation.empty/)).toBeNull();
  fireEvent.click(screen.getByText("scheduled.retry"));
  expect(await screen.findByText("automation.empty")).toBeVisible();
  expect(screen.getByText("scheduled.schedulerOff")).toBeVisible();
  expect(screen.queryByText("scheduled.pauseResearch")).toBeNull();
});

it.each([
  [{ enabled: true, running: false }, "schedulerStopped"],
  [{ enabled: true, running: true, executable: true }, "schedulerRunning"],
  [{ enabled: true }, "schedulerUnknown"],
  [undefined, "schedulerUnknown"],
  [null, "schedulerUnknown"],
])("keeps scheduler status separate from tracking jobs (%s)", async (research, key) => {
  vi.mocked(request).mockResolvedValueOnce({ total: 0, tasks: [], research });
  render(<AutomationPanel />);
  expect(await screen.findByText("scheduled." + key)).toBeVisible();
});

it("returns to the last available page when the final task disappears", async () => {
  vi.mocked(request).mockClear()
    .mockResolvedValueOnce({ tasks: [task], total: 26 })
    .mockResolvedValueOnce({ tasks: [], total: 25 });
  vi.mocked(request).mockResolvedValueOnce({ tasks: [{ ...task, label: "Remaining task" }], total: 25 });
  render(<MemoryRouter><AutomationPanel /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "reports.next" }));
  expect(await screen.findByText("Remaining task")).toBeVisible();
  expect(screen.queryByRole("button", { name: "reports.next" })).toBeNull();
  expect(vi.mocked(request).mock.calls.map(([url]) => url)).toEqual([
    "/api/automations?offset=0", "/api/automations?offset=25", "/api/automations?offset=0",
  ]);
});

it("recomputes the last nonempty offset when the third page disappears", async () => {
  const first = { tasks: [task], total: 51 };
  vi.mocked(request).mockResolvedValueOnce(first)
    .mockResolvedValueOnce({ ...first, tasks: [{ ...task, label: "Second page" }] })
    .mockResolvedValueOnce({ tasks: [], total: 49 })
    .mockResolvedValueOnce({ tasks: [{ ...task, label: "Remaining" }], total: 49 });
  render(<MemoryRouter><AutomationPanel /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "reports.next" }));
  expect(await screen.findByText("Second page")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "reports.next" }));
  expect(await screen.findByText("Remaining")).toBeVisible();
  expect(request).toHaveBeenLastCalledWith("/api/automations?offset=25");
});

it("clears a failed task action on successful retry or a change of account", async () => {
  respond();
  const { rerender } = render(<AutomationPanel account="one" />);
  vi.mocked(request).mockRejectedValueOnce(new Error("Denied"));
  fireEvent.click(await screen.findByText("automation.pause"));
  expect(await screen.findByRole("alert")).toBeVisible();
  vi.mocked(request).mockResolvedValueOnce({ accepted: true });
  respond({ enabled: 0 });
  fireEvent.click(screen.getByText("automation.pause"));
  expect(await screen.findByText("automation.resume")).toBeVisible();
  expect(screen.queryByRole("alert")).toBeNull();

  vi.mocked(request).mockRejectedValueOnce(new Error("Denied"));
  fireEvent.click(screen.getByText("automation.resume"));
  expect(await screen.findByRole("alert")).toBeVisible();
  respond({ id: "paper:two" });
  rerender(<AutomationPanel account="two" />);
  expect(await screen.findByText("automation.pause")).toBeVisible();
  expect(screen.queryByRole("alert")).toBeNull();
});

it("does not report an earlier page's failed action on the next page", async () => {
  const action = Promise.withResolvers<unknown>();
  vi.mocked(request).mockResolvedValueOnce({ total: 26, tasks: [task] })
    .mockReturnValueOnce(action.promise)
    .mockResolvedValueOnce({ total: 26, tasks: [{ ...task, id: "paper:two", label: "Other" }] });
  render(<MemoryRouter><AutomationPanel /></MemoryRouter>);
  fireEvent.click(await screen.findByText("automation.pause"));
  fireEvent.click(screen.getByRole("button", { name: "reports.next" }));
  expect(await screen.findByText("Other")).toBeVisible();
  await act(async () => action.reject(new Error("Denied")));
  expect(screen.queryByRole("alert")).toBeNull();
});

it("resumes a paused research job before retrying a failure, and reports denied requests", async () => {
  const refresh = vi.fn().mockResolvedValue(undefined);
  vi.mocked(request).mockRejectedValueOnce(new Error("Denied")).mockResolvedValueOnce({});
  const controls = <ResearchControls id="a/b" revision="one two" failed paused refresh={refresh} />;
  const { rerender } = render(controls);
  fireEvent.click(screen.getByText("automation.resume"));
  expect(await screen.findByRole("alert")).toHaveTextContent("scheduled.statusFailed");
  expect(request).toHaveBeenLastCalledWith(
    "/scheduled-runs/a%2Fb/automation?action=resume&revision=one+two", { method: "POST" },
  );
  expect(refresh).not.toHaveBeenCalled();
  rerender(<ResearchControls id="a/b" revision="new" failed refresh={refresh} />);
  fireEvent.click(screen.getByText("scheduled.retry"));
  await waitFor(() => expect(refresh).toHaveBeenCalledOnce());
  expect(screen.queryByRole("alert")).toBeNull();
  expect(request).toHaveBeenLastCalledWith(
    "/scheduled-runs/a%2Fb/automation?action=retry&revision=new", { method: "POST" },
  );
});

it("settles an offline account directly and reports a non-settled reply", async () => {
  const updated = vi.fn();
  respond({ host: null, enabled: 0, details: { checked: "2026-12-10", status: "waiting" } });
  render(<AutomationPanel account="one" updated={updated} />);
  const advance = await screen.findByText("paper.advance");
  expect(screen.getByText(/automation.paused.*automation.offline/)).toBeVisible();
  expect(screen.getByText(new Date("2026-12-10").toLocaleString() + " · paper.daily_waiting")).toBeVisible();
  vi.mocked(request).mockResolvedValueOnce({ status: "incident" });
  fireEvent.click(advance);
  expect(await screen.findByRole("alert")).toBeVisible();
  expect(request).toHaveBeenLastCalledWith("/api/paper-accounts", {
    method: "POST", body: JSON.stringify({ action: "settle", account_id: "one" }),
  }, 35000);
  expect(updated).toHaveBeenCalledOnce();

  vi.mocked(request).mockResolvedValueOnce({ status: "settled" });
  respond({ details: { checked: "2026-12-11", status: "settled" } });
  fireEvent.click(advance);
  expect(await screen.findByText(/paper.daily_settled/)).toBeVisible();
  expect(updated).toHaveBeenCalledTimes(2);
  expect(screen.queryByRole("alert")).toBeNull();
});

it("surfaces issues first and distinguishes disabled hosts from an offline thesis", async () => {
  vi.mocked(request).mockResolvedValueOnce({ total: 3, allowed: true, paper_allowed: false, tasks: [
    task,
    { ...task, id: "paper:two", label: "Late", host: null, details: { reason: "journal_outdated" } },
    { ...task, id: "thesis:a", kind: "thesis", host: null, label: "Thesis" },
  ] });
  render(<MemoryRouter><AutomationPanel /></MemoryRouter>);
  const cards = await screen.findAllByRole("article");
  expect(cards[0]).toHaveTextContent("Late");
  expect(cards[0]).toHaveTextContent("automation.journal");
  expect(cards[0]).not.toHaveTextContent("automation.paused");
  expect(cards[0]).toHaveTextContent("VIBE_TRADING_PAPER_AUTO_SETTLE=0");
  expect(cards[1]).toHaveTextContent("Thesis");
  expect(cards[1]).toHaveTextContent("automation.unknown");
  expect(screen.getAllByText("automation.check")[0]).toBeDisabled();
  expect(screen.getByRole("link", { name: task.label })).toHaveAttribute("href", "/paper-trading?account=one");
});

it("explains a disabled scheduler and does not infer settlement from a check date alone", async () => {
  vi.mocked(request).mockResolvedValueOnce({
    total: 1, allowed: false, paper_allowed: false,
    tasks: [{ ...task, host: null, details: { checked: "2026-12-10" } }],
  });
  render(<AutomationPanel account="one" />);
  expect(await screen.findByText("VIBE_TRADING_ENABLE_SCHEDULER=0")).toBeVisible();
  expect(screen.getByText(/scheduled.statusFailed/)).toBeVisible();
});

it("shows run outcomes, caller costs and historical reasons without inferring missing tokens", async () => {
  const history = ["pending", "settled", "incident", "catching_up", "partial", "no_change", "failed"].map(
    (outcome, seq) => ({ outcome, seq, ended: 1_790_000_000, calls: 1, tokens: seq === 0 ? null : seq === 1 ? 0 : 40 }),
  );
  respond({ history, details: { reason: "Market closed" } });
  render(<AutomationPanel account="one" />);
  fireEvent.click(await screen.findByText("automation.history"));
  expect(screen.getByText("Market closed")).toBeVisible();
  expect(screen.getByText(/AI × 1 · —/)).toBeVisible();
  expect(screen.getByText(/AI × 1 · 0/)).toBeVisible();
  expect(screen.getAllByText(/AI × 1 · 40/)).toHaveLength(5);
  for (const label of ["paper.daily_pending", "paper.daily_settled", "paper.daily_incident",
    "paper.daily_catching_up", "automation.partial", "automation.no_change", "scheduled.statusFailed"]) {
    expect(screen.getByText(label)).toBeInTheDocument();
  }
});

it("checks a hosted task and toggles diagnosis with the returned revision", async () => {
  respond({ due: null });
  render(<AutomationPanel account="one" />);
  expect(await screen.findByText(/automation.done/)).toBeVisible();
  vi.mocked(request).mockResolvedValueOnce({});
  respond({ due: 1, revision: "new", history: [{ seq: 1, ended: task.due, outcome: "settled", calls: 0 }] });
  fireEvent.click(screen.getByText("automation.check"));
  expect(await screen.findByText(/automation.late/)).toBeVisible();
  expect(screen.getByText(/automation.late/)).toHaveClass("text-danger");
  expect(request).toHaveBeenCalledWith(
    "/api/automations?key=paper%3Aone&action=check&revision=reviewed", { method: "POST" },
  );
  for (const [action, ai] of [["ai_on", 1], ["ai_off", 0]] as const) {
    vi.mocked(request).mockResolvedValueOnce({});
    respond({ ai, revision: "new" });
    fireEvent.click(screen.getByRole("checkbox"));
    await waitFor(() => expect(screen.getByRole("checkbox")).toHaveProperty("checked", !!ai));
    expect(request).toHaveBeenCalledWith(
      "/api/automations?key=paper%3Aone&action=" + action + "&revision=new", { method: "POST" },
    );
  }
});

it("suspends background retries when the initial task read fails", async () => {
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
  vi.useFakeTimers();
  try {
    vi.mocked(request).mockClear().mockRejectedValueOnce(new Error("Offline"));
    await act(async () => { render(<AutomationPanel />); });
    expect(screen.getByText("connection.requestFailed")).toBeVisible();
    await act(async () => { await vi.advanceTimersByTimeAsync(30000); });
    expect(request).toHaveBeenCalledOnce();
  } finally {
    vi.useRealTimers();
    hidden.mockRestore();
  }
});

it("continues polling queued tasks in a hidden tab and refreshes on returning to it", async () => {
  const updated = vi.fn();
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
  vi.useFakeTimers();
  try {
    vi.mocked(request).mockClear();
    respond({ queued: 1 });
    await act(async () => { render(<AutomationPanel account="one" updated={updated} />); });
    expect(screen.getByText(/automation.queued/)).toBeVisible();
    expect(screen.getByText("automation.check")).toBeDisabled();
    expect(updated).not.toHaveBeenCalled();
    respond({ running: true });
    await act(async () => { await vi.advanceTimersByTimeAsync(1500); });
    expect(screen.getByText(/automation.running/)).toBeVisible();
    expect(updated).not.toHaveBeenCalled();
    respond({ history: [{ seq: 1, ended: 1_790_000_000, outcome: "settled", calls: 0 }] });
    await act(async () => { await vi.advanceTimersByTimeAsync(1500); });
    expect(updated).toHaveBeenCalledOnce();
    await act(async () => { await vi.advanceTimersByTimeAsync(30000); });
    await act(async () => { fireEvent(document, new Event("visibilitychange")); });
    expect(request).toHaveBeenCalledTimes(3);
    hidden.mockReturnValue(false);
    vi.mocked(request).mockResolvedValueOnce({ total: 0, tasks: [] });
    await act(async () => { fireEvent(document, new Event("visibilitychange")); });
    expect(screen.getByText("automation.empty")).toBeVisible();
  } finally {
    vi.useRealTimers();
    hidden.mockRestore();
  }
});

it("loads the previous page without losing the total", async () => {
  const first = { total: 50, tasks: [task] };
  vi.mocked(request).mockResolvedValueOnce(first)
    .mockResolvedValueOnce({ ...first, tasks: [{ ...task, id: "paper:two", label: "Second" }] })
    .mockResolvedValueOnce(first);
  render(<MemoryRouter><AutomationPanel /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "reports.next" }));
  expect(await screen.findByText("26–26 / 50")).toBeVisible();
  expect(screen.getByRole("button", { name: "reports.next" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "reports.previous" }));
  expect(await screen.findByText(task.label)).toBeVisible();
  expect(screen.getByRole("button", { name: "reports.previous" })).toBeDisabled();
});

it.each(["resolve", "reject"] as const)("ignores a late %s after changing the account", async outcome => {
  const old = Promise.withResolvers<unknown>();
  vi.mocked(request).mockReturnValueOnce(old.promise);
  const { rerender } = render(<AutomationPanel account="one" />);
  expect(screen.getByText("scheduled.loading")).toBeVisible();
  respond({ id: "paper:two", details: { last_success: "2026-12-12" } });
  rerender(<AutomationPanel account="two" />);
  expect(await screen.findByText(/2026-12-12/)).toBeVisible();
  await act(async () => {
    if (outcome === "resolve") old.resolve({ total: 0, tasks: [] });
    else old.reject(new Error("Offline"));
  });
  expect(screen.getByText(/2026-12-12/)).toBeVisible();
});

it("prioritizes the latest failed run and permits a full minute of schedule delay", async () => {
  vi.spyOn(Date, "now").mockReturnValue(task.due * 1000 + 60000);
  const failure = { seq: 2, ended: task.due, outcome: "failed", calls: 0 };
  const settled = { ...failure, seq: 1, outcome: "settled" };
  vi.mocked(request).mockResolvedValueOnce({ total: 2, tasks: [
    { ...task, history: [settled, failure] },
    { ...task, id: "paper:two", label: "Failed account", history: [failure, settled] },
  ] });
  render(<MemoryRouter><AutomationPanel /></MemoryRouter>);
  const cards = await screen.findAllByRole("article");
  expect(cards[0]).toHaveTextContent("Failed account");
  const statuses = screen.getAllByText("automation.on · automation.api");
  expect(statuses[0]).toHaveClass("text-danger");
  expect(statuses[1]).not.toHaveClass("text-danger");
});

it("changes only research dispatch and displays the server result", async () => {
  const running = { enabled: true, running: true, paused: false, executable: true };
  const paused = { ...running, paused: true, executable: false };
  const snapshot = { total: 0, tasks: [], research: running };
  const refresh = Promise.withResolvers<typeof snapshot>();
  const read = vi.fn().mockResolvedValueOnce(snapshot).mockReturnValueOnce(refresh.promise).mockResolvedValue(snapshot);
  const update = vi.fn().mockResolvedValueOnce(paused).mockRejectedValueOnce(new Error("Denied")).mockResolvedValueOnce(running);
  vi.mocked(request).mockClear().mockImplementation(path => path === "/scheduled-runs/status" ? update() : read());
  render(<AutomationPanel />);
  expect(await screen.findByText("scheduled.pauseHint")).toBeVisible();
  fireEvent.click(await screen.findByText("scheduled.pauseResearch"));
  expect(await screen.findByText("scheduled.schedulerPaused")).toBeVisible();
  expect(screen.queryByText("scheduled.pauseHint")).toBeNull();
  expect(request).toHaveBeenCalledWith("/scheduled-runs/status", {
    method: "PUT", body: JSON.stringify({ paused: true }),
  });
  await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
  fireEvent.click(screen.getByText("scheduled.resumeResearch"));
  expect(await screen.findByRole("alert")).toBeVisible();
  expect(request).toHaveBeenCalledWith("/scheduled-runs/status", {
    method: "PUT", body: JSON.stringify({ paused: false }),
  });
  await act(async () => refresh.resolve({ ...snapshot, research: paused }));
  expect(screen.getByText("scheduled.schedulerPaused")).toBeVisible();
  expect(screen.getByRole("alert")).toBeVisible();
  fireEvent.click(screen.getByText("scheduled.resumeResearch"));
  expect(await screen.findByText("scheduled.schedulerRunning")).toBeVisible();
  expect(screen.queryByRole("alert")).toBeNull();
});
