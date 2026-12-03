import { TooltipProvider } from "@databricks/appkit-ui/react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { ApiError, api, fetchJson } from "../api";
import type { Account, ApprovalRequestItem, DraftOrder, QuoteApproval } from "../types";
import { AccountDetailsDialog } from "./AccountDetailsDialog";
import { ApprovalPanel } from "./ApprovalPanel";
import { HistoryPanel } from "./HistoryPanel";
import { EMPTY_QUOTE_DETAILS, QuoteDetailsDialog } from "./QuoteDetailsDialog";
import { QuoteOutcomePanel } from "./QuoteOutcomePanel";
import { QuotePanel } from "./QuotePanel";
import { WorkspaceHeader } from "./WorkspaceHeader";

beforeAll(() => {
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  Object.defineProperty(Element.prototype, "scrollIntoView", { configurable: true, value: vi.fn() });
  Object.defineProperty(Element.prototype, "hasPointerCapture", { configurable: true, value: () => false });
  Object.defineProperty(Element.prototype, "setPointerCapture", { configurable: true, value: () => {} });
  Object.defineProperty(Element.prototype, "releasePointerCapture", { configurable: true, value: () => {} });
});
afterEach(() => vi.restoreAllMocks());
afterAll(() => { vi.unstubAllGlobals(); for (const key of ["scrollIntoView", "hasPointerCapture", "setPointerCapture", "releasePointerCapture"]) Reflect.deleteProperty(Element.prototype, key); });

const ACCOUNT: Account = { account_id: "river", name: "Riverfront Dental", segment: "mid-market", version: 3, primary_contact_name: "Dr. Lee", primary_contact_email: "lee@example.com", billing_address: "100 Main St", shipping_address: "200 Clinic St", relationship_status: "customer" };
const APPROVAL: QuoteApproval = { status: "not_requested", required_role: "vp", can_request: true, can_decide: false };
function order(overrides: Partial<DraftOrder> = {}): DraftOrder {
  return { draft_order_id: "draft-river", account_id: "river", status: "saved", version: 4, revision_number: 1, line_items: [{ sku: "CORE", title: "Core setup", category: "Equipment", quantity: 2, unit_price: 42_000, approval_required: true }], subtotal: 84_000, grand_total: 84_000, quote_details: { ...EMPTY_QUOTE_DETAILS, quote_name: "North clinic expansion", contact_name: "Dr. Lee" }, approval: APPROVAL, ...overrides };
}

describe("account maintenance", () => {
  it("creates a prospect with contact and delivery details without letting a seller set pricing segment", async () => {
    const user = userEvent.setup();
    const saved = { ...ACCOUNT, account_id: "new", name: "Oak Dental", version: 0 };
    const create = vi.spyOn(api, "createAccount").mockResolvedValue(saved);
    const onSaved = vi.fn();
    render(<AccountDetailsDialog open account={null} accounts={[ACCOUNT]} role="seller" onOpenChange={vi.fn()} onSaved={onSaved} />);
    expect(screen.getByLabelText("Pricing segment")).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Account name *"), { target: { value: "Oak Dental" } });
    fireEvent.change(screen.getByLabelText("Email"), { target: { value: "buyer@oak.example" } });
    fireEvent.change(screen.getByLabelText("Shipping address"), { target: { value: "10 Oak Ave" } });
    await user.click(screen.getByRole("button", { name: "Create account" }));
    await waitFor(() => expect(create).toHaveBeenCalledOnce());
    expect(create.mock.calls[0][0]).toMatchObject({ account_name: "Oak Dental", relationship_status: "prospect", primary_contact_email: "buyer@oak.example", shipping_address: "10 Oak Ave" });
    expect(create.mock.calls[0][0]).not.toHaveProperty("segment");
    expect(onSaved).toHaveBeenCalledWith(saved, true);
  });

  it("offers the existing account when a duplicate name is entered", async () => {
    const create = vi.spyOn(api, "createAccount");
    const onUseExisting = vi.fn();
    render(<AccountDetailsDialog open account={null} accounts={[ACCOUNT]} role="seller" onOpenChange={vi.fn()} onSaved={vi.fn()} onUseExisting={onUseExisting} />);
    fireEvent.change(screen.getByLabelText("Account name *"), { target: { value: "  riverfront dental  " } });
    fireEvent.submit(document.getElementById("account-details-form")!);
    expect(await screen.findByRole("alert")).toHaveTextContent("An account with this name already exists.");
    fireEvent.click(screen.getByRole("button", { name: "Open existing account" }));
    expect(onUseExisting).toHaveBeenCalledWith("river");
    expect(create).not.toHaveBeenCalled();
  });

  it("saves account changes against the displayed account version", async () => {
    const save = vi.spyOn(api, "updateAccount").mockResolvedValue({ ...ACCOUNT, primary_contact_name: "Sam Lee", version: 4 });
    render(<AccountDetailsDialog open account={ACCOUNT} accounts={[ACCOUNT]} role="manager" onOpenChange={vi.fn()} onSaved={vi.fn()} />);
    fireEvent.change(screen.getByLabelText("Contact name"), { target: { value: "Sam Lee" } });
    fireEvent.submit(document.getElementById("account-details-form")!);
    await waitFor(() => expect(save).toHaveBeenCalledWith("river", expect.objectContaining({ expected_version: 3, primary_contact_name: "Sam Lee", segment: "mid-market" })));
  });
});

describe("quote commercial details", () => {
  it("retains seller entries after a stale save and uses the refreshed quote version for retry", async () => {
    const current = order();
    const refreshed = order({ version: 5 });
    const save = vi.spyOn(api, "updateQuoteDetails").mockRejectedValueOnce(new ApiError("Quote version is stale.", 409)).mockResolvedValueOnce(order({ version: 6 }));
    vi.spyOn(api, "getDraft").mockResolvedValue(refreshed);
    function Details() { const [draft, setDraft] = useState(current); return <QuoteDetailsDialog open draft={draft} role="seller" onSaved={setDraft} onOpenChange={vi.fn()} />; }
    render(<Details />);
    fireEvent.change(screen.getByLabelText("Quote name"), { target: { value: "North clinic phase 2" } });
    fireEvent.submit(document.getElementById("quote-details-form")!);
    expect(await screen.findByRole("alert")).toHaveTextContent("Your entries are retained");
    expect(screen.getByLabelText("Quote name")).toHaveValue("North clinic phase 2");
    fireEvent.submit(document.getElementById("quote-details-form")!);
    await waitFor(() => expect(save).toHaveBeenLastCalledWith("draft-river", expect.objectContaining({ quote_name: "North clinic phase 2" }), 5, "seller"));
  });

  it("keeps generated quote details read-only", () => {
    render(<QuoteDetailsDialog open draft={order({ status: "quote-created", quote_id: "Q1" })} role="seller" onSaved={vi.fn()} onOpenChange={vi.fn()} />);
    expect(screen.getByLabelText("Quote name")).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Save details" })).not.toBeInTheDocument();
    expect(screen.getByText(/Create a new version to change them/)).toBeInTheDocument();
  });
});

describe("approval lifecycle", () => {
  it("submits the business justification with the current quote version", async () => {
    const submit = vi.spyOn(api, "requestApproval").mockResolvedValue(order({ approval: { ...APPROVAL, status: "pending", can_request: false } }));
    const onChanged = vi.fn();
    render(<ApprovalPanel draft={order()} role="seller" onChanged={onChanged} />);
    fireEvent.click(screen.getByRole("button", { name: "Request VP approval" }));
    fireEvent.click(screen.getByRole("button", { name: "Submit approval request" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Add a short business justification");
    expect(submit).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText("Business justification"), { target: { value: "Two complete rooms are required for opening." } });
    fireEvent.click(screen.getByRole("button", { name: "Submit approval request" }));
    await waitFor(() => expect(submit).toHaveBeenCalledWith("draft-river", "Two complete rooms are required for opening.", 4, "seller"));
    expect(onChanged).toHaveBeenCalledOnce();
  });

  it("gives the matching VP an explicit review before creating an audited request and approval", async () => {
    const pending = order({ version: 6, approval: { ...APPROVAL, status: "pending", request_id: "req-current", can_request: false, can_decide: true } });
    const approved = order({ version: 6, approval: { ...pending.approval!, status: "approved", can_decide: false } });
    const submit = vi.spyOn(api, "requestApproval").mockResolvedValue(pending);
    const decide = vi.spyOn(api, "decideApproval").mockResolvedValue(approved);
    const onChanged = vi.fn();
    render(<ApprovalPanel draft={order()} role="vp" onChanged={onChanged} />);
    expect(screen.queryByRole("button", { name: "Request VP approval" })).not.toBeInTheDocument();
    expect(screen.getByText("Review this quote as Regional VP and record your decision.")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Review & approve" }));
    expect(submit).not.toHaveBeenCalled();
    expect(decide).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: /^Approve$/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Add a short business justification.");
    expect(submit).not.toHaveBeenCalled();

    fireEvent.change(screen.getByLabelText("Business justification"), { target: { value: "Scope and pricing reviewed for the new clinic." } });
    fireEvent.click(screen.getByRole("button", { name: /^Approve$/ }));
    await waitFor(() => expect(decide).toHaveBeenCalledWith("req-current", "approved", "Scope and pricing reviewed for the new clinic.", 6, "vp"));
    expect(submit).toHaveBeenCalledWith("draft-river", "Scope and pricing reviewed for the new clinic.", 4, "vp");
    expect(onChanged).toHaveBeenNthCalledWith(1, pending);
    expect(onChanged).toHaveBeenLastCalledWith(approved);
    expect(onChanged.mock.invocationCallOrder[0]).toBeLessThan(decide.mock.invocationCallOrder[0]);
  });

  it("retains the current quote and justification when starting a VP review fails", async () => {
    const submit = vi.spyOn(api, "requestApproval").mockRejectedValue(new ApiError("Approval service is unavailable.", 503));
    const decide = vi.spyOn(api, "decideApproval");
    const onChanged = vi.fn();
    render(<ApprovalPanel draft={order()} role="vp" onChanged={onChanged} />);
    fireEvent.click(screen.getByRole("button", { name: "Review & approve" }));
    fireEvent.change(screen.getByLabelText("Business justification"), { target: { value: "Reviewed the equipment scope." } });
    fireEvent.click(screen.getByRole("button", { name: /^Approve$/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Approval service is unavailable.");
    expect(screen.getByLabelText("Business justification")).toHaveValue("Reviewed the equipment scope.");
    expect(screen.getByRole("button", { name: /^Approve$/ })).toBeEnabled();
    expect(submit).toHaveBeenCalledOnce();
    expect(decide).not.toHaveBeenCalled();
    expect(onChanged).not.toHaveBeenCalled();
  });

  it("retains the newly pending request if the VP decision fails and retries that request", async () => {
    const pending = order({ version: 7, approval: { ...APPROVAL, status: "pending", request_id: "req-preserved", can_request: false, can_decide: true } });
    const submit = vi.spyOn(api, "requestApproval").mockResolvedValue(pending);
    const decide = vi.spyOn(api, "decideApproval")
      .mockRejectedValueOnce(new ApiError("Decision service is unavailable.", 503))
      .mockResolvedValueOnce(order({ version: 7, approval: { ...pending.approval!, status: "approved", can_decide: false } }));
    function Review() { const [draft, setDraft] = useState(order()); return <ApprovalPanel draft={draft} role="vp" onChanged={setDraft} />; }
    render(<Review />);
    fireEvent.click(screen.getByRole("button", { name: "Review & approve" }));
    fireEvent.change(screen.getByLabelText("Business justification"), { target: { value: "Reviewed complete scope." } });
    fireEvent.click(screen.getByRole("button", { name: /^Approve$/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The approval request was created. Decision service is unavailable.");
    expect(screen.getByText("Review approval", { exact: true })).toBeInTheDocument();
    expect(screen.getByLabelText("Decision comment")).toBeEnabled();
    expect(screen.getByLabelText("Decision comment")).toHaveValue("Reviewed complete scope.");
    expect(screen.queryByRole("button", { name: "Review & approve" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /^Approve$/ }));
    await waitFor(() => expect(screen.getByText("Approved", { exact: true })).toBeInTheDocument());
    expect(submit).toHaveBeenCalledOnce();
    expect(decide).toHaveBeenCalledTimes(2);
    expect(decide).toHaveBeenLastCalledWith("req-preserved", "approved", "Reviewed complete scope.", 7, "vp");
  });

  it.each([
    { can_decide: false, required_role: "vp" as const },
    { can_decide: true, required_role: "manager" as const },
  ])("rechecks returned reviewer authority before recording a direct VP decision: %j", async (authority) => {
    const pending = order({ version: 5, approval: { ...APPROVAL, ...authority, status: "pending", request_id: "req-recheck", can_request: false } });
    vi.spyOn(api, "requestApproval").mockResolvedValue(pending);
    const decide = vi.spyOn(api, "decideApproval");
    const onChanged = vi.fn();
    render(<ApprovalPanel draft={order()} role="vp" onChanged={onChanged} />);
    fireEvent.click(screen.getByRole("button", { name: "Review & approve" }));
    fireEvent.change(screen.getByLabelText("Business justification"), { target: { value: "Review equipment pricing." } });
    fireEvent.click(screen.getByRole("button", { name: /^Approve$/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Review the updated quote before deciding.");
    expect(onChanged).toHaveBeenCalledWith(pending);
    expect(decide).not.toHaveBeenCalled();
  });

  it("distinguishes a manager requesting VP approval from the VP reviewing it", () => {
    const { rerender } = render(<ApprovalPanel draft={order()} role="manager" onChanged={vi.fn()} />);
    expect(screen.getByRole("button", { name: "Request VP approval" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: "Review & approve" })).not.toBeInTheDocument();
    rerender(<ApprovalPanel draft={order()} role="vp" onChanged={vi.fn()} />);
    expect(screen.getByRole("button", { name: "Review & approve" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: "Request VP approval" })).not.toBeInTheDocument();
  });

  it("requires the server capability and matching approval role before showing decision actions", () => {
    const pending = order({ approval: { ...APPROVAL, status: "pending", request_id: "req-1", can_request: false, can_decide: true } });
    const { rerender } = render(<ApprovalPanel draft={pending} role="manager" onChanged={vi.fn()} />);
    expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
    rerender(<ApprovalPanel draft={pending} role="vp" onChanged={vi.fn()} />);
    expect(screen.getByRole("button", { name: "Approve" })).toBeEnabled();
    rerender(<ApprovalPanel draft={{ ...pending, approval: { ...pending.approval!, can_decide: false } }} role="vp" onChanged={vi.fn()} />);
    expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
  });

  it("shows identical request and decision notes only once while retaining distinct audit notes", () => {
    const approved = order({ approval: { ...APPROVAL, status: "approved", can_request: false, request_note: "  Scope and pricing reviewed.  ", decision_note: "Scope and pricing reviewed.", decided_by: "vp@example.com" } });
    const { rerender } = render(<ApprovalPanel draft={approved} role="vp" onChanged={vi.fn()} />);
    expect(screen.queryByText("Request:", { exact: true })).not.toBeInTheDocument();
    expect(screen.getAllByText(/Scope and pricing reviewed\./)).toHaveLength(1);
    expect(screen.getByText("Decision:", { exact: true })).toBeInTheDocument();
    expect(screen.getByText("Decision by vp@example.com")).toBeInTheDocument();

    rerender(<ApprovalPanel draft={{ ...approved, approval: { ...approved.approval!, request_note: "Clinic opening requires this scope." } }} role="vp" onChanged={vi.fn()} />);
    expect(screen.getByText("Request:", { exact: true })).toBeInTheDocument();
    expect(screen.getByText("Clinic opening requires this scope.")).toBeInTheDocument();
    expect(screen.getByText("Decision:", { exact: true })).toBeInTheDocument();
    expect(screen.getByText(/Scope and pricing reviewed\./)).toBeInTheDocument();
  });

  it("labels an invalidated approval's decision and reviewer as previous", () => {
    render(<ApprovalPanel draft={order({ approval: { ...APPROVAL, status: "stale", request_note: "Clinic opening scope.", decision_note: "Approved the earlier configuration.", decided_by: "vp@example.com" } })} role="vp" onChanged={vi.fn()} />);
    expect(screen.getByText("Previous decision:", { exact: true })).toBeInTheDocument();
    expect(screen.getByText("Previous decision by vp@example.com")).toBeInTheDocument();
    expect(screen.getByText("Approved the earlier configuration.")).toBeInTheDocument();
    expect(screen.queryByText("Decision:", { exact: true })).not.toBeInTheDocument();
    expect(screen.queryByText("Decision by vp@example.com")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Review & approve" })).toBeEnabled();
  });

  it("keeps approval comment labels scoped when the same quote is shown in the workspace and History", () => {
    const pending = order({ approval: { ...APPROVAL, status: "pending", request_id: "req-1", can_request: false, can_decide: true } });
    render(<>
      <section aria-label="Workspace approval"><ApprovalPanel draft={pending} role="vp" onChanged={vi.fn()} /></section>
      <section aria-label="History approval"><ApprovalPanel draft={pending} role="vp" onChanged={vi.fn()} /></section>
    </>);
    const workspace = within(screen.getByRole("region", { name: "Workspace approval" }));
    const history = within(screen.getByRole("region", { name: "History approval" }));
    const workspaceComment = workspace.getByRole("textbox", { name: "Decision comment" });
    const historyComment = history.getByRole("textbox", { name: "Decision comment" });
    expect(workspaceComment.id).not.toBe(historyComment.id);
    expect(workspace.getByLabelText("Decision comment")).toBe(workspaceComment);
    expect(history.getByLabelText("Decision comment")).toBe(historyComment);
  });

  it("requires a rejection explanation and submits a VP decision", async () => {
    const reject = vi.spyOn(api, "decideApproval").mockResolvedValue(order({ approval: { ...APPROVAL, status: "rejected", decision_note: "Need delivery confirmation." } }));
    render(<ApprovalPanel draft={order({ approval: { ...APPROVAL, status: "pending", request_id: "req-1", can_decide: true, can_request: false, request_note: "Clinic opening" } })} role="vp" onChanged={vi.fn()} />);
    expect(screen.getByText("Clinic opening")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Reject" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Add a comment");
    fireEvent.change(screen.getByLabelText("Decision comment"), { target: { value: "Need delivery confirmation." } });
    fireEvent.click(screen.getByRole("button", { name: "Reject" }));
    await waitFor(() => expect(reject).toHaveBeenCalledWith("req-1", "rejected", "Need delivery confirmation.", 4, "vp"));
  });

  it("refreshes a stale approval rather than retrying the old decision", async () => {
    const decide = vi.spyOn(api, "decideApproval").mockRejectedValue(new ApiError("The approval snapshot is stale.", 409, "stale_approval"));
    const fresh = order({ version: 5, approval: { ...APPROVAL, status: "stale" } });
    vi.spyOn(api, "getDraft").mockResolvedValue(fresh);
    function Review() { const [draft, setDraft] = useState(order({ approval: { ...APPROVAL, status: "pending", can_decide: true, can_request: false, request_id: "req-1" } })); return <ApprovalPanel draft={draft} role="vp" onChanged={setDraft} />; }
    render(<Review />);
    fireEvent.click(screen.getByRole("button", { name: "Approve" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Review it before trying again");
    expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Review & approve" })).toBeInTheDocument();
    expect(decide).toHaveBeenCalledOnce();
  });

  it("allows PDF generation for a server-approved quote and restores the hold after a commercial change", () => {
    const props = { account: ACCOUNT, freshness: [], role: "seller" as const, onOpenProducts: vi.fn(), onQuantity: vi.fn(), onSetPrice: vi.fn(), onRemove: vi.fn(), onSave: vi.fn(), onSend: vi.fn(), onCreateRevision: vi.fn(), onSalesChanged: vi.fn() };
    const approved = order({ approval: { ...APPROVAL, status: "approved", can_request: false } });
    const { rerender } = render(<TooltipProvider><QuotePanel {...props} draft={approved} /></TooltipProvider>);
    expect(screen.getByRole("button", { name: "Finalize & download" })).toBeEnabled();
    expect(screen.getByRole("heading", { name: "North clinic expansion" })).toBeInTheDocument();
    rerender(<TooltipProvider><QuotePanel {...props} draft={order({ version: 5, approval: { ...APPROVAL, status: "stale" } })} /></TooltipProvider>);
    expect(screen.getByRole("button", { name: "Finalize & download" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Request VP approval again" })).toBeInTheDocument();
  });

  it("uses the structured approval panel without an empty or duplicate legacy summary", () => {
    const props = { account: ACCOUNT, freshness: [], role: "seller" as const, onOpenProducts: vi.fn(), onQuantity: vi.fn(), onSetPrice: vi.fn(), onRemove: vi.fn(), onSave: vi.fn(), onSend: vi.fn(), onCreateRevision: vi.fn() };
    const held = order();
    const { rerender } = render(<TooltipProvider><QuotePanel {...props} draft={held} onSalesChanged={vi.fn()} /></TooltipProvider>);
    expect(screen.getByRole("region", { name: "Quote approval" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Quote summary" })).not.toBeInTheDocument();
    rerender(<TooltipProvider><QuotePanel {...props} draft={{ ...held, line_items: [{ ...held.line_items[0], list_price: 43_000 }] }} onSalesChanged={vi.fn()} /></TooltipProvider>);
    expect(screen.getByRole("region", { name: "Quote summary" })).toHaveTextContent("Savings");
    expect(screen.getByRole("region", { name: "Quote summary" })).not.toHaveTextContent("Approval");
    rerender(<TooltipProvider><QuotePanel {...props} draft={held} /></TooltipProvider>);
    expect(screen.queryByRole("region", { name: "Quote approval" })).not.toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Quote summary" })).toHaveTextContent("Approval");
  });
});

describe("sales history and customer response", () => {
  it.each([["desktop", false], ["mobile", true]] as const)("reviews cross-account pending approvals on %s", async (_layout, compact) => {
    const user = userEvent.setup();
    const history = vi.spyOn(api, "history").mockResolvedValue({ items: [] });
    const request: ApprovalRequestItem = { request_id: "req-1", draft_order_id: "draft-other", account_id: "other", account_name: "Oak Dental", quote_name: "Oak expansion", total: 95_000, required_role: "vp", status: "pending", requested_at: "2026-12-01", requested_by: "seller@example.com", note: "Opening date commitment", can_decide: true, draft_version: 7 };
    const queue = vi.spyOn(api, "approvalRequests").mockResolvedValue({ items: [request], allowed_roles: ["vp"] });
    vi.spyOn(api, "getDraft").mockResolvedValue(order({ draft_order_id: "draft-other", account_id: "other", version: 7, approval: { ...APPROVAL, status: "pending", request_id: "req-1", can_decide: true, can_request: false } }));
    const onLoadDraft = vi.fn().mockResolvedValue(undefined);
    const onOpenChange = vi.fn();
    render(<HistoryPanel open compact={compact} account={ACCOUNT} currentDraft={order()} role="vp" onOpenChange={onOpenChange} onLoadDraft={onLoadDraft} />);
    expect(screen.getByRole("dialog", { name: "History" })).toHaveAccessibleDescription("Riverfront Dental");
    if (!compact) {
      fireEvent.change(screen.getByRole("textbox", { name: "Search quote history" }), { target: { value: "expansion" } });
      await waitFor(() => expect(history).toHaveBeenLastCalledWith("river", "vp", { q: "expansion" }));
      await user.click(screen.getByRole("combobox", { name: "Filter quote status" }));
      await user.click(screen.getByRole("option", { name: "Accepted" }));
      await waitFor(() => expect(history).toHaveBeenLastCalledWith("river", "vp", { q: "expansion", status: "accepted" }));
    }
    fireEvent.click(screen.getByRole("button", { name: "Pending approvals" }));
    expect(await screen.findByRole("button", { name: "Oak expansion" })).toBeInTheDocument();
    expect(screen.getByRole("dialog", { name: "History" })).toHaveAccessibleDescription("Pending approvals · All accounts");
    expect(queue).toHaveBeenCalledWith("vp");
    fireEvent.click(screen.getByRole("button", { name: "Oak expansion" }));
    const approve = await screen.findByRole("button", { name: "Approve" });
    const openQuote = screen.getByRole("button", { name: "Open quote" });
    expect(openQuote.compareDocumentPosition(approve) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(approve).toBeEnabled();
    expect(screen.getByText("Opening date commitment")).toBeInTheDocument();
    fireEvent.click(openQuote);
    await waitFor(() => expect(onLoadDraft).toHaveBeenCalledWith(expect.objectContaining({ draft_order_id: "draft-other", account_id: "other" })));
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("records acceptance and exposes the accepted order handoff", async () => {
    const user = userEvent.setup();
    const accepted = order({ status: "quote-created", quote_id: "Q1", customer_status: "accepted", po_reference: "PO-2026-84", version: 5 });
    const update = vi.spyOn(api, "updateCustomerStatus").mockResolvedValue(accepted);
    function Outcome() { const [draft, setDraft] = useState(order({ status: "quote-created", quote_id: "Q1", customer_status: "not_sent" })); return <QuoteOutcomePanel draft={draft} role="seller" onChanged={setDraft} />; }
    render(<Outcome />);
    expect(screen.queryByRole("button", { name: "Download order handoff" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Record customer status" }));
    await user.click(screen.getByRole("combobox", { name: "Customer status" }));
    await user.click(screen.getByRole("option", { name: "Accepted" }));
    fireEvent.change(screen.getByLabelText("Customer PO reference"), { target: { value: "PO-2026-84" } });
    await user.click(screen.getByRole("button", { name: "Save customer status" }));
    await waitFor(() => expect(update).toHaveBeenCalledWith("draft-river", "accepted", "PO-2026-84", 4, "seller"));
    expect(await screen.findByRole("button", { name: "Download order handoff" })).toBeEnabled();
  });

  it("downloads the server handoff blob, disables duplicate clicks and delays URL cleanup", async () => {
    const handoff = { blob: new Blob(['{"quote_id":"Q1","customer_status":"accepted"}'], { type: "application/json" }), filename: "handoff-Q1.json" };
    let resolveDownload!: (document: typeof handoff) => void;
    const download = vi.spyOn(api, "downloadHandoff").mockImplementation(() => new Promise((resolve) => { resolveDownload = resolve; }));
    const createDescriptor = Object.getOwnPropertyDescriptor(URL, "createObjectURL");
    const revokeDescriptor = Object.getOwnPropertyDescriptor(URL, "revokeObjectURL");
    const createObjectURL = vi.fn(() => "blob:server-handoff");
    const revokeObjectURL = vi.fn();
    Object.defineProperty(URL, "createObjectURL", { configurable: true, value: createObjectURL });
    Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: revokeObjectURL });
    const clicked: HTMLAnchorElement[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) { clicked.push(this); });
    const timers = vi.spyOn(window, "setTimeout");
    try {
      render(<QuoteOutcomePanel draft={order({ status: "quote-created", quote_id: "Q1", customer_status: "accepted" })} role="seller" onChanged={vi.fn()} />);
      const button = screen.getByRole("button", { name: "Download order handoff" });
      fireEvent.click(button);
      expect(button).toBeDisabled();
      expect(button).toHaveAttribute("aria-busy", "true");
      fireEvent.click(button);
      expect(download).toHaveBeenCalledOnce();
      await act(async () => resolveDownload(handoff));
      expect(download).toHaveBeenCalledWith("draft-river");
      expect(createObjectURL).toHaveBeenCalledWith(handoff.blob);
      expect(clicked).toHaveLength(1);
      expect(clicked[0].href).toBe("blob:server-handoff");
      expect(clicked[0].download).toBe("handoff-Q1.json");
      expect(clicked[0]).not.toBeInTheDocument();
      expect(button).toBeEnabled();
      expect(revokeObjectURL).not.toHaveBeenCalled();
      const cleanupIndex = timers.mock.calls.findIndex((call) => call[1] === 60_000);
      expect(cleanupIndex).toBeGreaterThanOrEqual(0);
      const releaseUrl = timers.mock.calls[cleanupIndex][0];
      expect(releaseUrl).toBeTypeOf("function");
      releaseUrl();
      expect(revokeObjectURL).toHaveBeenCalledWith("blob:server-handoff");
    } finally {
      timers.mock.calls.forEach((call, index) => { if (call[1] === 60_000) window.clearTimeout(timers.mock.results[index].value); });
      if (createDescriptor) Object.defineProperty(URL, "createObjectURL", createDescriptor); else Reflect.deleteProperty(URL, "createObjectURL");
      if (revokeDescriptor) Object.defineProperty(URL, "revokeObjectURL", revokeDescriptor); else Reflect.deleteProperty(URL, "revokeObjectURL");
    }
  });

  it("shows download failures inline and leaves the accepted handoff available for retry", async () => {
    vi.spyOn(api, "downloadHandoff").mockRejectedValue(new ApiError("Order handoff is temporarily unavailable.", 503));
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    render(<QuoteOutcomePanel draft={order({ status: "quote-created", quote_id: "Q1", customer_status: "accepted" })} role="seller" onChanged={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Download order handoff" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Order handoff is temporarily unavailable.");
    expect(screen.getByRole("button", { name: "Download order handoff" })).toBeEnabled();
    expect(screen.getByText("Accepted", { exact: true })).toBeInTheDocument();
    expect(click).not.toHaveBeenCalled();
  });

  it("offers VP view only when returned by the server", async () => {
    const user = userEvent.setup();
    const onRoleChange = vi.fn();
    const props = { accounts: [ACCOUNT], accountId: "river", user: { username: "Alex" }, role: "seller" as const, dark: false, onAccountChange: vi.fn(), onRoleChange, onOpenAdmin: vi.fn(), onNewQuote: vi.fn(), onHistory: vi.fn(), onToggleTheme: vi.fn() };
    const { unmount } = render(<TooltipProvider><WorkspaceHeader {...props} allowedRoles={["seller"]} /></TooltipProvider>);
    await user.click(screen.getByRole("button", { name: "User menu for Alex, Seller role" }));
    expect(screen.queryByRole("menuitemradio", { name: "Regional VP" })).not.toBeInTheDocument();
    unmount();
    render(<TooltipProvider><WorkspaceHeader {...props} allowedRoles={["seller", "manager", "vp"]} /></TooltipProvider>);
    await user.click(screen.getByRole("button", { name: "User menu for Alex, Seller role" }));
    await user.click(screen.getByRole("menuitemradio", { name: "Regional VP" }));
    expect(onRoleChange).toHaveBeenCalledWith("vp");
  });
});

it("preserves structured API error messages and duplicate account identity", async () => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ detail: { code: "duplicate_account", message: "Riverfront already exists.", account_id: "river" } }), { status: 409 }));
  await expect(fetchJson("/api/accounts", { method: "POST" })).rejects.toMatchObject({ message: "Riverfront already exists.", status: 409, code: "duplicate_account", relatedAccountId: "river" });
});
