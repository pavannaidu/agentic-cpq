import { Alert, AlertDescription, AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle, Button, Label, Select, SelectContent, SelectItem, SelectTrigger, SelectValue, Spinner } from "@databricks/appkit-ui/react";
import { useEffect, useState } from "react";
import { ApiError, api } from "../api";
import type { Account, AccountWrite, ViewRole } from "../types";
import { SalesDetailsSheet, SalesField, salesError } from "./SalesForms";

interface AccountDetailsDialogProps {
  open: boolean; account: Account | null; accounts: Account[]; role: ViewRole;
  onOpenChange: (open: boolean) => void; onSaved: (account: Account, created: boolean) => void;
  onUseExisting?: (accountId: string) => void;
}

const emptyFields = { account_name: "", city: "", state: "", region: "", industry: "", relationship_status: "prospect", segment: "mid-market", primary_contact_name: "", primary_contact_email: "", primary_contact_phone: "", billing_address: "", shipping_address: "", site_name: "" };
type Fields = typeof emptyFields;

export function AccountDetailsDialog({ open, account, accounts, role, onOpenChange, onSaved, onUseExisting }: AccountDetailsDialogProps) {
  const [fields, setFields] = useState<Fields>(emptyFields);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [duplicateId, setDuplicateId] = useState<string | null>(null);
  const [archiveOpen, setArchiveOpen] = useState(false);
  const canSetSegment = role === "manager" || role === "vp";

  useEffect(() => {
    if (!open) return;
    const next = { ...emptyFields };
    if (account) for (const key of Object.keys(next) as (keyof Fields)[]) {
      const value = key === "account_name" ? account.name : account[key];
      if (typeof value === "string" && value) next[key] = value;
    }
    setFields(next); setError(""); setDuplicateId(null); setArchiveOpen(false);
  }, [open, account?.account_id]);

  const update = (key: keyof Fields) => (value: string) => { setFields((current) => ({ ...current, [key]: value })); setError(""); setDuplicateId(null); };
  const save = async (archive = false) => {
    if (saving) return;
    if (!fields.account_name.trim()) { setError("Enter an account name."); return; }
    const duplicate = accounts.find((candidate) => candidate.account_id !== account?.account_id && candidate.name.trim().toLocaleLowerCase() === fields.account_name.trim().toLocaleLowerCase());
    if (!archive && duplicate) { setError("An account with this name already exists."); setDuplicateId(duplicate.account_id); return; }
    setSaving(true); setError("");
    try {
      const { segment, ...editable } = fields;
      const payload: AccountWrite = { ...editable, account_name: fields.account_name.trim(), ...(canSetSegment ? { segment } : {}) };
      const saved = account
        ? await api.updateAccount(account.account_id, { ...payload, expected_version: account.version ?? 0, ...(archive ? { archived: true } : {}) })
        : await api.createAccount(payload);
      onSaved(saved, !account); onOpenChange(false);
    } catch (cause) {
      setError(salesError(cause, "The account could not be saved."));
      if (cause instanceof ApiError && cause.relatedAccountId) setDuplicateId(cause.relatedAccountId);
    } finally { setSaving(false); setArchiveOpen(false); }
  };

  return <>
    <SalesDetailsSheet open={open} onOpenChange={(value) => { if (!saving) onOpenChange(value); }} title={account ? "Account details" : "New account"} description={account ? "Maintain the customer details used by your sales team." : "Add a prospect and start a quote with governed account pricing."} footer={<>
      {account && !account.archived && <Button type="button" variant="ghost" className="sales-archive" disabled={saving} onClick={() => setArchiveOpen(true)}>Archive account</Button>}
      <Button type="button" variant="outline" disabled={saving} onClick={() => onOpenChange(false)}>Cancel</Button>
      <Button type="submit" form="account-details-form" disabled={saving}>{saving && <Spinner aria-hidden="true" />}{saving ? "Saving…" : account ? "Save account" : "Create account"}</Button>
    </>}>
      <form id="account-details-form" className="sales-form" onSubmit={(event) => { event.preventDefault(); void save(); }}>
        {error && <Alert variant="destructive"><AlertDescription>{error}{duplicateId && onUseExisting && <Button type="button" variant="link" onClick={() => { onOpenChange(false); onUseExisting(duplicateId); }}>Open existing account</Button>}</AlertDescription></Alert>}
        <fieldset disabled={saving}><legend>Account</legend><div className="sales-fields">
          <SalesField id="account-name" label="Account name" value={fields.account_name} onChange={update("account_name")} required />
          <div className="sales-field"><Label htmlFor="account-relationship">Relationship</Label><Select value={fields.relationship_status} onValueChange={update("relationship_status")}><SelectTrigger id="account-relationship"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="prospect">Prospect</SelectItem><SelectItem value="customer">Customer</SelectItem></SelectContent></Select></div>
          <SalesField id="account-industry" label="Industry / specialty" value={fields.industry} onChange={update("industry")} />
          {canSetSegment ? <div className="sales-field"><Label htmlFor="account-segment">Pricing segment</Label><Select value={fields.segment} onValueChange={update("segment")}><SelectTrigger id="account-segment"><SelectValue /></SelectTrigger><SelectContent>{["growth", "mid-market", "enterprise"].map((value) => <SelectItem key={value} value={value}>{value === "mid-market" ? "Mid-market" : value === "enterprise" ? "Enterprise" : "Growth"}</SelectItem>)}</SelectContent></Select></div> : <SalesField id="account-segment" label="Pricing segment" value={fields.segment} onChange={() => {}} disabled hint="Assigned by pricing policy." />}
          <SalesField id="account-city" label="City" value={fields.city} onChange={update("city")} />
          <SalesField id="account-state" label="State" value={fields.state} onChange={update("state")} maxLength={80} />
          <SalesField id="account-region" label="Region" value={fields.region} onChange={update("region")} />
        </div></fieldset>
        <fieldset disabled={saving}><legend>Primary contact</legend><div className="sales-fields">
          <SalesField id="account-contact-name" label="Contact name" value={fields.primary_contact_name} onChange={update("primary_contact_name")} />
          <SalesField id="account-contact-email" label="Email" type="email" value={fields.primary_contact_email} onChange={update("primary_contact_email")} />
          <SalesField id="account-contact-phone" label="Phone" type="tel" value={fields.primary_contact_phone} onChange={update("primary_contact_phone")} />
        </div></fieldset>
        <fieldset disabled={saving}><legend>Billing and delivery</legend><div className="sales-fields">
          <SalesField id="account-site" label="Delivery site" value={fields.site_name} onChange={update("site_name")} />
          <SalesField id="account-billing" label="Billing address" value={fields.billing_address} onChange={update("billing_address")} multiline maxLength={2000} />
          <SalesField id="account-shipping" label="Shipping address" value={fields.shipping_address} onChange={update("shipping_address")} multiline maxLength={2000} />
        </div></fieldset>
      </form>
    </SalesDetailsSheet>
    <AlertDialog open={archiveOpen} onOpenChange={setArchiveOpen}><AlertDialogContent><AlertDialogHeader><AlertDialogTitle>Archive {account?.name}?</AlertDialogTitle><AlertDialogDescription>This account will leave the active account list. Its saved quotes and documents are retained.</AlertDialogDescription></AlertDialogHeader><AlertDialogFooter><AlertDialogCancel disabled={saving}>Keep account</AlertDialogCancel><AlertDialogAction disabled={saving} onClick={(event) => { event.preventDefault(); void save(true); }}>{saving ? "Archiving…" : "Archive account"}</AlertDialogAction></AlertDialogFooter></AlertDialogContent></AlertDialog>
  </>;
}
