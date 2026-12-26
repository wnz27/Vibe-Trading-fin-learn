import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { PremarketSetup } from "../Premarket";
import { request } from "@/lib/api";

vi.mock("@/lib/api", () => ({ request: vi.fn() }));

it("enables a local brief for the selected project without sending a prompt or credentials", async () => {
  const refresh = vi.fn().mockResolvedValue(undefined);
  vi.mocked(request).mockResolvedValueOnce({ id: "morning" });
  render(<PremarketSetup projectId="project" refresh={refresh} />);
  fireEvent.click(screen.getByText("Local morning brief"));
  const symbols = screen.getByLabelText("Watchlist codes");
  fireEvent.change(symbols, { target: { value: "600519.SH, AAPL， MSFT" } });
  expect(fireEvent.keyDown(symbols, { key: "Enter" })).toBe(false);
  expect(screen.getByRole("checkbox")).not.toBeChecked();
  fireEvent.click(screen.getByRole("button", { name: "Schedule local brief" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Morning brief scheduled");
  expect(refresh).toHaveBeenCalled();
  expect(vi.mocked(request).mock.calls[0][0]).toBe("/scheduled-runs/premarket");
  expect(JSON.parse(String(vi.mocked(request).mock.calls[0][1]?.body))).toEqual({
    project_id: "project", watchlist: ["600519.SH", "AAPL", "MSFT"], include_portfolio: false,
  });
});

it("shows schedule errors and sends only explicitly opted-in portfolio access", async () => {
  const refresh = vi.fn();
  vi.mocked(request).mockRejectedValueOnce(new Error("Already scheduled"));
  render(<PremarketSetup projectId="second" refresh={refresh} />);
  fireEvent.click(screen.getByText("Local morning brief"));
  expect(screen.getByPlaceholderText("600519.SH, AAPL.US")).toBeEnabled();
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(screen.getByRole("button", { name: "Schedule local brief" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Already scheduled");
  expect(refresh).not.toHaveBeenCalled();
  expect(JSON.parse(String(vi.mocked(request).mock.calls.at(-1)?.[1]?.body))).toEqual({
    project_id: "second", watchlist: [], include_portfolio: true,
  });
});
