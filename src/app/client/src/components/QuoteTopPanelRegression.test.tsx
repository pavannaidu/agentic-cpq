import { TooltipProvider } from "@databricks/appkit-ui/react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentProps } from "react";
import { describe, expect, it, vi } from "vitest";
import type { DraftLineItem, DraftOrder } from "../types";
import { QuotePanel } from "./QuotePanel";

const LINE: DraftLineItem = {
  sku: "EQUIP-1",
  title: "Imaging system",
  category: "Imaging",
  quantity: 1,
  unit_price: 1_000,
  list_price: 1_200,
};

const CARE_LINE: DraftLineItem = {
  sku: "SUPPORT-CARE-IMG",
  title: "Equipment Care · Imaging Care",
  category: "Care",
  quantity: 1,
  unit_price: 120,
  list_price: 120,
  is_addon: true,
  covers_sku: LINE.sku,
};

const SAVED_REVISION: DraftOrder = {
  draft_order_id: "draft-revision-abcdefgh",
  account_id: "account-1",
  status: "saved",
  revision_number: 2,
  parent_draft_order_id: "draft-original-12345678",
  source_quote_id: "quote-original-87654321",
  line_items: [LINE],
  subtotal: 1_000,
  grand_total: 1_000,
};

function TopPanels({
  dirty = false,
  draft = SAVED_REVISION,
  freshness = [],
  busy = false,
  agentBusy = false,
  role = "seller",
  onOpenProducts = vi.fn(),
  onQuantity = vi.fn(async () => undefined),
  onSave = vi.fn(async () => undefined),
  onOpenDetails = vi.fn(),
}: Partial<Pick<ComponentProps<typeof QuotePanel>,
  "dirty" | "draft" | "freshness" | "busy" | "agentBusy" | "role" | "onOpenProducts" | "onQuantity" | "onSave" | "onOpenDetails"
>>) {
  return (
    <TooltipProvider>
      <QuotePanel
        account={{ account_id: "account-1", name: "River Dental" }}
        draft={draft}
        freshness={freshness}
        role={role}
        dirty={dirty}
        busy={busy}
        agentBusy={agentBusy}
        onOpenProducts={onOpenProducts}
        onQuantity={onQuantity}
        onSetPrice={vi.fn(async () => undefined)}
        onRemove={vi.fn(async () => undefined)}
        onSave={onSave}
        onSend={vi.fn(async () => undefined)}
        onCreateRevision={vi.fn(async () => undefined)}
        onOpenDetails={onOpenDetails}
        onSalesChanged={vi.fn()}
      />
    </TooltipProvider>
  );
}

describe("quote top-panel identity", () => {
  it("presents one coherent revision and status identity without lifecycle duplication", () => {
    render(<TopPanels />);

    expect(screen.queryByRole("navigation", { name: "Quote lifecycle" })).not.toBeInTheDocument();
    expect(screen.queryByText(/Revision 2/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Draft abcdefgh/)).not.toBeInTheDocument();
    expect(screen.getAllByText("Saved", { exact: true })).toHaveLength(1);

    const quoteHeader = screen.getByRole("heading", { name: "River Dental" }).closest("header");
    expect(quoteHeader).not.toBeNull();
    expect(within(quoteHeader as HTMLElement).getByText("Quote", { exact: true })).toBeInTheDocument();
    expect(within(quoteHeader as HTMLElement).getByText("Saved", { exact: true })).toBeInTheDocument();

    const lineage = screen.getByText(/Based on quote .*87654321/i);
    expect(lineage).not.toHaveTextContent("Revision 2");
    expect(lineage).not.toHaveTextContent("Original unchanged");
  });

  it("keeps the save action label stable for clean and dirty saved revisions", () => {
    const { rerender } = render(<TopPanels />);

    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Saved" })).not.toBeInTheDocument();

    rerender(<TopPanels dirty />);

    expect(screen.getByRole("button", { name: "Save changes" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: "Saved" })).not.toBeInTheDocument();
  });

});

describe("quote controls during Genie work", () => {
  it.each(["draft", "saved"] as const)("keeps manual %s edits available while holding finalization", async (status) => {
    const user = userEvent.setup();
    const onOpenProducts = vi.fn();
    const onQuantity = vi.fn(async () => undefined);
    const onSave = vi.fn(async () => undefined);
    const onOpenDetails = vi.fn();
    const draft = { ...SAVED_REVISION, status, line_items: [{ ...LINE, quantity: 2 }] };
    render(<TopPanels draft={draft} dirty agentBusy onOpenProducts={onOpenProducts} onQuantity={onQuantity} onSave={onSave} onOpenDetails={onOpenDetails} />);

    expect(screen.getByRole("button", { name: "Decrease Imaging system quantity" })).toBeEnabled();
    expect(screen.getByRole("textbox", { name: "Net unit price for Imaging system" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Remove Imaging system" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Finalize & download" })).toBeDisabled();

    await user.click(screen.getByRole("button", { name: "Add product" }));
    await user.click(screen.getByRole("button", { name: "Increase Imaging system quantity" }));
    await user.click(screen.getByRole("button", { name: "Quote details" }));
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(onOpenProducts).toHaveBeenCalledOnce();
    expect(onQuantity).toHaveBeenCalledWith(draft.line_items[0], 3);
    expect(onOpenDetails).toHaveBeenCalledOnce();
    expect(onSave).toHaveBeenCalledOnce();
  });

  it("retains mutation locks while a quote action is saving", () => {
    render(<TopPanels busy dirty />);

    for (const name of ["Add product", "Increase Imaging system quantity", "Remove Imaging system", "Quote details", "Save changes", "Finalize & download"]) {
      expect(screen.getByRole("button", { name })).toBeDisabled();
    }
    expect(screen.getByRole("textbox", { name: "Net unit price for Imaging system" })).toBeDisabled();
  });

  it("holds approval submission while Genie is working and restores it afterward", () => {
    const draft: DraftOrder = {
      ...SAVED_REVISION,
      approval: { status: "not_requested", required_role: "manager", can_request: true, can_decide: false },
    };
    const { rerender } = render(<TopPanels draft={draft} agentBusy />);
    expect(screen.getByRole("button", { name: "Request manager approval" })).toBeDisabled();

    rerender(<TopPanels draft={draft} />);
    expect(screen.getByRole("button", { name: "Request manager approval" })).toBeEnabled();
  });

  it("keeps generated PDFs and details available while holding new versions and customer updates", () => {
    const draft: DraftOrder = { ...SAVED_REVISION, status: "quote-created", customer_status: "not_sent" };
    const { rerender } = render(<TopPanels draft={draft} agentBusy />);

    expect(screen.getByRole("button", { name: "Quote details" })).toBeEnabled();
    expect(screen.getByRole("link", { name: "View PDF" })).toHaveAttribute("href");
    expect(screen.getByRole("link", { name: "Download PDF" })).toHaveAttribute("href");
    expect(screen.getByRole("button", { name: "Create new version" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Record customer status" })).toBeDisabled();

    rerender(<TopPanels draft={draft} />);
    expect(screen.getByRole("button", { name: "Create new version" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Record customer status" })).toBeEnabled();
  });
});

describe("quote line layout", () => {
  it("keeps approval insights on the five persistent columns with optional cells for wider layouts", () => {
    render(<TopPanels role="manager" draft={{
      ...SAVED_REVISION,
      line_items: [{ ...LINE, approval_required: true, approval_reason: "Enterprise-segment capital purchase over $18,500 requires manager review.", gross_margin_pct: 28.1 }, CARE_LINE],
    }} />);

    const reason = screen.getByText(/Enterprise-segment capital purchase over \$18,500/);
    const row = reason.closest("tr");
    const cells = row?.querySelectorAll("td");
    expect(row).toHaveClass("line-insights-row");
    expect(cells).toHaveLength(2);
    expect(cells?.[0]).toHaveAttribute("colspan", "5");
    expect(cells?.[0]).toHaveClass("line-insights-content");
    expect(cells?.[1]).toHaveAttribute("colspan", "2");
    expect(cells?.[1]).toHaveClass("quote-optional-columns");
    expect(cells?.[1]).toHaveAttribute("aria-hidden", "true");
    expect(reason).toHaveTextContent(/pricing approval/i);
    expect(reason).not.toHaveTextContent(/manager review/i);
    expect(within(row as HTMLElement).getByText("28.1% gross margin")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Pricing flags 1" })).toBeInTheDocument();
  });

  it("retains neutral pricing-rule audit details after approval without showing a remaining line hold", () => {
    render(<TopPanels role="vp" draft={{
      ...SAVED_REVISION,
      grand_total: 109_038.72,
      line_items: [{ ...LINE, approval_required: true, approval_reason: "Enterprise-segment capital purchase over $18,500 requires manager review.", gross_margin_pct: 28.1 }, CARE_LINE],
      approval: { status: "approved", required_role: "vp", can_request: false, can_decide: false },
    }} />);

    expect(screen.getByRole("button", { name: "Finalize & download" })).toBeEnabled();
    expect(screen.queryByText("Approval required", { exact: true })).not.toBeInTheDocument();
    const reason = screen.getByText(/Enterprise-segment capital purchase over \$18,500/);
    expect(reason).toHaveTextContent(/pricing approval/i);
    expect(reason).not.toHaveClass("status-warning");
    expect(reason.querySelector("svg")).toBeNull();
    expect(reason.closest("tr")).toHaveClass("line-insights-resolved");
    expect(screen.getByText("28.1% gross margin")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Pricing flags 1" }).querySelector("svg")).toBeNull();
  });

  it("aligns net pricing as financial data and exposes the full freshness copy", () => {
    const detail = "Catalog pricing refreshed from the governed workspace source at 9:45 AM";
    render(<TopPanels freshness={[{ source: "catalog", status: "fresh", detail }]} />);

    expect(screen.getByRole("columnheader", { name: "Net unit" })).toHaveClass("table-number");
    const source = screen.getByText(`Pricing source · ${detail}`);
    expect(source.closest(".source-note")).not.toHaveAttribute("title");
  });

  it("keeps attached-care copy inside a table cell with explicit wrap targets", () => {
    render(<TopPanels draft={{ ...SAVED_REVISION, line_items: [LINE, CARE_LINE] }} />);

    const title = screen.getByText(CARE_LINE.title);
    const productCell = title.closest('[data-slot="table-cell"]');
    const metadata = within(productCell as HTMLElement).getByText("SUPPORT-CARE-IMG · Covers EQUIP-1");
    const mobileTotal = within(productCell as HTMLElement).getByText(/^\$120(?:\.00)? total$/);

    expect(productCell?.tagName).toBe("TD");
    expect(productCell).toHaveClass("care-plan-product");
    expect(productCell?.firstElementChild).toHaveClass("care-plan-product-content");
    expect(metadata).toHaveClass("care-plan-meta");
    expect(mobileTotal).toHaveClass("mobile-line-total");
    expect(mobileTotal).not.toBe(metadata);
  });
});
