import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { expect, it, vi } from "vitest";
import { NautilusSetup, NautilusRecovery } from "../NautilusDaily";
import { request } from "@/lib/api";

vi.mock("@/lib/api", () => ({ request: vi.fn() }));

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
