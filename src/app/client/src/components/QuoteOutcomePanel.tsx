import { Alert, AlertDescription, Badge, Button, Input, Label, Select, SelectContent, SelectItem, SelectTrigger, SelectValue, Spinner } from "@databricks/appkit-ui/react";
import { Download } from "lucide-react";
import { useEffect, useState } from "react";
import { ApiError, api } from "../api";
import type { CustomerStatus, DraftOrder, ViewRole } from "../types";
import { salesError } from "./SalesForms";

export function customerStatusLabel(status?: CustomerStatus): string {
  return status === "sent" ? "Sent" : status === "accepted" ? "Accepted" : status === "declined" ? "Declined" : "Not sent";
}

export function QuoteOutcomePanel({ draft, role, onChanged, disabled }: { draft: DraftOrder; role: ViewRole; onChanged: (draft: DraftOrder) => void; disabled?: boolean }) {
  const [editing, setEditing] = useState(false);
  const [status, setStatus] = useState<Exclude<CustomerStatus, "not_sent">>("sent");
  const [poReference, setPoReference] = useState("");
  const [working, setWorking] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => { setError(""); }, [draft.draft_order_id]);
  useEffect(() => { setStatus(draft.customer_status && draft.customer_status !== "not_sent" ? draft.customer_status : "sent"); setPoReference(draft.po_reference ?? ""); setEditing(false); }, [draft.draft_order_id, draft.customer_status, draft.po_reference]);
  const save = async () => {
    if (working || downloading || disabled) return;
    setWorking(true); setError("");
    try { onChanged(await api.updateCustomerStatus(draft.draft_order_id, status, poReference.trim(), draft.version ?? 0, role)); setEditing(false); }
    catch (cause) {
      if (cause instanceof ApiError && cause.status === 409) {
        try { onChanged(await api.getDraft(draft.draft_order_id, role)); } catch { /* Keep errors visible if refreshing also fails. */ }
      }
      setError(salesError(cause, "Customer status could not be updated."));
    } finally { setWorking(false); }
  };
  const downloadHandoff = async () => {
    if (working || downloading || disabled || draft.customer_status !== "accepted") return;
    setDownloading(true); setError("");
    try {
      const handoff = await api.downloadHandoff(draft.draft_order_id);
      const url = URL.createObjectURL(handoff.blob);
      const link = document.createElement("a");
      try {
        link.href = url;
        link.download = handoff.filename;
        document.body.append(link);
        link.click();
      } finally {
        link.remove();
        window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
      }
    } catch (cause) {
      setError(salesError(cause, "The order handoff could not be downloaded."));
    } finally { setDownloading(false); }
  };
  return <section className="sales-outcome" aria-label="Customer response">
    <div className="sales-approval-heading"><div><strong>Customer response</strong><p>Record the customer decision after sharing the quote.</p></div><Badge variant="outline">{customerStatusLabel(draft.customer_status)}</Badge></div>
    {draft.po_reference && <p className="sales-request-note">Customer PO: {draft.po_reference}</p>}
    {error && <Alert variant="destructive"><AlertDescription>{error}</AlertDescription></Alert>}
    <div className="sales-inline-actions">
      {!editing && <Button type="button" variant="outline" size="sm" disabled={disabled || working || downloading} onClick={() => setEditing(true)}>{draft.customer_status && draft.customer_status !== "not_sent" ? "Update customer status" : "Record customer status"}</Button>}
      {draft.customer_status === "accepted" && <Button type="button" variant="outline" size="sm" disabled={disabled || working || downloading} aria-busy={downloading} onClick={() => void downloadHandoff()}>{downloading ? <Spinner aria-hidden="true" /> : <Download aria-hidden="true" />}Download order handoff</Button>}
    </div>
    {editing && <form className="sales-outcome-form" onSubmit={(event) => { event.preventDefault(); void save(); }}>
      <div className="sales-fields"><div className="sales-field"><Label htmlFor="customer-status">Customer status</Label><Select value={status} onValueChange={(value) => setStatus(value as Exclude<CustomerStatus, "not_sent">)} disabled={working || downloading || disabled}><SelectTrigger id="customer-status"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="sent">Sent</SelectItem><SelectItem value="accepted">Accepted</SelectItem><SelectItem value="declined">Declined</SelectItem></SelectContent></Select></div>
        <div className="sales-field"><Label htmlFor="customer-po">Customer PO reference</Label><Input id="customer-po" value={poReference} onChange={(event) => setPoReference(event.target.value)} disabled={working || downloading || disabled} maxLength={200} /></div></div>
      <p className="sales-hint">This records the decision in your workspace. No email is sent and no order is placed.</p>
      <div className="sales-inline-actions"><Button type="submit" size="sm" disabled={working || downloading || disabled}>{working && <Spinner aria-hidden="true" />}{working ? "Saving…" : "Save customer status"}</Button><Button type="button" size="sm" variant="ghost" disabled={working || downloading} onClick={() => setEditing(false)}>Cancel</Button></div>
    </form>}
  </section>;
}
