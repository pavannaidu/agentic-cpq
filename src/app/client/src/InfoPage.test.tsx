import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { InfoPage } from "./InfoPage";

describe("Agentic CPQ user guide", () => {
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
});
