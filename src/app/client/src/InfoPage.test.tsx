import { render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { InfoPage } from "./InfoPage";
import { env } from "node:process";

const WORKSPACE_ORIGIN = env.AGENTIC_CPQ_TEST_WORKSPACE_ORIGIN ?? "https://workspace.example.invalid";

describe("Agentic CPQ user guide", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => ({ links: [] }) }));
  });
  afterEach(() => { vi.unstubAllGlobals(); });
  it("presents practical quote steps instead of an architecture overview", () => {
    render(<InfoPage />);

    expect(screen.getByRole("heading", { level: 1, name: "How to use Agentic CPQ" })).toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "Quote workflow" })).getAllByRole("listitem")).toHaveLength(6);
    expect(screen.getByRole("heading", { name: "Try asking Genie" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Review a quote" })).toBeInTheDocument();
    expect(screen.queryByText("System architecture")).not.toBeInTheDocument();
  });

  it("links back to the quote workspace", () => {
    render(<InfoPage />);

    expect(screen.getByRole("link", { name: "Quote workspace" })).toHaveAttribute("href", "/");
  });

  it("opens the configured Genie space quietly below the guide", async () => {
    vi.mocked(fetch).mockResolvedValue({ ok: true, json: async () => ({ links: [{
      label: "Open Genie space", url: `${WORKSPACE_ORIGIN}/genie/rooms/configured-space`,
    }] }) } as Response);
    render(<InfoPage />);
    const link = await screen.findByRole("link", { name: "Open Genie space" });
    expect(fetch).toHaveBeenCalledWith("/api/workspace-assets");
    expect(link).toHaveAttribute("href", `${WORKSPACE_ORIGIN}/genie/rooms/configured-space`);
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
  });

  it("keeps the guide usable without workspace links", async () => {
    vi.mocked(fetch).mockRejectedValue(new Error("Unavailable"));
    render(<InfoPage />);
    await waitFor(() => expect(fetch).toHaveBeenCalledOnce());
    expect(screen.getByRole("heading", { level: 1, name: "How to use Agentic CPQ" })).toBeInTheDocument();
    expect(screen.queryByRole("navigation", { name: "Databricks workspace assets" })).not.toBeInTheDocument();
  });
});
