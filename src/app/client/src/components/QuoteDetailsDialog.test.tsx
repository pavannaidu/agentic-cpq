import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { api } from "../api";
import type { DraftOrder } from "../types";
import { EMPTY_QUOTE_DETAILS, QuoteDetailsDialog } from "./QuoteDetailsDialog";

beforeAll(() => vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} }));
afterEach(() => vi.restoreAllMocks());
afterAll(() => vi.unstubAllGlobals());

const approved: DraftOrder = {
  draft_order_id: "approved-draft", account_id: "account-1", status: "saved", version: 9,
  line_items: [], subtotal: 84_000, grand_total: 84_000,
  quote_details: { ...EMPTY_QUOTE_DETAILS, quote_name: "Clinic expansion" },
  approval: { status: "approved", required_role: "vp", can_request: false, can_decide: false },
};

describe("quote detail changes", () => {
  it("keeps unchanged Save disabled and ignores forced submission without invalidating approval", () => {
    const save = vi.spyOn(api, "updateQuoteDetails");
    const onSaved = vi.fn();
    render(<QuoteDetailsDialog open draft={approved} role="seller" onOpenChange={vi.fn()} onSaved={onSaved} />);
    expect(screen.getByRole("button", { name: "Save details" })).toBeDisabled();
    fireEvent.submit(document.getElementById("quote-details-form")!);
    expect(save).not.toHaveBeenCalled();
    expect(onSaved).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText("Quote name"), { target: { value: "Different name" } });
    expect(screen.getByRole("button", { name: "Save details" })).toBeEnabled();
    fireEvent.change(screen.getByLabelText("Quote name"), { target: { value: "Clinic expansion" } });
    expect(screen.getByRole("button", { name: "Save details" })).toBeDisabled();
  });

  it("still saves an actual commercial detail change with optimistic version protection", async () => {
    const updated = { ...approved, version: 10, quote_details: { ...approved.quote_details!, customer_reference: "Expansion-2026" } };
    const save = vi.spyOn(api, "updateQuoteDetails").mockResolvedValue(updated);
    const onSaved = vi.fn();
    render(<QuoteDetailsDialog open draft={approved} role="seller" onOpenChange={vi.fn()} onSaved={onSaved} />);
    fireEvent.change(screen.getByLabelText("Customer reference"), { target: { value: "Expansion-2026" } });
    fireEvent.submit(document.getElementById("quote-details-form")!);
    await waitFor(() => expect(save).toHaveBeenCalledWith("approved-draft", expect.objectContaining({ customer_reference: "Expansion-2026" }), 9, "seller"));
    expect(onSaved).toHaveBeenCalledWith(updated);
  });
});
