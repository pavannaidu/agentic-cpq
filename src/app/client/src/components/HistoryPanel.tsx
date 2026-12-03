import {
  Alert,
  AlertDescription,
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
  AlertTitle,
  Badge,
  Button,
  Drawer,
  DrawerClose,
  DrawerContent,
  DrawerDescription,
  DrawerHeader,
  DrawerTitle,
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
  Item,
  ItemActions,
  ItemContent,
  ItemDescription,
  ItemFooter,
  ItemGroup,
  ItemTitle,
  Input,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  ScrollArea,
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
  Skeleton,
} from "@databricks/appkit-ui/react";
import { ArrowRight, Download, Eye, FileClock, LockKeyhole, RotateCcw, Trash2, TriangleAlert, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, quotePdfUrl } from "../api";
import { currency, historyDiff, sanitizeDraftForRole } from "../domain";
import type { Account, ApprovalRequestItem, DraftOrder, HistoryItem, QuoteDiff, ViewRole } from "../types";
import { ApprovalPanel, approvalLabel } from "./ApprovalPanel";
import { customerStatusLabel } from "./QuoteOutcomePanel";

interface HistoryPanelProps {
  open: boolean;
  compact: boolean;
  account: Account | null;
  currentDraft: DraftOrder | null;
  role: ViewRole;
  onOpenChange: (open: boolean) => void;
  onLoadDraft: (draft: DraftOrder) => Promise<void>;
  onDraftUpdated?: (draft: DraftOrder) => void;
}

export function HistoryPanel({ open, compact, account, currentDraft, role, onOpenChange, onLoadDraft, onDraftUpdated }: HistoryPanelProps) {
  const [items, setItems] = useState<HistoryItem[]>([]);
  const [selected, setSelected] = useState<DraftOrder | null>(null);
  const [loading, setLoading] = useState(false);
  const [selectedLoadingId, setSelectedLoadingId] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [workingId, setWorkingId] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");
  const [mode, setMode] = useState("quotes");
  const [requests, setRequests] = useState<ApprovalRequestItem[]>([]);
  const [selectedRequest, setSelectedRequest] = useState<ApprovalRequestItem | undefined>();
  const loadRef = useRef(0);
  const canReview = role === "manager" || role === "vp";

  const loadHistory = useCallback(async () => {
    if (!account) return;
    const loadId = ++loadRef.current;
    setLoading(true);
    setError("");
    try {
      const result = await api.history(account.account_id, role, { q: query, ...(statusFilter !== "all" ? { status: statusFilter } : {}) });
      if (loadId === loadRef.current) setItems(result.items);
    } catch (cause) {
      if (loadId === loadRef.current) setError(publicError(cause, "History could not be loaded."));
    } finally {
      if (loadId === loadRef.current) setLoading(false);
    }
  }, [account, role, query, statusFilter]);

  const loadRequests = useCallback(async () => {
    if (!canReview) return;
    const loadId = ++loadRef.current;
    setLoading(true); setError("");
    try { const response = await api.approvalRequests(role); if (loadId === loadRef.current) setRequests(response.items); }
    catch (cause) { if (loadId === loadRef.current) setError(publicError(cause, "Approval requests could not be loaded.")); }
    finally { if (loadId === loadRef.current) setLoading(false); }
  }, [canReview, role]);

  useEffect(() => {
    if (!open) {
      loadRef.current += 1;
      setSelected(null);
      return;
    }
    if (mode === "approvals" && canReview) void loadRequests();
    else void loadHistory();
  }, [loadHistory, loadRequests, mode, canReview, open]);

  useEffect(() => { setSelected(null); setSelectedRequest(undefined); }, [mode, role, account?.account_id]);
  useEffect(() => { if (!canReview) setMode("quotes"); }, [canReview]);

  const inspect = async (item: HistoryItem) => {
    if (selected?.draft_order_id === item.draft_order_id) {
      setSelected(null);
      return;
    }
    setSelected(null);
    setSelectedRequest(undefined);
    setSelectedLoadingId(item.draft_order_id);
    setError("");
    try {
      const draft = await api.getDraft(item.draft_order_id, role);
      setSelected(sanitizeDraftForRole(draft, role));
    } catch (cause) {
      setError(publicError(cause, "That saved quote could not be opened."));
    } finally {
      setSelectedLoadingId(null);
    }
  };

  const inspectRequest = async (request: ApprovalRequestItem) => {
    setSelected(null); setSelectedRequest(request); setSelectedLoadingId(request.draft_order_id); setError("");
    try { setSelected(sanitizeDraftForRole(await api.getDraft(request.draft_order_id, role), role)); }
    catch (cause) { setError(publicError(cause, "The requested quote could not be opened.")); }
    finally { setSelectedLoadingId(null); }
  };

  const updateSelected = (updated: DraftOrder) => {
    const safe = sanitizeDraftForRole(updated, role);
    setSelected(safe);
    if (currentDraft?.draft_order_id === safe.draft_order_id) onDraftUpdated?.(safe);
    if (mode === "approvals") void loadRequests(); else void loadHistory();
  };

  const loadSelected = async () => {
    if (!selected) return;
    setWorkingId(selected.draft_order_id);
    try {
      await onLoadDraft(selected);
      onOpenChange(false);
    } finally {
      setWorkingId(null);
    }
  };

  const remove = async (item: HistoryItem) => {
    setWorkingId(item.draft_order_id);
    setError("");
    try {
      await api.deleteDraft(item.draft_order_id);
      if (selected?.draft_order_id === item.draft_order_id) setSelected(null);
      await loadHistory();
    } catch (cause) {
      setError(publicError(cause, "The saved quote could not be deleted."));
    } finally {
      setWorkingId(null);
    }
  };

  const diff = selected && currentDraft ? historyDiff(currentDraft.line_items, selected.line_items) : null;
  const description = mode === "approvals" && canReview
    ? "Pending approvals · All accounts"
    : account?.name || "Current account";
  const content = <div className="history-workflow">
    <div className="history-tools">
      {canReview && <div className="history-mode" role="group" aria-label="History view"><Button type="button" size="sm" variant={mode === "quotes" ? "secondary" : "ghost"} aria-pressed={mode === "quotes"} onClick={() => setMode("quotes")}>Quotes</Button><Button type="button" size="sm" variant={mode === "approvals" ? "secondary" : "ghost"} aria-pressed={mode === "approvals"} onClick={() => setMode("approvals")}>Pending approvals</Button></div>}
      {mode === "quotes" && <div className="history-filters"><Input aria-label="Search quote history" placeholder="Search names or references…" value={query} onChange={(event) => setQuery(event.target.value)} /><Select value={statusFilter} onValueChange={setStatusFilter}><SelectTrigger aria-label="Filter quote status"><SelectValue /></SelectTrigger><SelectContent>{[["all", "All statuses"], ["draft", "Draft"], ["saved", "Saved"], ["quote-created", "Generated"], ["sent", "Sent"], ["accepted", "Accepted"], ["declined", "Declined"]].map(([value, label]) => <SelectItem value={value} key={value}>{label}</SelectItem>)}</SelectContent></Select></div>}
    </div>
    {mode === "approvals" ? <ScrollArea className="history-scroll"><div className="history-content">
      {error && <Alert variant="destructive"><AlertDescription>{error}</AlertDescription></Alert>}
      {loading ? <div className="history-skeleton"><Skeleton /><Skeleton /></div> : requests.length === 0 ? <Empty><EmptyHeader><EmptyMedia variant="icon"><FileClock aria-hidden="true" /></EmptyMedia><EmptyTitle>No pending approvals</EmptyTitle><EmptyDescription>New requests for your authorized approval role will appear here.</EmptyDescription></EmptyHeader></Empty> : <ItemGroup className="history-list">{requests.map((request) => <Item key={request.request_id} variant={selectedRequest?.request_id === request.request_id ? "muted" : "outline"}>
        <ItemContent><ItemTitle><button type="button" disabled={selectedLoadingId != null} aria-expanded={selectedRequest?.request_id === request.request_id} onClick={() => void inspectRequest(request)}>{request.quote_name || `${request.account_name} quote`}</button></ItemTitle><ItemDescription>{request.account_name} · {currency.format(request.total)} · {request.required_role === "vp" ? "VP" : "Manager"}</ItemDescription></ItemContent>
        {selectedRequest?.request_id === request.request_id && <ItemFooter className="history-inline-preview">{selectedLoadingId ? <Skeleton className="history-preview-skeleton" /> : selected && <div className="history-approval-preview">
          <p className="sales-request-note"><strong>Requested by:</strong> {request.requested_by}</p>
          <Button type="button" size="sm" variant="outline" onClick={() => void loadSelected()}>Open quote</Button>
          <ApprovalPanel draft={selected} role={role} request={request} onChanged={updateSelected} onFeedback={setError} />
        </div>}</ItemFooter>}
      </Item>)}</ItemGroup>}
    </div></ScrollArea> : <HistoryContent
      items={items}
      selected={selected}
      diff={diff}
      loading={loading}
      selectedLoadingId={selectedLoadingId}
      workingId={workingId}
      currentDraftId={currentDraft?.draft_order_id}
      role={role}
      error={error}
      onInspect={inspect}
      onLoadSelected={loadSelected}
      onRemove={remove}
      onUpdated={updateSelected}
      filtered={Boolean(query.trim()) || statusFilter !== "all"}
    />}
  </div>;

  if (compact) {
    return (
      <Drawer open={open} onOpenChange={onOpenChange} direction="bottom">
        <DrawerContent className="history-drawer">
          <DrawerHeader style={{ display: "grid", gridTemplateColumns: "minmax(0, 1fr) max-content", textAlign: "left" }}>
            <div>
              <DrawerTitle>History</DrawerTitle>
              <DrawerDescription>{description}</DrawerDescription>
            </div>
            <DrawerClose asChild>
              <Button type="button" variant="ghost" size="icon-sm" aria-label="Close history">
                <X aria-hidden="true" />
              </Button>
            </DrawerClose>
          </DrawerHeader>
          {content}
        </DrawerContent>
      </Drawer>
    );
  }
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent side="right" className="history-sheet">
        <SheetHeader>
          <SheetTitle>History</SheetTitle>
          <SheetDescription>{description}</SheetDescription>
        </SheetHeader>
        {content}
      </SheetContent>
    </Sheet>
  );
}

interface HistoryContentProps {
  items: HistoryItem[];
  selected: DraftOrder | null;
  diff: QuoteDiff | null;
  loading: boolean;
  selectedLoadingId: string | null;
  workingId: string | null;
  currentDraftId?: string;
  role: ViewRole;
  error: string;
  onInspect: (item: HistoryItem) => Promise<void>;
  onLoadSelected: () => Promise<void>;
  onRemove: (item: HistoryItem) => Promise<void>;
  onUpdated: (draft: DraftOrder) => void;
  filtered?: boolean;
}

function HistoryContent({ items, selected, diff, loading, selectedLoadingId, workingId, currentDraftId, role, error, onInspect, onLoadSelected, onRemove, onUpdated, filtered }: HistoryContentProps) {
  return (
    <ScrollArea className="history-scroll">
      <div className="history-content">
        {error && (
          <Alert variant="destructive">
            <TriangleAlert aria-hidden="true" />
            <AlertTitle>History unavailable</AlertTitle>
            <AlertDescription>{error}</AlertDescription>
          </Alert>
        )}

        {loading ? (
          <div className="history-skeleton">
            {[0, 1, 2].map((item) => <Skeleton key={item} />)}
          </div>
        ) : items.length === 0 ? (
          <Empty className="panel-empty">
            <EmptyHeader>
              <EmptyMedia variant="icon"><FileClock aria-hidden="true" /></EmptyMedia>
              <EmptyTitle>{filtered ? "No matching quotes" : "No saved quotes yet"}</EmptyTitle>
              <EmptyDescription>{filtered ? "Try another name, reference or status." : "Save a draft and it will appear here."}</EmptyDescription>
            </EmptyHeader>
          </Empty>
        ) : (
          <ItemGroup className="history-list">
            {items.map((item) => {
              const selectedHere = selected?.draft_order_id === item.draft_order_id;
              const loadingHere = selectedLoadingId === item.draft_order_id;
              const expanded = selectedHere || loadingHere;
              const revision = item.revision_number ?? 1;
              const itemType = item.quote_id ? "Quote" : "Draft";
              const previewId = `history-preview-${item.draft_order_id}`;
              return (
              <Item key={item.draft_order_id} variant={expanded ? "muted" : "outline"}>
                <ItemContent>
                  <ItemTitle>
                    <button
                      type="button"
                      onClick={() => void onInspect(item)}
                      disabled={workingId != null || (selectedLoadingId != null && !loadingHere)}
                      aria-expanded={expanded}
                      aria-controls={previewId}
                    >
                      {item.quote_name || item.quote_details?.quote_name || `${itemType} · Rev ${revision}`}
                    </button>
                  </ItemTitle>
                  <ItemDescription>
                    {formatDate(item.updated_at)} · {currency.format(item.grand_total)}
                    {(item.quote_name || item.quote_details?.quote_name) && ` · Rev ${revision}`}
                    {item.customer_status && item.customer_status !== "not_sent" && ` · ${customerStatusLabel(item.customer_status)}`}
                    {(item.approval?.status || item.approval_status) && (item.approval?.status || item.approval_status) !== "not_required" && ` · ${approvalLabel(item.approval?.status || item.approval_status)}`}
                  </ItemDescription>
                </ItemContent>
                <ItemActions>
                  {item.draft_order_id === currentDraftId && <Badge variant="secondary">Current</Badge>}
                  {item.status === "quote-created" ? (
                    <span className="history-lock" title="Quotes cannot be deleted" aria-label="Quote cannot be deleted">
                      <LockKeyhole aria-hidden="true" />
                    </span>
                  ) : (
                    <AlertDialog>
                      <AlertDialogTrigger asChild>
                        <Button variant="ghost" size="icon-sm" disabled={workingId != null || item.draft_order_id === currentDraftId} aria-label={item.draft_order_id === currentDraftId ? "Current draft cannot be deleted" : `Delete revision ${revision}`}>
                          <Trash2 aria-hidden="true" />
                        </Button>
                      </AlertDialogTrigger>
                      <AlertDialogContent>
                        <AlertDialogHeader>
                          <AlertDialogTitle>Delete this saved draft?</AlertDialogTitle>
                          <AlertDialogDescription>This permanently deletes the saved draft.</AlertDialogDescription>
                        </AlertDialogHeader>
                        <AlertDialogFooter>
                          <AlertDialogCancel>Keep it</AlertDialogCancel>
                          <AlertDialogAction onClick={() => void onRemove(item)}>Delete saved draft</AlertDialogAction>
                        </AlertDialogFooter>
                      </AlertDialogContent>
                    </AlertDialog>
                  )}
                </ItemActions>
                {expanded && (
                  <ItemFooter
                    id={previewId}
                    className="history-inline-preview"
                    aria-busy={loadingHere || undefined}
                  >
                    {loadingHere ? (
                      <Skeleton className="history-preview-skeleton" />
                    ) : selectedHere && diff ? (
                      <HistoryPreview selected={selected} diff={diff} role={role} working={workingId != null} onLoad={onLoadSelected} onUpdated={onUpdated} />
                    ) : null}
                  </ItemFooter>
                )}
              </Item>
              );
            })}
          </ItemGroup>
        )}
      </div>
    </ScrollArea>
  );
}

function HistoryPreview({ selected, diff, role, working, onLoad, onUpdated }: { selected: DraftOrder; diff: QuoteDiff; role: ViewRole; working: boolean; onLoad: () => Promise<void>; onUpdated: (draft: DraftOrder) => void }) {
  const generated = selected.status === "quote-created";
  return (
    <section className="history-preview" aria-label="Selected quote comparison">
      {!generated && selected.approval && <ApprovalPanel draft={selected} role={role} onChanged={onUpdated} disabled={working} />}
      <div className="history-total-change">
        <div><span>Current</span><strong>{currency.format(diff.currentTotal)}</strong></div>
        <ArrowRight aria-hidden="true" />
        <div><span>Selected</span><strong>{currency.format(diff.proposedTotal)}</strong></div>
      </div>
      <div className="history-diff-grid">
        <span><strong>+{diff.added.length}</strong> added</span>
        <span><strong>−{diff.removed.length}</strong> removed</span>
        <span><strong>~{diff.changed.length}</strong> changed</span>
      </div>
      <div className="history-preview-actions">
        {generated && (
          <>
            <Button variant="outline" size="sm" asChild>
              <a href={quotePdfUrl(selected.draft_order_id, role)} target="_blank" rel="noreferrer">
                <Eye aria-hidden="true" /> View PDF
              </a>
            </Button>
            <Button variant="outline" size="sm" asChild>
              <a href={quotePdfUrl(selected.draft_order_id, role, true)} download>
                <Download aria-hidden="true" /> Download PDF
              </a>
            </Button>
          </>
        )}
        <Button size="sm" onClick={() => void onLoad()} disabled={working}>
          {generated ? <LockKeyhole aria-hidden="true" /> : <RotateCcw aria-hidden="true" />}
          {generated ? "Open quote" : "Load draft"}
        </Button>
      </div>
    </section>
  );
}

function formatDate(value?: string): string {
  if (!value) return "Recently updated";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "Recently updated";
  return new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }).format(date);
}

function publicError(cause: unknown, fallback: string): string {
  return cause instanceof Error && cause.message ? cause.message : fallback;
}
