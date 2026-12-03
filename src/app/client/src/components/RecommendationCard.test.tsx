import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { DraftLineItem, Evidence, Recommendation } from "../types";
import { RecommendationCard } from "./RecommendationCard";

const EVIDENCE: Evidence = {
  citations: [],
  sql: "",
  columns: [],
  rows: [],
  checks: [],
  freshness: [],
  tools: [],
  truncated: false,
};

function line(sku: string, price: number): DraftLineItem {
  return {
    sku,
    title: `Product ${sku}`,
    category: "Equipment",
    quantity: 1,
    unit_price: price,
  };
}

function recommendation(items: DraftLineItem[], applyMode: "add" | "replace" = "add"): Recommendation {
  return {
    summary: "A governed recommendation",
    items,
    apply_mode: applyMode,
    recommendation_id: "recommendation-1",
    revision: 1,
  };
}

describe("RecommendationCard", () => {
  it.each([
    { rationale: "Three core operatories with shared imaging.", rationaleCount: 0 },
    { rationale: "Shared equipment stays at one for the clinic.", rationaleCount: 1 },
  ])("uses a concise option title and keeps each distinct narrative once", ({ rationale, rationaleCount }) => {
    const summary = "Three core operatories with shared imaging.";
    render(<RecommendationCard
      recommendation={{ ...recommendation([line("CORE", 500)]), summary, bundle_rationale: rationale }}
      displayTitle="Essential"
      currentLines={[]}
      role="seller"
      onApply={vi.fn(async () => undefined)}
      onEvidence={vi.fn()}
      evidence={EVIDENCE}
    />);
    expect(screen.getByRole("heading", { name: "Essential" })).toBeInTheDocument();
    expect(screen.getAllByText(summary)).toHaveLength(1);
    if (rationaleCount) expect(screen.getAllByText(rationale)).toHaveLength(1);
  });

  it("keeps the legacy summary title while suppressing an identical rationale", () => {
    render(<RecommendationCard
      recommendation={{ ...recommendation([line("CORE", 500)]), bundle_rationale: "A governed recommendation" }}
      currentLines={[]}
      role="seller"
      onApply={vi.fn(async () => undefined)}
      onEvidence={vi.fn()}
      evidence={EVIDENCE}
    />);
    expect(screen.getByRole("heading", { name: "A governed recommendation" })).toBeInTheDocument();
    expect(screen.getAllByText("A governed recommendation")).toHaveLength(1);
  });

  it.each([
    { current: 54_340, proposed: 81_510, threshold: 80_000, label: "Becomes required", detail: "Required before PDF" },
    { current: 54_340, proposed: 60_000, threshold: 50_000, label: "Still required", detail: "Required before PDF" },
    { current: 81_510, proposed: 65_000, threshold: 80_000, label: "Cleared", detail: "No hold" },
    { current: 81_510, proposed: 85_000, threshold: 90_000, label: "Clear", detail: "No hold" },
  ])("shows $label with the configured $threshold whole-quote policy", ({ current, proposed, threshold, label, detail }) => {
    render(
      <RecommendationCard
        recommendation={recommendation([line("CHAIR", proposed)], "replace")}
        currentLines={[line("CHAIR", current)]}
        approvalThreshold={threshold}
        role="seller"
        onApply={vi.fn(async () => undefined)}
        onEvidence={vi.fn()}
        evidence={EVIDENCE}
      />,
    );
    expect(screen.getByText(label, { exact: true })).toBeInTheDocument();
    expect(screen.getByText(detail, { exact: true })).toBeInTheDocument();
  });

  it("retains a line-level approval hold below the total threshold even when the scenario flag is false", () => {
    render(
      <RecommendationCard
        recommendation={recommendation([line("NEW", 500)])}
        currentLines={[{ ...line("HOLD", 1000), approval_required: true }]}
        approvalThreshold={100_000}
        requiresApproval={false}
        role="seller"
        onApply={vi.fn(async () => undefined)}
        onEvidence={vi.fn()}
        evidence={EVIDENCE}
      />,
    );
    expect(screen.getByText("Still required")).toBeInTheDocument();
    expect(screen.getByText("Required before PDF")).toBeInTheDocument();
  });

  it("applies an additive recommendation and opens its evidence", async () => {
    const user = userEvent.setup();
    const onApply = vi.fn(async () => undefined);
    const onEvidence = vi.fn();
    const proposed = line("NEW", 500);
    render(
      <RecommendationCard
        recommendation={recommendation([proposed])}
        currentLines={[]}
        role="seller"
        onApply={onApply}
        onEvidence={onEvidence}
        evidence={EVIDENCE}
      />,
    );

    await user.click(screen.getByRole("button", { name: "Apply 1 change" }));
    expect(onApply).toHaveBeenCalledOnce();
    expect(onApply).toHaveBeenCalledWith();

    await user.click(screen.getByRole("button", { name: "Details" }));
    expect(onEvidence).toHaveBeenCalledWith(EVIDENCE);
    expect(screen.getByRole("heading", { name: "A governed recommendation" })).toBeInTheDocument();
    expect(screen.queryByText("Ready", { exact: true })).not.toBeInTheDocument();
    expect(screen.queryByText("Recommended next quote", { exact: true })).not.toBeInTheDocument();
    expect(screen.queryByText(/AI-generated/i)).not.toBeInTheDocument();
  });

  it("requires confirmation before replacing existing quote lines", async () => {
    const user = userEvent.setup();
    const onApply = vi.fn(async () => undefined);
    const oldLine = line("OLD", 250);
    const newLine = line("NEW", 500);
    render(
      <RecommendationCard
        recommendation={recommendation([newLine], "replace")}
        currentLines={[oldLine]}
        role="seller"
        onApply={onApply}
        onEvidence={vi.fn()}
        evidence={EVIDENCE}
      />,
    );

    await user.click(screen.getByRole("button", { name: "Apply 2 changes" }));
    expect(onApply).not.toHaveBeenCalled();
    expect(screen.getByRole("alertdialog", { name: "Replace the current quote?" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Replace and apply" }));
    expect(onApply).toHaveBeenCalledOnce();
    expect(onApply).toHaveBeenCalledWith();
  });

  it("disables apply when the quote already matches", () => {
    const matching = line("MATCH", 100);
    render(
      <RecommendationCard
        recommendation={recommendation([matching])}
        currentLines={[matching]}
        role="seller"
        onApply={vi.fn(async () => undefined)}
        onEvidence={vi.fn()}
        evidence={EVIDENCE}
      />,
    );

    expect(screen.getByRole("button", { name: "Quote already matches" })).toBeDisabled();
  });

  it("keeps evidence available but prevents applying a recommendation without identity metadata", async () => {
    const user = userEvent.setup();
    const onApply = vi.fn(async () => undefined);
    const onEvidence = vi.fn();
    render(
      <RecommendationCard
        recommendation={{ ...recommendation([line("NEW", 500)]), recommendation_id: undefined }}
        currentLines={[]}
        role="seller"
        onApply={onApply}
        onEvidence={onEvidence}
        evidence={EVIDENCE}
      />,
    );

    expect(screen.getByRole("button", { name: "Regenerate to apply" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Details" }));
    expect(onEvidence).toHaveBeenCalledWith(EVIDENCE);
    expect(onApply).not.toHaveBeenCalled();
  });
});
