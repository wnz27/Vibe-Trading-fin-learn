import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { expect, it, vi } from "vitest";
import { NautilusSetup, NautilusRecovery } from "../NautilusDaily";
import { request } from "@/lib/api";

vi.mock("@/lib/api", () => ({ request: vi.fn() }));

const pendingPlan = {
  project_id: "project", root_id: "publication", model: "",
  next_run: "2025-04-09T00:15:00+00:00", research_date: "2025-04-08",
  binding: { series_id: "btc-daily", mode: "simulation", pending: true },
};

it("requires a matching source preview before enabling and offers date-specific recovery", async () => {
  const refresh = vi.fn().mockResolvedValue(undefined);
  const plan = {
    project_id: "project", model: "local", next_run: "2025-04-09T00:15:00+00:00", research_date: "2025-04-08",
    binding: { mode: "simulation", path_id: "BTCUSDT-50000-adaptive", strategy_version: "sample", series_id: "test" },
  };
  vi.mocked(request).mockResolvedValueOnce(plan).mockResolvedValueOnce({ id: "test" });
  render(<MemoryRouter><NautilusSetup projectId="project" refresh={refresh} /></MemoryRouter>);
  fireEvent.change(screen.getByLabelText("Research series"), { target: { value: "test" } });
  fireEvent.click(screen.getByText("Preview binding"));
  expect(await screen.findByText(/BTCUSDT-50000-adaptive/)).toBeVisible();
  expect(JSON.parse(String(vi.mocked(request).mock.calls.at(-1)?.[1]?.body))).toEqual({
    project_id: "project", series: "test", explain: false,
  });
  expect(refresh).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("Confirm binding"));
  expect(await screen.findByText("Binding saved")).toBeVisible();
  vi.mocked(request).mockResolvedValueOnce(["2025-04-08"]).mockResolvedValueOnce({outcome:"facts"});
  render(<NautilusRecovery id="test" refresh={refresh} />);
  fireEvent.click(screen.getByText("Find missed days"));
  fireEvent.click(await screen.findByText("2025-04-08"));
  fireEvent.click(screen.getByText("Backfill"));
  expect(await screen.findByText("Facts only")).toBeVisible();
});

it("confirms only daily gaps until a new source has been previewed and confirmed", async () => {
  const refresh = vi.fn().mockResolvedValue(undefined);
  vi.mocked(request).mockResolvedValueOnce(pendingPlan).mockResolvedValueOnce({ id: "job" });
  render(<NautilusSetup projectId="project" refresh={refresh} />);
  fireEvent.change(screen.getByLabelText("Research series"), { target: { value: "btc-daily" } });
  const explain = screen.getByLabelText(/Allow model interpretation/);
  fireEvent.click(explain);
  fireEvent.click(screen.getByLabelText("Record gaps only while no formal source is bound"));
  expect(explain).not.toBeChecked();
  expect(explain).toBeDisabled();
  fireEvent.click(screen.getByText("Preview binding"));
  expect(await screen.findByText(/New sources are never trusted automatically/)).toBeVisible();
  expect(screen.getByText(/btc-daily · UTC · project/)).toBeVisible();
  expect(screen.getByText(/Research day 2025-04-08/)).toBeVisible();
  expect(screen.queryByText(/Frozen strategy/)).not.toBeInTheDocument();
  const preview = vi.mocked(request).mock.calls.at(-1);
  expect(preview?.[0]).toBe("/scheduled-runs/nautilus/preview");
  expect(preview?.[1]?.method).toBe("POST");
  expect(JSON.parse(String(preview?.[1]?.body))).toEqual({
    series: "btc-daily", project_id: "project", explain: false, wait_for_source: true,
  });
  fireEvent.click(screen.getByText("Confirm daily gap tracking"));
  expect(await screen.findByText("Daily gap tracking enabled")).toBeVisible();
  expect(request).toHaveBeenLastCalledWith("/scheduled-runs/nautilus/confirm", {
    method: "POST", body: JSON.stringify(pendingPlan),
  });
  expect(refresh).toHaveBeenCalledOnce();
});

it("discards the pending preview and keeps interpretation off when gap tracking is deselected", async () => {
  vi.mocked(request).mockResolvedValueOnce(pendingPlan);
  render(<NautilusSetup projectId="project" refresh={vi.fn()} />);
  fireEvent.change(screen.getByLabelText("Research series"), { target: { value: "btc-daily" } });
  const wait = screen.getByLabelText("Record gaps only while no formal source is bound");
  fireEvent.click(wait);
  fireEvent.click(screen.getByText("Preview binding"));
  expect(await screen.findByText("Confirm daily gap tracking")).toBeVisible();
  fireEvent.click(wait);
  expect(screen.getByText("Preview binding")).toBeVisible();
  expect(screen.getByLabelText(/Allow model interpretation/)).toBeEnabled();
  expect(screen.getByLabelText(/Allow model interpretation/)).not.toBeChecked();
});

it("offers model interpretation only for a job with confirmed model access", () => {
  const refresh = vi.fn();
  const { rerender } = render(<NautilusRecovery id="local" refresh={refresh} />);
  expect(screen.getByText("Backfill")).toBeVisible();
  expect(screen.queryByText("Add interpretation")).not.toBeInTheDocument();
  rerender(<NautilusRecovery id="with-consent" refresh={refresh} canExplain />);
  expect(screen.getByText("Add interpretation")).toBeVisible();
});

it("shows a paused formal receiver without labeling it as a diagnostic", async () => {
  vi.mocked(request).mockResolvedValueOnce({
    ...pendingPlan, next_run: null, research_date: null,
    binding: { series_id: "btc-daily", mode: "simulation", path_id: "BTCUSDT-50000-adaptive" },
  });
  render(<NautilusSetup projectId="project" refresh={vi.fn()} />);
  fireEvent.change(screen.getByLabelText("Research series"), { target: { value: "btc-daily" } });
  fireEvent.click(screen.getByText("Preview binding"));
  expect(await screen.findByText("Paused")).toBeVisible();
  expect(screen.queryByText(/Historical diagnostics only/)).not.toBeInTheDocument();
});

it("chooses local rules without authorizing a model", async () => {
  vi.mocked(request).mockResolvedValueOnce({
    ...pendingPlan, local_rules: true, binding: { mode: "simulation", path_id: "okx-default" },
  });
  render(<NautilusSetup projectId="project" refresh={vi.fn()} />);
  fireEvent.change(screen.getByLabelText("Research series"), { target: { value: "btc-okx" } });
  const explain = screen.getByLabelText(/Allow model interpretation/);
  fireEvent.click(explain);
  fireEvent.click(screen.getByLabelText(/Use local rules/));
  expect(explain).not.toBeChecked();
  fireEvent.click(screen.getByText("Preview binding"));
  expect(await screen.findByText(/okx-default/)).toBeVisible();
  expect(JSON.parse(String(vi.mocked(request).mock.calls.at(-1)?.[1]?.body))).toEqual({
    project_id: "project", series: "btc-okx", explain: false, local_rules: true,
  });
});

it("limits a saved model to new research days", async () => {
  vi.mocked(request).mockResolvedValueOnce({
    ...pendingPlan, daily_model: true, binding: { mode: "simulation", path_id: "okx-default" },
  });
  render(<NautilusSetup projectId="project" refresh={vi.fn()} />);
  fireEvent.change(screen.getByLabelText("Research series"), { target: { value: "btc-okx" } });
  fireEvent.click(screen.getByLabelText(/once per new research day/));
  fireEvent.click(screen.getByText("Preview binding"));
  expect(await screen.findByText(/okx-default/)).toBeVisible();
  expect(JSON.parse(String(vi.mocked(request).mock.calls.at(-1)?.[1]?.body))).toEqual({
    project_id: "project", series: "btc-okx", explain: false, daily_model: true,
  });
});

it("runs the latest closed day without choosing a date or resuming the schedule", async () => {
  const refresh = vi.fn().mockResolvedValue(undefined);
  vi.mocked(request).mockResolvedValueOnce({
    outcome: "review", research_date: "2026-12-26", filed_project_id: "p1", project_revision: "note_r1@abc",
    repaired_dates: ["2026-12-24", "2026-12-25"],
  });
  render(<NautilusRecovery id="okx" refresh={refresh} canRun />);
  fireEvent.click(screen.getByRole("button", { name: "Run latest day" }));
  expect(screen.getByRole("button", { name: /Running/ })).toBeDisabled();
  expect(await screen.findByRole("link", { name: /2026-12-26/ })).toHaveAttribute("href", "/projects/p1?note=note_r1%40abc");
  expect(screen.getByText("Updated from historical order books · 2026-12-24, 2026-12-25")).toBeVisible();
  expect(request).toHaveBeenLastCalledWith("/scheduled-runs/okx/nautilus/run", { method: "POST" }, expect.any(Number));
  expect(refresh).toHaveBeenCalledOnce();
});

it("keeps the manual run separate from the date picker and backfill actions", async () => {
  vi.mocked(request).mockResolvedValueOnce([]);
  render(<NautilusRecovery id="okx" refresh={vi.fn()} canRun />);
  fireEvent.click(screen.getByText("Find missed days"));
  expect(screen.getByRole("button", { name: "Run latest day" })).toBeDisabled();
  expect(await screen.findByText("No missed days")).toBeVisible();
});
