import { TooltipProvider } from "@databricks/appkit-ui/react";
import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { DraftOrder } from "../types";
import { QuotePanel } from "./QuotePanel";
import { WorkspaceHeader } from "./WorkspaceHeader";

const APPROVAL_DRAFT: DraftOrder = {
  draft_order_id: "draft-1",
  account_id: "account-1",
  status: "draft",
  line_items: [{
    sku: "EQUIP-1",
    title: "Equipment",
    category: "Equipment",
    quantity: 1,
    unit_price: 1_000,
    approval_required: true,
  }],
  subtotal: 1_000,
  grand_total: 1_000,
};

describe("workspace accessibility", () => {
  it("keeps named History browsing available while disabling context changes during Genie work", () => {
    render(
      <TooltipProvider>
        <WorkspaceHeader
          accounts={[{ account_id: "account-1", name: "River Dental" }]}
          accountId="account-1"
          user={{ username: "Seller" }}
          role="seller"
          allowedRoles={["seller", "manager"]}
          dark={false}
          busy
          onAccountChange={vi.fn()}
          onRoleChange={vi.fn()}
          onOpenAdmin={vi.fn()}
          onNewQuote={vi.fn()}
          onHistory={vi.fn()}
          onToggleTheme={vi.fn()}
        />
      </TooltipProvider>,
    );

    expect(screen.getByRole("button", { name: "Open quote history" })).toBeEnabled();
    expect(screen.getByRole("combobox", { name: "Select quote account" })).toBeDisabled();
    expect(screen.queryByRole("combobox", { name: "Select quote view" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "User menu for Seller, Seller role" })).toBeEnabled();
  });

  it("keeps the user and role menu reachable by an accessible button", () => {
    render(
      <TooltipProvider>
        <WorkspaceHeader
          accounts={[{ account_id: "account-1", name: "River Dental" }]}
          accountId="account-1"
          user={{ username: "Manager" }}
          role="seller"
          allowedRoles={["seller", "manager"]}
          dark={false}
          onAccountChange={vi.fn()}
          onRoleChange={vi.fn()}
          onOpenAdmin={vi.fn()}
          onNewQuote={vi.fn()}
          onHistory={vi.fn()}
          onToggleTheme={vi.fn()}
        />
      </TooltipProvider>,
    );

    expect(screen.queryByRole("combobox", { name: "Select quote view" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "User menu for Manager, Seller role" })).toBeEnabled();
  });

  it.each([
    { reason: "approval", agentBusy: false, draft: APPROVAL_DRAFT, label: "Finalize quote unavailable: clear quote approvals first." },
    { reason: "Genie work", agentBusy: true, draft: { ...APPROVAL_DRAFT, line_items: [{ ...APPROVAL_DRAFT.line_items[0], approval_required: false }] }, label: "Finalize quote unavailable: wait for Genie to finish." },
  ])("exposes the $reason finalization hold to keyboard users", ({ agentBusy, draft, label }) => {
    render(
      <TooltipProvider>
        <QuotePanel
          account={{ account_id: "account-1", name: "River Dental" }}
          draft={draft}
          agentBusy={agentBusy}
          freshness={[]}
          role="seller"
          onOpenProducts={vi.fn()}
          onQuantity={vi.fn(async () => undefined)}
          onSetPrice={vi.fn(async () => undefined)}
          onRemove={vi.fn(async () => undefined)}
          onSave={vi.fn(async () => undefined)}
          onSend={vi.fn(async () => undefined)}
          onCreateRevision={vi.fn(async () => undefined)}
        />
      </TooltipProvider>,
    );

    expect(screen.getByRole("button", { name: "Finalize & download" })).toBeDisabled();
    expect(screen.getByLabelText(label)).toHaveAttribute("tabindex", "0");
  });
});
