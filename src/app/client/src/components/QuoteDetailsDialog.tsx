import { Alert, AlertDescription, Button, Spinner } from "@databricks/appkit-ui/react";
import { useEffect, useState } from "react";
import { ApiError, api } from "../api";
import type { DraftOrder, QuoteDetails, ViewRole } from "../types";
import { SalesDetailsSheet, SalesField, salesError } from "./SalesForms";

export const EMPTY_QUOTE_DETAILS: QuoteDetails = { quote_name: "", project_reference: "", customer_reference: "", contact_name: "", contact_email: "", contact_phone: "", bill_to: "", ship_to: "", valid_until: "", requested_delivery: "", payment_terms: "", notes: "" };

export function QuoteDetailsDialog({ open, draft, role, onOpenChange, onSaved }: {
  open: boolean; draft: DraftOrder | null; role: ViewRole; onOpenChange: (open: boolean) => void; onSaved: (order: DraftOrder) => void;
}) {
  const [details, setDetails] = useState<QuoteDetails>(EMPTY_QUOTE_DETAILS);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const readOnly = draft?.status === "quote-created";
  const changed = (Object.keys(EMPTY_QUOTE_DETAILS) as (keyof QuoteDetails)[])
    .some((key) => details[key] !== (draft?.quote_details?.[key] ?? ""));
  useEffect(() => { if (open) { setDetails({ ...EMPTY_QUOTE_DETAILS, ...draft?.quote_details }); setError(""); } }, [open, draft?.draft_order_id]);
  const update = (key: keyof QuoteDetails) => (value: string) => setDetails((current) => ({ ...current, [key]: value }));
  const save = async () => {
    if (!draft || saving || readOnly || !changed) return;
    setSaving(true); setError("");
    try { onSaved(await api.updateQuoteDetails(draft.draft_order_id, details, draft.version ?? 0, role)); onOpenChange(false); }
    catch (cause) {
      if (cause instanceof ApiError && cause.status === 409) {
        try { onSaved(await api.getDraft(draft.draft_order_id, role)); } catch { /* Keep the form available for a retry. */ }
        setError(`${salesError(cause, "This quote changed.")} Your entries are retained. Review them and save again.`);
      } else setError(salesError(cause, "Quote details could not be saved."));
    } finally { setSaving(false); }
  };
  return <SalesDetailsSheet open={open} onOpenChange={(value) => { if (!saving) onOpenChange(value); }} title="Quote details" description={readOnly ? "Details are preserved with this generated quote. Create a new version to change them." : "Set the customer, references and commercial terms for this quote."} footer={<>
    <Button type="button" variant="outline" disabled={saving} onClick={() => onOpenChange(false)}>{readOnly ? "Close" : "Cancel"}</Button>
    {!readOnly && <Button type="submit" form="quote-details-form" disabled={saving || !draft || !changed}>{saving && <Spinner aria-hidden="true" />}{saving ? "Saving…" : "Save details"}</Button>}
  </>}>
    <form id="quote-details-form" className="sales-form" onSubmit={(event) => { event.preventDefault(); void save(); }}>
      {error && <Alert variant="destructive"><AlertDescription>{error}</AlertDescription></Alert>}
      <fieldset disabled={saving || readOnly}><legend>Quote and project</legend><div className="sales-fields">
        <SalesField id="quote-name" label="Quote name" value={details.quote_name} onChange={update("quote_name")} />
        <SalesField id="quote-project" label="Project reference" value={details.project_reference} onChange={update("project_reference")} />
        <SalesField id="quote-customer-ref" label="Customer reference" value={details.customer_reference} onChange={update("customer_reference")} />
      </div></fieldset>
      <fieldset disabled={saving || readOnly}><legend>Customer contact</legend><div className="sales-fields">
        <SalesField id="quote-contact-name" label="Contact name" value={details.contact_name} onChange={update("contact_name")} />
        <SalesField id="quote-contact-email" label="Email" type="email" value={details.contact_email} onChange={update("contact_email")} />
        <SalesField id="quote-contact-phone" label="Phone" type="tel" value={details.contact_phone} onChange={update("contact_phone")} />
        <SalesField id="quote-bill-to" label="Bill to" value={details.bill_to} onChange={update("bill_to")} multiline maxLength={2000} />
        <SalesField id="quote-ship-to" label="Ship to" value={details.ship_to} onChange={update("ship_to")} multiline maxLength={2000} />
      </div></fieldset>
      <fieldset disabled={saving || readOnly}><legend>Commercial details</legend><div className="sales-fields">
        <SalesField id="quote-valid-until" label="Valid until" type="date" value={details.valid_until} onChange={update("valid_until")} />
        <SalesField id="quote-delivery" label="Requested delivery" type="date" value={details.requested_delivery} onChange={update("requested_delivery")} />
        <SalesField id="quote-payment" label="Payment terms" value={details.payment_terms} onChange={update("payment_terms")} maxLength={500} />
        <SalesField id="quote-notes" label="Customer notes" value={details.notes} onChange={update("notes")} multiline maxLength={4000} hint="Included in the customer quote." />
      </div></fieldset>
    </form>
  </SalesDetailsSheet>;
}
