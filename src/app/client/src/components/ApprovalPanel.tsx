import { Alert, AlertDescription, Badge, Button, Label, Spinner, Textarea } from "@databricks/appkit-ui/react";
import { useEffect, useId, useState } from "react";
import { ApiError, api } from "../api";
import type { ApprovalDecision, ApprovalRequestItem, DraftOrder, ViewRole } from "../types";
import { salesError } from "./SalesForms";

const labels: Record<string, string> = { not_required: "No approval needed", not_requested: "Approval required", pending: "Approval pending", approved: "Approved", rejected: "Approval rejected", changes_requested: "Changes requested", stale: "Approval needs renewal" };
export function approvalLabel(status?: string): string { return labels[status || ""] || "Approval required"; }

export function ApprovalPanel({ draft, role, onChanged, request, disabled, onFeedback }: {
  draft: DraftOrder; role: ViewRole; onChanged: (draft: DraftOrder) => void; request?: ApprovalRequestItem; disabled?: boolean; onFeedback?: (message: string) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const [note, setNote] = useState("");
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const noteId = useId();
  const approval = draft.approval;
  const status = approval?.status ?? request?.status ?? "not_required";
  const requiredRole = approval?.required_role ?? request?.required_role;
  const requestId = approval?.request_id ?? request?.request_id;
  const canDecide = status === "pending" && Boolean(approval?.can_decide ?? request?.can_decide) && role === requiredRole;
  const canRequest = Boolean(approval?.can_request) && status !== "approved" && draft.status !== "quote-created";
  const canStartReview = canRequest && role === requiredRole;
  const reviewing = canDecide || expanded && canStartReview;
  const requiredRoleName = requiredRole === "vp" ? "Regional VP" : "Manager";
  const requestAction = `Request ${requiredRole === "vp" ? "VP" : "manager"} approval${status === "stale" ? " again" : ""}`;
  const readNote = approval?.request_note || approval?.note || request?.note;
  const showRequestNote = Boolean(readNote?.trim() && readNote.trim() !== approval?.decision_note?.trim());
  useEffect(() => { setError(""); setExpanded(false); setNote(""); }, [draft.draft_order_id, role]);
  useEffect(() => {
    setExpanded(false);
    if (["approved", "rejected", "changes_requested", "not_required"].includes(status)) setNote("");
  }, [status, requestId]);
  if (status === "not_required" && !request) return null;

  const perform = async (decision?: ApprovalDecision) => {
    if (working || disabled) return;
    const startReview = Boolean(decision && !canDecide && canStartReview);
    if (decision ? !canDecide && !startReview : !canRequest) return;
    const submittedNote = note.trim();
    if ((!decision || startReview) && !submittedNote) { setError("Add a short business justification."); return; }
    if (decision && decision !== "approved" && !submittedNote) { setError("Add a comment explaining the decision."); return; }
    if (decision && !startReview && !requestId) return;
    let createdRequest = false;
    setWorking(true); setError("");
    try {
      let decisionRequestId = requestId;
      let decisionVersion = draft.version ?? request?.draft_version ?? 0;
      if (!decision || startReview) {
        // A reviewer starting here uses the same audited request as a seller-submitted review.
        const pending = await api.requestApproval(draft.draft_order_id, submittedNote, draft.version ?? 0, role);
        onChanged(pending);
        if (!decision) { setExpanded(false); setNote(""); return; }
        createdRequest = true;
        const currentApproval = pending.approval;
        if (currentApproval?.status === "not_required") { setExpanded(false); setNote(""); return; }
        if (currentApproval?.status !== "pending" || !currentApproval.can_decide || currentApproval.required_role !== role || !currentApproval.request_id) {
          throw new Error("The quote's approval requirements changed. Review the updated quote before deciding.");
        }
        decisionRequestId = currentApproval.request_id;
        decisionVersion = pending.version ?? 0;
      }
      if (!decisionRequestId || !decision) return;
      const updated = await api.decideApproval(decisionRequestId, decision, submittedNote, decisionVersion, role === "vp" ? "vp" : "manager");
      onChanged(updated); setExpanded(false); setNote("");
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 409) {
        try { onChanged(await api.getDraft(draft.draft_order_id, role)); } catch { /* Preserve the previous snapshot when refresh is unavailable. */ }
        const message = `${salesError(cause, "This quote changed.")} The quote has been refreshed. Review it before trying again.`;
        setError(message); onFeedback?.(message);
      } else { const message = `${createdRequest ? "The approval request was created. " : ""}${salesError(cause, "The approval action could not be completed.")}`; setError(message); onFeedback?.(message); }
    } finally { setWorking(false); }
  };

  return <section className={`sales-approval sales-approval-${status}`} aria-label="Quote approval">
    <div className="sales-approval-heading">
      <div><strong>{canDecide ? "Review approval" : approvalLabel(status)}</strong>{requiredRole && <p>{status === "approved" ? `${requiredRoleName} approval recorded for this quote.` : canDecide || canStartReview ? `Review this quote as ${requiredRoleName} and record your decision.` : status === "pending" ? `Waiting for a ${requiredRoleName} decision.` : `${requiredRoleName} approval required for this quote.`}</p>}</div>
      <div className="sales-approval-actions">
        {requiredRole && <Badge variant="outline">{requiredRole === "vp" ? "VP" : "Manager"}</Badge>}
        {canRequest && !expanded && <Button type="button" variant="outline" size="sm" disabled={disabled || working} onClick={() => setExpanded(true)}>{canStartReview ? "Review & approve" : requestAction}</Button>}
      </div>
    </div>
    {showRequestNote && <p className="sales-request-note"><strong>Request:</strong> {readNote}</p>}
    {approval?.requested_by && status === "pending" && <p className="sales-hint">Requested by {approval.requested_by}</p>}
    {approval?.decision_note && <p className="sales-request-note"><strong>{status === "stale" ? "Previous decision:" : "Decision:"}</strong> {approval.decision_note}</p>}
    {approval?.decided_by && status !== "pending" && <p className="sales-hint">{status === "stale" ? "Previous decision by" : "Decision by"} {approval.decided_by}</p>}
    {error && <Alert variant="destructive"><AlertDescription>{error}</AlertDescription></Alert>}
    {(expanded || canDecide) && <form className="sales-approval-form" onSubmit={(event) => { event.preventDefault(); void perform(reviewing ? "approved" : undefined); }}>
      <Label htmlFor={noteId}>{canDecide ? "Decision comment" : "Business justification"}</Label>
      <Textarea id={noteId} value={note} onChange={(event) => setNote(event.target.value)} maxLength={2000} rows={3} disabled={working || disabled} placeholder={canDecide ? "Explain any conditions or requested changes…" : "Explain the business reason for this quote…"} />
      <div className="sales-inline-actions">
        {reviewing ? <>
          <Button type="submit" size="sm" disabled={working || disabled}>{working && <Spinner aria-hidden="true" />}Approve</Button>
          {canDecide ? <>
            <Button type="button" variant="outline" size="sm" disabled={working || disabled} onClick={() => void perform("changes_requested")}>Request changes</Button>
            <Button type="button" variant="outline" size="sm" disabled={working || disabled} onClick={() => void perform("rejected")}>Reject</Button>
          </> : <Button type="button" variant="ghost" size="sm" disabled={working} onClick={() => setExpanded(false)}>Cancel</Button>}
        </> : <>
          <Button type="submit" size="sm" disabled={working || disabled}>{working && <Spinner aria-hidden="true" />}{working ? "Submitting…" : "Submit approval request"}</Button>
          <Button type="button" variant="ghost" size="sm" disabled={working} onClick={() => setExpanded(false)}>Cancel</Button>
        </>}
      </div>
    </form>}
  </section>;
}
