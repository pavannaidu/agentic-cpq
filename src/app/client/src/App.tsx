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
  Badge,
  Button,
  ResizableHandle,
  ResizablePanel,
  ResizablePanelGroup,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  TooltipProvider,
} from "@databricks/appkit-ui/react";
import { Bot, RefreshCw, ShoppingCart, TriangleAlert, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, api, streamAgent, type AgentRequest } from "./api";
import { CopilotPanel } from "./components/CopilotPanel";
import { AdminSettingsPanel } from "./components/AdminSettingsPanel";
import { EvidencePanel } from "./components/EvidencePanel";
import { HistoryPanel } from "./components/HistoryPanel";
import { ProductDialog } from "./components/ProductDialog";
import { QuotePanel } from "./components/QuotePanel";
import { WorkspaceHeader } from "./components/WorkspaceHeader";
import { AccountDetailsDialog } from "./components/AccountDetailsDialog";
import { QuoteDetailsDialog } from "./components/QuoteDetailsDialog";
import {
  evidenceFromGenie,
  evidenceFromRecommendation,
  lineKey,
  QUOTE_APPROVAL_THRESHOLD,
  quoteSnapshot,
  sanitizeDraftForRole,
  sanitizeRecommendationForRole,
} from "./domain";
import { useCompactLayout } from "./hooks/useCompactLayout";
import { quoteRequestIntent } from "./quoteRequestIntent";
import { mergeConversationMessages, quotePlanPlacement, quotePlanResponse } from "./conversationTimeline";
import type {
  AgentStage,
  Account,
  BootstrapState,
  ConversationMessage,
  CurrentUser,
  DraftLineItem,
  DraftOrder,
  Evidence,
  GenieResponse,
  Product,
  QuotePlan,
  Recommendation,
  QuoteThread,
  ThreadHistoryPage,
  ThreadMessage,
  ViewRole,
} from "./types";

type Notice = { tone: "success" | "error"; message: string; refreshQuote?: { draftOrderId: string; scope: number } };

const ACTIVE_DRAFT_STORAGE_PREFIX = "agentic-cpq-active-draft:v1";
const ACTIVE_ACCOUNT_STORAGE_PREFIX = "agentic-cpq-active-account:v1";
const ACTIVE_THREAD_STORAGE_PREFIX = "agentic-cpq-active-thread:v1";
const TERMINAL_PLAN_STATUSES = new Set(["completed", "stale", "failed", "cancelled"]);

export default function App() {
  const compact = useCompactLayout();
  const [bootstrap, setBootstrap] = useState<BootstrapState | null>(null);
  const [user, setUser] = useState<CurrentUser | null>(null);
  const [accountId, setAccountId] = useState("");
  const [draft, setDraft] = useState<DraftOrder | null>(null);
  const [role, setRole] = useState<ViewRole>("seller");
  const [messages, setMessages] = useState<ConversationMessage[]>([]);
  const [stages, setStages] = useState<AgentStage[]>([]);
  const [activePlan, setActivePlan] = useState<QuotePlan | null>(null);
  const [planLoading, setPlanLoading] = useState(true);
  const [threads, setThreads] = useState<QuoteThread[]>([]);
  const [selectedThreadId, setSelectedThreadId] = useState<string>();
  const [threadLoading, setThreadLoading] = useState(false);
  const [threadError, setThreadError] = useState("");
  const [threadsHaveMore, setThreadsHaveMore] = useState(false);
  const [threadsLoadingMore, setThreadsLoadingMore] = useState(false);
  const [historyHasMore, setHistoryHasMore] = useState(false);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [agentBusy, setAgentBusy] = useState(false);
  const [actionBusy, setActionBusy] = useState(false);
  const [genieConversationId, setGenieConversationId] = useState<string | undefined>();
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [savedSnapshot, setSavedSnapshot] = useState("[]");
  const [productOpen, setProductOpen] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [adminOpen, setAdminOpen] = useState(false);
  const [accountDetailsOpen, setAccountDetailsOpen] = useState(false);
  const [editingAccount, setEditingAccount] = useState<Account | null>(null);
  const [quoteDetailsOpen, setQuoteDetailsOpen] = useState(false);
  const [evidenceOpen, setEvidenceOpen] = useState(false);
  const [selectedEvidence, setSelectedEvidence] = useState<Evidence | null>(null);
  const [mobileTab, setMobileTab] = useState("quote");
  const [copilotUnread, setCopilotUnread] = useState(false);
  const [assistantOpen, setAssistantOpen] = useState(() => {
    try { return localStorage.getItem("agentic-cpq-assistant-open") !== "false"; } catch { return true; }
  });
  const [dark, setDark] = useState(() => document.documentElement.classList.contains("dark"));
  const [notice, setNotice] = useState<Notice | null>(null);
  const [pendingAccountId, setPendingAccountId] = useState<string | null>(null);
  const [pendingHistoricalDraft, setPendingHistoricalDraft] = useState<DraftOrder | null>(null);
  const [newQuoteConfirmationOpen, setNewQuoteConfirmationOpen] = useState(false);
  const controllerRef = useRef<AbortController | null>(null);
  const initializedRef = useRef(false);
  const planLoadRef = useRef(0);
  const planMessageAnchorsRef = useRef(new Map<string, string>());
  const draftScopeRef = useRef(0);
  const approvalRefreshRef = useRef(false);
  const threadContextRef = useRef<{ draftId: string; threadId?: string; defaultThreadId?: string; role?: ViewRole; loaded: boolean; storageUser: CurrentUser | null; beforeMessageId?: number | null; beforeThreadId?: string | null }>({ draftId: "", loaded: false, storageUser: null });

  const allowedRoles = useMemo<ViewRole[]>(() => {
    const values = (user?.allowed_views ?? []).filter((value): value is ViewRole => value === "seller" || value === "manager" || value === "vp");
    return values.length ? [...new Set(values)] : ["seller"];
  }, [user]);
  const activeAccount = useMemo(
    () => bootstrap?.accounts.find((account) => account.account_id === accountId) ?? null,
    [accountId, bootstrap],
  );
  const busy = agentBusy || actionBusy;
  const dirty = draft
    ? quoteSnapshot(draft.line_items) !== savedSnapshot
      || (draft.status === "draft" && Number(draft.revision_number ?? 1) > 1)
    : false;
  const currentWorkspaceRef = useRef({ draft, role, busy, dirty, blocked: true });
  currentWorkspaceRef.current = { draft, role, busy, dirty, blocked: loading || planLoading || quoteDetailsOpen || accountDetailsOpen };
  const hasActivePlan = Boolean(
    activePlan && !TERMINAL_PLAN_STATUSES.has(activePlan.status)
    || draft?.has_active_plan && draft.active_plan_thread_id !== selectedThreadId,
  );
  const pristineBlankDraft = Boolean(
    draft
    && draft.status === "draft"
    && draft.line_items.length === 0
    && !dirty
    && !hasActivePlan,
  );
  const newQuoteNeedsCheckpoint = Boolean(
    draft
    && draft.status !== "quote-created"
    && (dirty || draft.status === "draft" && draft.line_items.length > 0 || hasActivePlan),
  );
  const executionIdentity = user?.execution_identity ?? "service_principal";

  const loadActivePlan = useCallback(async (draftId: string, planRole: ViewRole, hideDetachedProgress = false) => {
    const requestId = ++planLoadRef.current;
    setPlanLoading(true);
    setActivePlan(null);
    const context = threadContextRef.current;
    let threadId = context.draftId === draftId ? context.threadId : undefined;
    try {
      if (context.draftId === draftId && (!context.loaded || context.role !== planRole)) {
        setThreadLoading(true);
        setThreadError("");
        const list = await api.threads(draftId, planRole);
        if (requestId !== planLoadRef.current) return;
        const remembered = readActiveThreadId(context.storageUser, draftId);
        threadId = remembered || context.threadId || list.items[0]?.thread_id;
        let page: ThreadHistoryPage | undefined;
        if (threadId) {
          try {
            page = await api.thread(draftId, threadId, planRole);
          } catch (cause) {
            if (!(cause instanceof ApiError) || ![403, 404].includes(cause.status)) throw cause;
            clearActiveThreadId(context.storageUser, draftId);
            threadId = context.defaultThreadId || list.items[0]?.thread_id;
            if (threadId) page = await api.thread(draftId, threadId, planRole);
          }
        }
        if (requestId !== planLoadRef.current) return;
        setThreads(page ? mergeThreads(list.items, [page.thread]) : list.items);
        setThreadsHaveMore(Boolean(list.has_more));
        setSelectedThreadId(threadId);
        if (page) {
          setMessages(threadConversationMessages(page.messages));
          setHistoryHasMore(page.has_more);
          setDraft((current) => current?.draft_order_id === draftId ? { ...current, has_active_plan: page.has_active_plan ?? current.has_active_plan, active_plan_thread_id: page.active_plan_thread_id === undefined ? current.active_plan_thread_id : page.active_plan_thread_id } : current);
          persistActiveThreadId(context.storageUser, draftId, page.thread.thread_id);
        }
        threadContextRef.current = { ...context, threadId, role: planRole, loaded: true, beforeMessageId: page?.next_before_id, beforeThreadId: list.next_before_id };
      }
      const plan = await (threadId ? api.activePlan(draftId, planRole, threadId) : api.activePlan(draftId, planRole));
      if (requestId === planLoadRef.current) {
        setActivePlan(plan && !(hideDetachedProgress && plan.status === "planning") ? sanitizeQuotePlanForRole(plan, planRole) : null);
      }
    } catch (cause) {
      if (requestId === planLoadRef.current && !threadContextRef.current.loaded) {
        setThreadError(publicError(cause, "Threads could not be loaded."));
      }
      // Keep the quote available when its additive conversation history cannot load.
    } finally {
      if (requestId === planLoadRef.current) {
        setPlanLoading(false);
        setThreadLoading(false);
      }
    }
  }, []);

  const activateDraft = useCallback((
    nextDraft: DraftOrder,
    storageUser: CurrentUser | null = user,
    focusQuote = false,
    keepAgentRequest = false,
  ) => {
    if (!keepAgentRequest) {
      controllerRef.current?.abort();
      controllerRef.current = null;
      setAgentBusy(false);
      setActionBusy(false);
    }
    draftScopeRef.current += 1;
    planLoadRef.current += 1;
    threadContextRef.current = { draftId: nextDraft.draft_order_id, threadId: nextDraft.conversation_thread_id ?? undefined, defaultThreadId: nextDraft.conversation_thread_id ?? undefined, loaded: false, storageUser };
    setThreads([]);
    setSelectedThreadId(nextDraft.conversation_thread_id ?? undefined);
    setThreadLoading(false);
    setThreadError("");
    setThreadsHaveMore(false);
    setThreadsLoadingMore(false);
    setHistoryHasMore(false);
    setHistoryLoading(false);
    setDraft(nextDraft);
    setAccountId(nextDraft.account_id);
    // Draft hydration contains the default thread only; validate the selected
    // thread before showing conversation text in the threaded interface.
    setMessages(nextDraft.conversation_thread_id || readActiveThreadId(storageUser, nextDraft.draft_order_id) ? [] : savedConversationMessages(nextDraft));
    setStages([]);
    setActivePlan(null);
    setPlanLoading(false);
    setGenieConversationId(undefined);
    setSavedSnapshot(quoteSnapshot(nextDraft.line_items));
    setSelectedEvidence(null);
    setEvidenceOpen(false);
    setCopilotUnread(false);
    setProductOpen(false);
    setHistoryOpen(false);
    setPendingHistoricalDraft(null);
    setNewQuoteConfirmationOpen(false);
    persistActiveDraftId(storageUser, nextDraft.account_id, nextDraft.draft_order_id);
    persistActiveAccountId(storageUser, nextDraft.account_id);
    if (focusQuote) {
      if (compact) setMobileTab("quote");
      window.setTimeout(() => document.getElementById("quote-title")?.focus(), compact ? 120 : 0);
    }
  }, [compact, user]);


  useEffect(() => {
    if (agentBusy || actionBusy || threadLoading || !draft || !selectedThreadId || !activePlan || !["planning", "applying"].includes(activePlan.status)) return;
    const draftId = draft.draft_order_id;
    const scope = draftScopeRef.current;
    const planRequest = planLoadRef.current;
    let stopped = false;
    let attempts = 0;
    let timer: number | undefined;
    const refreshDetachedPlan = async () => {
      attempts += 1;
      try {
        const [page, plan] = await Promise.all([api.thread(draftId, selectedThreadId, role), api.activePlan(draftId, role, selectedThreadId)]);
        if (stopped || scope !== draftScopeRef.current || planRequest !== planLoadRef.current || currentWorkspaceRef.current.busy) return;
        setMessages((current) => mergeConversationMessages(current, threadConversationMessages(page.messages)));
        setThreads((current) => mergeThreads(current, [page.thread]));
        setActivePlan(plan ? sanitizeQuotePlanForRole(plan, role) : null);
        setDraft((current) => current?.draft_order_id === draftId ? { ...current, has_active_plan: page.has_active_plan ?? current.has_active_plan, active_plan_thread_id: page.active_plan_thread_id === undefined ? current.active_plan_thread_id : page.active_plan_thread_id } : current);
        if (!plan || !["planning", "applying"].includes(plan.status)) return;
      } catch {
        // The explicit refresh remains available if a detached run cannot be reloaded.
      }
      if (!stopped && attempts < 120) timer = window.setTimeout(() => { void refreshDetachedPlan(); }, 4000);
    };
    timer = window.setTimeout(() => { void refreshDetachedPlan(); }, 4000);
    return () => { stopped = true; if (timer != null) window.clearTimeout(timer); };
  }, [activePlan?.status, actionBusy, agentBusy, draft?.draft_order_id, role, selectedThreadId, threadLoading]);

  const refreshIfStale = async (
    cause: unknown,
    targetDraft = draft,
    targetRole = role,
    scope = draftScopeRef.current,
  ): Promise<boolean> => {
    if (scope !== draftScopeRef.current) return true;
    if (
      !(cause instanceof ApiError)
      || cause.status !== 409
      || !targetDraft
      || !/stale|changed after|immutable|different owner|no current assistant edit/i.test(cause.message)
    ) {
      return false;
    }
    try {
      const current = sanitizeDraftForRole(
        await api.getDraft(targetDraft.draft_order_id, targetRole),
        targetRole,
      );
      if (scope !== draftScopeRef.current) return true;
      setDraft(current);
      setNotice({
        tone: "error",
        message: `${cause.message} The workspace has been refreshed to the latest version.`,
      });
      return true;
    } catch {
      return false;
    }
  };

  const initialize = useCallback(async () => {
    setLoading(true);
    setLoadError("");
    try {
      const [state, currentUser] = await Promise.all([
        api.bootstrap(),
        api.me().catch(() => ({ authenticated: false, username: "Local development" } as CurrentUser)),
      ]);
      const defaultAccountId = state.default_account_id || state.accounts[0]?.account_id;
      const persistedAccountId = readActiveAccountId(currentUser);
      const initialAccountId = persistedAccountId
        && state.accounts.some((account) => account.account_id === persistedAccountId)
        ? persistedAccountId
        : defaultAccountId;
      if (!initialAccountId) throw new Error("No quote accounts are configured for this app.");
      if (persistedAccountId && persistedAccountId !== initialAccountId) clearActiveAccountId(currentUser);
      const initialRole: ViewRole = currentUser.default_view && currentUser.allowed_views?.includes(currentUser.default_view) ? currentUser.default_view : "seller";
      const order = sanitizeDraftForRole(
        await resolveDraftForAccount(currentUser, initialAccountId, initialRole),
        initialRole,
      );
      setBootstrap(state);
      setUser(currentUser);
      setRole(initialRole);
      activateDraft(order, currentUser, false);
      await loadActivePlan(order.draft_order_id, initialRole);
    } catch (cause) {
      setLoadError(publicError(cause, "The quote workspace could not be loaded."));
      setPlanLoading(false);
    } finally {
      setLoading(false);
    }
  }, [activateDraft, loadActivePlan]);

  useEffect(() => {
    if (initializedRef.current) return;
    initializedRef.current = true;
    void initialize();
  }, [initialize]);

  useEffect(() => {
    if (!notice || notice.refreshQuote) return;
    const timer = window.setTimeout(() => setNotice(null), 6000);
    return () => window.clearTimeout(timer);
  }, [notice]);

  useEffect(() => {
    let mounted = true;
    const refreshApproval = async () => {
      const current = currentWorkspaceRef.current;
      if (approvalRefreshRef.current || document.visibilityState === "hidden" || current.busy || current.dirty || current.blocked || current.draft?.approval?.status !== "pending") return;
      const target = current.draft;
      const scope = draftScopeRef.current;
      const planRequest = planLoadRef.current;
      approvalRefreshRef.current = true;
      try {
        const [fresh, plan] = await Promise.all([
          api.getDraft(target.draft_order_id, current.role),
          threadContextRef.current.threadId ? api.activePlan(target.draft_order_id, current.role, threadContextRef.current.threadId) : api.activePlan(target.draft_order_id, current.role),
        ]);
        const latest = currentWorkspaceRef.current;
        if (!mounted || scope !== draftScopeRef.current || planRequest !== planLoadRef.current || latest.busy || latest.dirty || latest.blocked || latest.role !== current.role || latest.draft?.draft_order_id !== target.draft_order_id || latest.draft.version !== target.version) return;
        const safe = sanitizeDraftForRole(fresh, current.role);
        setDraft(safe);
        setSavedSnapshot(quoteSnapshot(safe.line_items));
        setActivePlan(plan ? sanitizeQuotePlanForRole(plan, current.role) : null);
      } catch {
        // Keep the known hold until a later focus event can retrieve authoritative state.
      } finally { approvalRefreshRef.current = false; }
    };
    const onFocus = () => { void refreshApproval(); };
    const onVisible = () => { if (document.visibilityState === "visible") void refreshApproval(); };
    window.addEventListener("focus", onFocus);
    document.addEventListener("visibilitychange", onVisible);
    return () => { mounted = false; window.removeEventListener("focus", onFocus); document.removeEventListener("visibilitychange", onVisible); };
  }, []);

  useEffect(() => {
    if ((compact && mobileTab === "copilot") || (!compact && assistantOpen)) setCopilotUnread(false);
  }, [assistantOpen, compact, mobileTab]);

  useEffect(() => {
    try { localStorage.setItem("agentic-cpq-assistant-open", String(assistantOpen)); } catch { /* Storage may be disabled. */ }
  }, [assistantOpen]);

  useEffect(() => {
    if (!dirty) return;
    const preventAccidentalExit = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", preventAccidentalExit);
    return () => window.removeEventListener("beforeunload", preventAccidentalExit);
  }, [dirty]);

  const beginContextSwitch = () => {
    // Detach before fetching the destination; durable results remain with their old context.
    const scope = ++draftScopeRef.current;
    planLoadRef.current += 1;
    const previous = controllerRef.current;
    controllerRef.current = null;
    previous?.abort();
    setAgentBusy(false);
    setStages([]);
    setPlanLoading(false);
    setThreadsLoadingMore(false);
    setHistoryLoading(false);
    if (previous) setActivePlan(null);
    return scope;
  };

  const refreshThreads = async (older = false) => {
    if (!draft || loading || actionBusy || threadLoading || threadsLoadingMore) return;
    if (!threadContextRef.current.loaded) {
      await loadActivePlan(draft.draft_order_id, role);
      return;
    }
    const scope = draftScopeRef.current;
    const context = threadContextRef.current;
    if (older && !context.beforeThreadId) return;
    if (older) setThreadsLoadingMore(true);
    try {
      const page = await api.threads(draft.draft_order_id, role, older ? context.beforeThreadId ?? undefined : undefined);
      if (scope !== draftScopeRef.current) return;
      setThreads((current) => mergeThreads(current, page.items));
      setThreadError("");
      if (older || !threadsHaveMore) {
        setThreadsHaveMore(page.has_more);
        threadContextRef.current = { ...threadContextRef.current, beforeThreadId: page.next_before_id };
      }
    } catch (cause) {
      if (scope === draftScopeRef.current) setThreadError(publicError(cause, "Threads could not be loaded."));
    } finally {
      if (scope === draftScopeRef.current) setThreadsLoadingMore(false);
    }
  };

  const showThread = async (threadId: string, scope: number) => {
    if (!draft) return;
    const [page, plan] = await Promise.all([
      api.thread(draft.draft_order_id, threadId, role),
      api.activePlan(draft.draft_order_id, role, threadId),
    ]);
    if (scope !== draftScopeRef.current) return;
    setMessages(threadConversationMessages(page.messages));
    setThreads((current) => mergeThreads(current, [page.thread]));
    setSelectedThreadId(page.thread.thread_id);
    setActivePlan(plan ? sanitizeQuotePlanForRole(plan, role) : null);
    setHistoryHasMore(page.has_more);
    setDraft((current) => current ? { ...current, has_active_plan: page.has_active_plan ?? current.has_active_plan, active_plan_thread_id: page.active_plan_thread_id === undefined ? current.active_plan_thread_id : page.active_plan_thread_id } : current);
    threadContextRef.current = { ...threadContextRef.current, draftId: draft.draft_order_id, threadId: page.thread.thread_id, role, loaded: true, beforeMessageId: page.next_before_id };
    persistActiveThreadId(user, draft.draft_order_id, page.thread.thread_id);
  };

  const changeThread = async (threadId: string, create = false, refresh = false) => {
    if (!draft || actionBusy || loading || threadLoading || !create && !refresh && threadId === selectedThreadId) return;
    const previous = { context: threadContextRef.current, messages, activePlan, genieConversationId, historyHasMore };
    const scope = beginContextSwitch();
    setThreadLoading(true);
    setPlanLoading(true);
    setThreadError("");
    setSelectedThreadId(create ? undefined : threadId);
    setMessages([]);
    setActivePlan(null);
    setGenieConversationId(undefined);
    setSelectedEvidence(null);
    setEvidenceOpen(false);
    setCopilotUnread(false);
    setHistoryHasMore(false);
    setHistoryLoading(false);
    try {
      const target = create ? (await api.createThread(draft.draft_order_id, role)).thread.thread_id : threadId;
      if (scope !== draftScopeRef.current) return;
      await showThread(target, scope);
    } catch (cause) {
      if (scope !== draftScopeRef.current) return;
      threadContextRef.current = previous.context;
      setSelectedThreadId(previous.context.threadId);
      setMessages(previous.messages);
      setActivePlan(previous.activePlan);
      setGenieConversationId(previous.genieConversationId);
      setHistoryHasMore(previous.historyHasMore);
      setNotice({ tone: "error", message: publicError(cause, create ? "A new thread could not be started." : "That thread could not be opened.") });
    } finally {
      if (scope === draftScopeRef.current) {
        setThreadLoading(false);
        setPlanLoading(false);
      }
    }
  };

  const loadEarlierMessages = async () => {
    if (!draft || !selectedThreadId || historyLoading || threadLoading || !historyHasMore) return;
    const beforeId = threadContextRef.current.beforeMessageId;
    if (beforeId == null) return;
    const scope = draftScopeRef.current;
    setHistoryLoading(true);
    try {
      const page = await api.thread(draft.draft_order_id, selectedThreadId, role, beforeId);
      if (scope !== draftScopeRef.current) return;
      const earlier = threadConversationMessages(page.messages);
      setMessages((current) => {
        const present = new Set(current.map((message) => message.id));
        return [...earlier.filter((message) => !present.has(message.id)), ...current];
      });
      setHistoryHasMore(page.has_more);
      threadContextRef.current = { ...threadContextRef.current, beforeMessageId: page.next_before_id };
    } catch (cause) {
      if (scope === draftScopeRef.current) setNotice({ tone: "error", message: publicError(cause, "Earlier messages could not be loaded.") });
    } finally {
      if (scope === draftScopeRef.current) setHistoryLoading(false);
    }
  };

  const changeAccount = async (nextAccountId: string) => {
    if (!nextAccountId || nextAccountId === accountId || actionBusy || loading) return;
    let scope = beginContextSwitch();
    setActionBusy(true);
    try {
      const order = sanitizeDraftForRole(
        await resolveDraftForAccount(user, nextAccountId, role),
        role,
      );
      if (scope !== draftScopeRef.current) return;
      activateDraft(order);
      scope = draftScopeRef.current;
      await loadActivePlan(order.draft_order_id, role, true);
      if (scope !== draftScopeRef.current) return;
      setNotice({ tone: "success", message: "The quote workspace is ready for the selected account." });
    } catch (cause) {
      if (scope === draftScopeRef.current) setNotice({ tone: "error", message: publicError(cause, "The selected account could not be opened. Your current quote is still open.") });
    } finally {
      if (scope === draftScopeRef.current) setActionBusy(false);
    }
  };

  const requestAccountChange = (nextAccountId: string) => {
    if (!nextAccountId || nextAccountId === accountId || actionBusy || loading) return;
    if (dirty) {
      setPendingAccountId(nextAccountId);
      return;
    }
    void changeAccount(nextAccountId);
  };

  const changeRole = async (nextRole: ViewRole) => {
    if (actionBusy || loading || !allowedRoles.includes(nextRole) || nextRole === role) return;
    const scope = beginContextSwitch();
    if (!draft) {
      setRole(nextRole);
      setMessages([]);
      setStages([]);
      setActivePlan(null);
      setPlanLoading(false);
      setGenieConversationId(undefined);
      setSelectedEvidence(null);
      setEvidenceOpen(false);
      return;
    }
    setActionBusy(true);
    try {
      const nextDraft = sanitizeDraftForRole(await api.getDraft(draft.draft_order_id, nextRole), nextRole);
      if (scope !== draftScopeRef.current) return;
      setRole(nextRole);
      setDraft(nextDraft);
      setMessages(nextDraft.conversation_thread_id || threadContextRef.current.threadId || readActiveThreadId(user, nextDraft.draft_order_id) ? [] : savedConversationMessages(nextDraft));
      setStages([]);
      setGenieConversationId(undefined);
      setSelectedEvidence(null);
      setEvidenceOpen(false);
      await loadActivePlan(nextDraft.draft_order_id, nextRole, true);
      if (scope !== draftScopeRef.current) return;
      setNotice({ tone: "success", message: `${nextRole === "vp" ? "Regional VP" : nextRole === "manager" ? "Manager" : "Seller"} role selected.` });
    } catch (cause) {
      if (scope === draftScopeRef.current) setNotice({ tone: "error", message: publicError(cause, "The requested view is unavailable.") });
    } finally {
      if (scope === draftScopeRef.current) setActionBusy(false);
    }
  };

  const replaceDraft = async (lines: DraftLineItem[]): Promise<DraftOrder> => {
    if (!draft) throw new Error("The draft is not ready yet.");
    const result = sanitizeDraftForRole(await api.patchDraft(draft.draft_order_id, lines, role, draft.version), role);
    setDraft(result);
    return result;
  };

  const handleQuantity = async (line: DraftLineItem, quantity: number) => {
    if (!draft || actionBusy || loading || quantity < 1) return;
    setActionBusy(true);
    try {
      const next = draft.line_items.map((item) => lineKey(item) === lineKey(line) ? { ...item, quantity } : item);
      await replaceDraft(next);
    } catch (cause) {
      if (!(await refreshIfStale(cause))) {
        setNotice({ tone: "error", message: publicError(cause, "Quantity could not be updated.") });
      }
    } finally {
      setActionBusy(false);
    }
  };

  const handleSetPrice = async (line: DraftLineItem, unitPrice: number) => {
    if (!draft || actionBusy || loading) return;
    setActionBusy(true);
    try {
      const result = sanitizeDraftForRole(await api.setPrice(draft.draft_order_id, accountId, line.sku, unitPrice, role, draft.version), role);
      setDraft(result);
      if (result.line_items.some((item) => item.sku === line.sku && item.approval_required)) {
        setNotice({ tone: "error", message: "The new price requires approval before this quote can be sent." });
      }
    } catch (cause) {
      if (!(await refreshIfStale(cause))) {
        setNotice({ tone: "error", message: publicError(cause, "The net price could not be updated.") });
      }
      throw cause;
    } finally {
      setActionBusy(false);
    }
  };

  const handleRemove = async (line: DraftLineItem) => {
    if (!draft || actionBusy || loading) return;
    setActionBusy(true);
    try {
      const next = draft.line_items.filter((item) => {
        if (line.is_addon) return lineKey(item) !== lineKey(line);
        return item.sku !== line.sku && item.covers_sku !== line.sku;
      });
      await replaceDraft(next);
      setNotice({ tone: "success", message: `${line.title} was removed from the quote.` });
    } catch (cause) {
      if (!(await refreshIfStale(cause))) {
        setNotice({ tone: "error", message: publicError(cause, "The quote line could not be removed.") });
      }
    } finally {
      setActionBusy(false);
    }
  };

  const handleAddProduct = async (product: Product) => {
    if (!draft || actionBusy || loading) return;
    setActionBusy(true);
    try {
      const result = sanitizeDraftForRole(await api.addLine(draft.draft_order_id, accountId, product.sku, role, draft.version), role);
      setDraft(result);
      setNotice({ tone: "success", message: `${product.title} was added with account pricing${product.warranty_eligible ? " and eligible care" : ""}.` });
    } catch (cause) {
      if (!(await refreshIfStale(cause))) {
        setNotice({ tone: "error", message: publicError(cause, "The product could not be added.") });
      }
      throw cause;
    } finally {
      setActionBusy(false);
    }
  };

  const saveDraftCheckpoint = async (draftToSave: DraftOrder): Promise<DraftOrder> => {
    const result = sanitizeDraftForRole(
      await api.saveDraft(draftToSave.draft_order_id, role),
      role,
    );
    setDraft(result);
    setSavedSnapshot(quoteSnapshot(result.line_items));
    persistActiveDraftId(user, result.account_id, result.draft_order_id);
    return result;
  };

  const handleSave = async () => {
    if (!draft || actionBusy || loading) return;
    setActionBusy(true);
    try {
      await saveDraftCheckpoint(draft);
      setNotice({ tone: "success", message: "Draft saved and available in quote history." });
    } catch (cause) {
      if (!(await refreshIfStale(cause))) {
        setNotice({ tone: "error", message: publicError(cause, "The draft could not be saved.") });
      }
    } finally {
      setActionBusy(false);
    }
  };

  const startNewQuote = async (saveFirst: boolean) => {
    if (!draft || !accountId || busy || loading || planLoading || pristineBlankDraft) return;
    const currentDraft = draft;
    let checkpointSaved = false;
    setNewQuoteConfirmationOpen(false);
    setActionBusy(true);
    try {
      if (saveFirst) {
        await saveDraftCheckpoint(currentDraft);
        checkpointSaved = true;
      }
      const nextDraft = sanitizeDraftForRole(await api.createDraft(accountId, role), role);
      activateDraft(nextDraft);
      await loadActivePlan(nextDraft.draft_order_id, role);
      setNotice({
        tone: "success",
        message: `New quote ready for ${activeAccount?.name || "this account"}.`,
      });
    } catch (cause) {
      if (!checkpointSaved && saveFirst) {
        if (!(await refreshIfStale(cause))) {
          setNotice({ tone: "error", message: publicError(cause, "The draft could not be saved. Your current quote is still open.") });
        }
      } else {
        setNotice({
          tone: "error",
          message: publicError(
            cause,
            checkpointSaved
              ? "Your work was saved, but a new quote could not be started. The saved quote is still open."
              : "A new quote could not be started. Your current quote is still open.",
          ),
        });
      }
    } finally {
      setActionBusy(false);
    }
  };

  const requestNewQuote = () => {
    if (!draft || busy || loading || planLoading || pristineBlankDraft) return;
    if (newQuoteNeedsCheckpoint) {
      setNewQuoteConfirmationOpen(true);
      return;
    }
    void startNewQuote(false);
  };

  const handleGeneratePdf = async () => {
    if (!draft || busy || draft.status === "quote-created") return;
    const target = draft;
    const scope = draftScopeRef.current;
    let finalized = false;
    setActionBusy(true);
    try {
      const document = await api.generateQuotePdf(target.draft_order_id, role);
      finalized = true;
      if (scope === draftScopeRef.current) {
        setDraft({ ...target, status: "quote-created", undo_available: false });
        setSavedSnapshot(quoteSnapshot(target.line_items));
        setActivePlan(null);
      }
      const downloadUrl = URL.createObjectURL(document.blob);
      const link = window.document.createElement("a");
      try {
        link.href = downloadUrl;
        link.download = document.filename;
        window.document.body.append(link);
        link.click();
      } finally {
        link.remove();
        window.setTimeout(() => URL.revokeObjectURL(downloadUrl), 60_000);
      }
      if (scope !== draftScopeRef.current) return;
      try {
        const result = sanitizeDraftForRole(await api.getDraft(target.draft_order_id, role), role);
        if (scope !== draftScopeRef.current) return;
        setDraft(result);
        setSavedSnapshot(quoteSnapshot(result.line_items));
        await loadActivePlan(result.draft_order_id, role);
        if (scope === draftScopeRef.current) setNotice({ tone: "success", message: `${document.filename} was generated and downloaded.` });
      } catch {
        if (scope === draftScopeRef.current) setNotice({ tone: "success", message: `${document.filename} was generated and downloaded. The quote is finalized; its latest details could not be refreshed.`, refreshQuote: { draftOrderId: target.draft_order_id, scope } });
      }
    } catch (cause) {
      if (scope !== draftScopeRef.current) return;
      if (finalized) {
        setNotice({ tone: "error", message: "The quote was finalized, but its download could not be started. Refresh the quote to reopen its document actions.", refreshQuote: { draftOrderId: target.draft_order_id, scope } });
      } else if (!(await refreshIfStale(cause))) {
        setNotice({ tone: "error", message: publicError(cause, "The quote PDF could not be generated.") });
      }
    } finally {
      if (scope === draftScopeRef.current) setActionBusy(false);
    }
  };

  const refreshFinalizedQuote = async () => {
    const target = notice?.refreshQuote;
    if (!target || busy) return;
    if (target.scope !== draftScopeRef.current || draft?.draft_order_id !== target.draftOrderId) { setNotice(null); return; }
    setActionBusy(true);
    try {
      const current = sanitizeDraftForRole(await api.getDraft(target.draftOrderId, role), role);
      if (target.scope !== draftScopeRef.current) return;
      setDraft(current);
      setSavedSnapshot(quoteSnapshot(current.line_items));
      await loadActivePlan(current.draft_order_id, role);
      if (target.scope === draftScopeRef.current) setNotice({ tone: "success", message: "Finalized quote details refreshed." });
    } catch (cause) {
      if (target.scope === draftScopeRef.current) setNotice({ tone: "error", message: `The quote is already finalized. ${publicError(cause, "Its latest details could not be refreshed.")}`, refreshQuote: target });
    } finally { if (target.scope === draftScopeRef.current) setActionBusy(false); }
  };

  const handleCreateRevision = async () => {
    if (!draft || busy || draft.status !== "quote-created") return;
    let scope = draftScopeRef.current;
    setActionBusy(true);
    try {
      const result = sanitizeDraftForRole(
        await api.createRevision(draft.draft_order_id, role),
        role,
      );
      if (scope !== draftScopeRef.current) return;
      activateDraft(result, user, true);
      scope = draftScopeRef.current;
      await loadActivePlan(result.draft_order_id, role);
      if (scope !== draftScopeRef.current) return;
      setNotice({
        tone: "success",
        message: "Working copy ready. The generated quote remains unchanged.",
      });
    } catch (cause) {
      if (scope !== draftScopeRef.current) return;
      setNotice({ tone: "error", message: publicError(cause, "A quote revision could not be created.") });
    } finally {
      if (scope === draftScopeRef.current) setActionBusy(false);
    }
  };

  const openEvidence = (evidence: Evidence) => {
    setSelectedEvidence(evidence);
    setEvidenceOpen(true);
  };

  const undoAgentEdit = async () => {
    if (!draft || busy || draft.status === "quote-created") return;
    const scope = draftScopeRef.current;
    setActionBusy(true);
    try {
      const result = await api.undoAgentEdit(draft.draft_order_id, {
        expected_version: Number(draft.version ?? 0),
        view_role: role,
        idempotency_key: crypto.randomUUID(),
      });
      if (scope !== draftScopeRef.current) return;
      setDraft(sanitizeDraftForRole(result.order, role));
      setStages([]);
      setSelectedEvidence(null);
      setEvidenceOpen(false);
      setMessages((current) => [...current, {
        id: makeId("undo"),
        role: "assistant",
        kind: "answer",
        content: result.already_undone ? "That assistant change was already undone." : "Undid the last assistant change.",
      }]);
      await loadActivePlan(draft.draft_order_id, role);
    } catch (cause) {
      if (scope !== draftScopeRef.current) return;
      if (await refreshIfStale(cause, draft, role, scope)) {
        if (scope !== draftScopeRef.current) return;
        setStages([]);
        await loadActivePlan(draft.draft_order_id, role);
      } else {
        setNotice({ tone: "error", message: publicError(cause, "The last assistant change could not be undone.") });
      }
    } finally {
      if (scope === draftScopeRef.current) setActionBusy(false);
    }
  };

  const receiveQuotePlan = (plan: QuotePlan, originMessageId: string) => {
    planMessageAnchorsRef.current.set(plan.plan_id, originMessageId);
    setActivePlan(sanitizeQuotePlanForRole(plan, role));
    const content = quotePlanResponse(plan);
    if (!content) return;
    // The current plan card replaces this summary visually. Keep the turn in
    // history so it remains when another proposal replaces the current card.
    const id = `plan-response-${plan.plan_id}-${originMessageId}`;
    setMessages((current) => {
      const existing = current.find((message) => message.id === id);
      if (existing) return current.map((message) => message.id === id ? { ...message, content } : message);
      const placement = quotePlanPlacement(current, plan, originMessageId);
      if (placement.redundantMessageId) return current;
      const response: ConversationMessage = { id, role: "assistant", kind: "answer", content, createdAt: new Date().toISOString() };
      return [...current.slice(0, placement.index), response, ...current.slice(placement.index)];
    });
  };

  const submitPrompt = async (prompt: string) => {
    if (!draft || busy || controllerRef.current) return;
    const userMessage: ConversationMessage = { id: makeId("user"), role: "user", kind: "text", content: prompt, authorEmail: user?.email, authorName: user?.username, authorRole: role, createdAt: new Date().toISOString() };
    if (isExplicitUndoPrompt(prompt)) {
      setMessages((current) => [...current, userMessage]);
      if (draft.status === "quote-created") {
        setMessages((current) => [...current, {
          id: makeId("answer"), role: "assistant", kind: "answer",
          content: "This generated quote is read-only. Create a working copy to make changes.",
        }]);
      } else {
        await undoAgentEdit();
      }
      return;
    }
    let scope = draftScopeRef.current;
    const conversationHistory = toConversationHistory(messages);
    setMessages((current) => [...current, userMessage]);
    setStages([]);
    setAgentBusy(true);
    const controller = new AbortController();
    controllerRef.current = controller;

    try {
      let requestDraft = draft;
      let requestThreadId = selectedThreadId;
      let copied = false;
      if (draft.status === "quote-created" && quoteRequestIntent(prompt) === "edit") {
        requestDraft = sanitizeDraftForRole(await api.createRevision(draft.draft_order_id, role), role);
        if (scope !== draftScopeRef.current || controller.signal.aborted) return;
        activateDraft(requestDraft, user, false, true);
        scope = draftScopeRef.current;
        copied = true;
        const list = await api.threads(requestDraft.draft_order_id, role);
        if (scope !== draftScopeRef.current || controller.signal.aborted) return;
        requestThreadId = requestDraft.conversation_thread_id ?? list.items[0]?.thread_id;
        threadContextRef.current = { ...threadContextRef.current, threadId: requestThreadId, defaultThreadId: requestThreadId, role, loaded: true, beforeThreadId: list.next_before_id };
        setSelectedThreadId(requestThreadId);
        setThreads(list.items);
        setThreadsHaveMore(list.has_more);
        if (requestThreadId) persistActiveThreadId(user, requestDraft.draft_order_id, requestThreadId);
        setMessages([userMessage]);
        setNotice({ tone: "success", message: "Working copy ready. Review and confirm the proposed changes." });
      }
      const invocationId = crypto.randomUUID();
      if (!copied && activePlan?.status === "needs_input") {
        const resumed = await api.resumePlan(activePlan.plan_id, {
          invocation_id: invocationId,
          input: prompt,
          expected_plan_revision: activePlan.revision,
          expected_draft_version: Number(draft.version ?? activePlan.base_draft_version),
          view_role: role,
          conversation_thread_id: selectedThreadId,
        });
        if (scope !== draftScopeRef.current || controller.signal.aborted) return;
        receiveQuotePlan(resumed, userMessage.id);
        if ((compact && mobileTab !== "copilot") || (!compact && !assistantOpen)) setCopilotUnread(true);
        return;
      }

      const request: AgentRequest = {
        invocation_id: invocationId,
        query: prompt,
        intent: "auto",
        account_id: requestDraft.account_id,
        view_role: role,
        draft_order_id: requestDraft.draft_order_id,
        conversation_thread_id: requestThreadId,
        current_order_lines: requestDraft.line_items,
        conversation_history: copied ? [] : conversationHistory,
        recommendation_context: copied ? {} : latestRecommendationContext(messages),
        genie_conversation_id: copied ? null : genieConversationId ?? null,
        expected_revision: Number(requestDraft.version ?? 0),
      };
      let received = false;
      let streamError = "";
      await streamAgent(request, controller.signal, (event) => {
        if (scope !== draftScopeRef.current || controller.signal.aborted) return;
        if (event.event === "stage") {
          setStages((current) => updateStages(current, event.data));
        } else if (event.event === "plan") {
          receiveQuotePlan(event.data, userMessage.id);
          if ((compact && mobileTab !== "copilot") || (!compact && !assistantOpen)) setCopilotUnread(true);
          received = true;
        } else if (event.event === "recommendation") {
          appendRecommendation(event.data);
          received = true;
        } else if (event.event === "conversation") {
          appendAnswer(event.data as GenieResponse, prompt);
          received = true;
        } else if (event.event === "error") {
          streamError = event.data.detail || "Genie couldn't complete this request. Try again.";
        }
      });

      if (!received && !controller.signal.aborted && scope === draftScopeRef.current) {
        if (streamError) throw new Error(streamError);
        const result = await api.agentQuery(request, controller.signal);
        if (scope !== draftScopeRef.current || controller.signal.aborted) return;
        if (isQuotePlan(result)) {
          receiveQuotePlan(result, userMessage.id);
          if ((compact && mobileTab !== "copilot") || (!compact && !assistantOpen)) setCopilotUnread(true);
        }
        else if (isRecommendation(result)) appendRecommendation(result);
        else appendAnswer(result as GenieResponse, prompt);
      }
    } catch (cause) {
      if (scope !== draftScopeRef.current) return;
      const canceled = isAbortError(cause) || controller.signal.aborted;
      setMessages((current) => [...current, {
        id: makeId("error"),
        role: "assistant",
        kind: "error",
        content: canceled ? "Request canceled. Your quote was not changed." : publicError(cause, "The request could not be completed."),
        retryPrompt: canceled ? undefined : prompt,
      }]);
    } finally {
      if (controllerRef.current === controller) {
        controllerRef.current = null;
        setAgentBusy(false);
        setStages([]);
        if (scope === draftScopeRef.current) void refreshThreads();
      }
    }
  };

  const appendAnswer = (result: GenieResponse, retryPrompt?: string) => {
    const conversationId = result.genie_conversation_id || result.conversation_id;
    if (conversationId) setGenieConversationId(conversationId);
    const content = (result.answer || result.text || result.knowledge_fallback?.answer || "").trim();
    if (!content) {
      setMessages((current) => [...current, {
        id: makeId("error"),
        role: "assistant",
        kind: "error",
        content: "Genie didn't return a usable response. Try again.",
        retryPrompt,
      }]);
      if ((compact && mobileTab !== "copilot") || (!compact && !assistantOpen)) setCopilotUnread(true);
      return;
    }
    const partial = Boolean(
      result.error
      || result.knowledge_fallback_used
      || (result.status && /partial|unavailable|error|failed/i.test(result.status)),
    );
    setMessages((current) => [...current, {
      id: makeId("answer"),
      role: "assistant",
      kind: "answer",
      content,
      createdAt: new Date().toISOString(),
      evidence: evidenceFromGenie(result, executionIdentity),
      error: partial,
    }]);
    if ((compact && mobileTab !== "copilot") || (!compact && !assistantOpen)) setCopilotUnread(true);
  };

  const appendRecommendation = (raw: Recommendation) => {
    const recommendation = sanitizeRecommendationForRole(raw, role);
    setMessages((current) => [...current, {
      id: makeId("recommendation"),
      role: "assistant",
      kind: "recommendation",
      recommendation,
      createdAt: new Date().toISOString(),
      evidence: evidenceFromRecommendation(recommendation, executionIdentity),
    }]);
    if ((compact && mobileTab !== "copilot") || (!compact && !assistantOpen)) setCopilotUnread(true);
  };

  const applyRecommendation = async (messageId: string) => {
    if (!draft || actionBusy || agentBusy) return;
    const message = messages.find((candidate) => candidate.id === messageId);
    if (!message || message.role !== "assistant" || message.kind !== "recommendation") return;
    const recommendationId = message.recommendation.recommendation_id;
    const revision = message.recommendation.revision;
    if (!recommendationId || revision == null) {
      setNotice({ tone: "error", message: "This proposal can’t be applied. Request an updated version." });
      return;
    }
    setActionBusy(true);
    try {
      const mode = message.recommendation.apply_mode === "replace" ? "replace" : "add";
      const result = await api.applyRecommendation(draft.draft_order_id, recommendationId, revision, mode, role);
      setDraft(sanitizeDraftForRole(result.order, role));
      setMessages((current) => current.map((message) => message.id === messageId && message.role === "assistant" && message.kind === "recommendation" ? { ...message, applied: true } : message));
      setNotice({ tone: "success", message: result.already_applied ? "That recommendation was already applied; the quote is current." : "Recommendation applied to the live quote." });
      if (compact) setMobileTab("quote");
      window.setTimeout(() => document.getElementById("quote-title")?.focus(), compact ? 120 : 0);
    } catch (cause) {
      if (!(await refreshIfStale(cause))) {
        setNotice({ tone: "error", message: publicError(cause, "The recommendation could not be applied.") });
      }
    } finally {
      setActionBusy(false);
    }
  };

  const selectPlanScenario = async (scenarioId: string) => {
    if (!draft || !activePlan || actionBusy || agentBusy || scenarioId === activePlan.selected_scenario_id) return;
    setActionBusy(true);
    try {
      const result = await api.selectPlanScenario(activePlan.plan_id, scenarioId, {
        expected_plan_revision: activePlan.revision,
        expected_draft_version: Number(draft.version ?? activePlan.base_draft_version),
        view_role: role,
        conversation_thread_id: selectedThreadId,
      });
      setActivePlan(sanitizeQuotePlanForRole(result, role));
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 409) {
        await loadActivePlan(draft.draft_order_id, role);
      }
      setNotice({ tone: "error", message: publicError(cause, "The quote option could not be selected.") });
    } finally {
      setActionBusy(false);
    }
  };

  const cancelPlan = async () => {
    if (!draft || !activePlan || actionBusy) return;
    if (agentBusy) controllerRef.current?.abort();
    setActionBusy(true);
    try {
      const result = await api.cancelPlan(activePlan.plan_id, {
        expected_plan_revision: activePlan.revision,
        expected_draft_version: Number(draft.version ?? activePlan.base_draft_version),
        view_role: role,
        conversation_thread_id: selectedThreadId,
      });
      setActivePlan(result.status === "cancelled" ? null : sanitizeQuotePlanForRole(result, role));
      if (result.status === "cancelled") setDraft((current) => current ? { ...current, has_active_plan: false, active_plan_thread_id: null } : current);
      setStages([]);
      setNotice({ tone: "success", message: "Quote plan cancelled. The quote was not changed." });
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 409) {
        await loadActivePlan(draft.draft_order_id, role);
      }
      setNotice({ tone: "error", message: publicError(cause, "The quote plan could not be cancelled.") });
    } finally {
      setActionBusy(false);
    }
  };

  const confirmPlan = async () => {
    if (!draft || !activePlan || actionBusy || agentBusy) return;
    const scope = draftScopeRef.current;
    const proposal = activePlan.action_proposal;
    const confirmation = proposal?.confirmation;
    if (!proposal || !confirmation?.token?.trim()) {
      setNotice({ tone: "error", message: "This plan can’t be confirmed. Ask Genie to refresh it." });
      return;
    }
    setActionBusy(true);
    try {
      const result = await api.confirmPlanApply(activePlan.plan_id, {
        expected_plan_revision: activePlan.revision,
        expected_draft_version: Number(draft.version ?? activePlan.base_draft_version),
        confirmation_token: confirmation.token,
        idempotency_key: confirmation.idempotency_key || proposal.idempotency_key,
        view_role: role,
        conversation_thread_id: selectedThreadId,
      });
      if (scope !== draftScopeRef.current) return;
      const nextDraft = sanitizeDraftForRole(result.order, role);
      setDraft(nextDraft);
      setActivePlan(sanitizeQuotePlanForRole(result.plan, role));
      setNotice({ tone: "success", message: "Confirmed changes applied to the quote." });
      if (compact) setMobileTab("quote");
      window.setTimeout(() => document.getElementById("quote-title")?.focus(), compact ? 120 : 0);
    } catch (cause) {
      if (scope !== draftScopeRef.current) return;
      if (!(await refreshIfStale(cause, draft, role, scope)) && cause instanceof ApiError && cause.status === 409) {
        await loadActivePlan(draft.draft_order_id, role);
      }
      if (scope !== draftScopeRef.current) return;
      setNotice({ tone: "error", message: publicError(cause, "The quote plan could not be applied.") });
    } finally {
      if (scope === draftScopeRef.current) setActionBusy(false);
    }
  };

  const loadHistoricalDraft = async (historical: DraftOrder) => {
    if (actionBusy || loading) return;
    const safeDraft = sanitizeDraftForRole(historical, role);
    activateDraft(safeDraft);
    await loadActivePlan(safeDraft.draft_order_id, role);
    setNotice({
      tone: "success",
      message: historical.status === "quote-created"
        ? "Generated quote loaded read-only. Create a revision to make changes."
        : "Saved draft loaded into the workspace.",
    });
  };

  const requestHistoricalDraft = async (historical: DraftOrder) => {
    if (actionBusy || loading) return;
    if (dirty && historical.draft_order_id !== draft?.draft_order_id) {
      setPendingHistoricalDraft(historical);
      return;
    }
    await loadHistoricalDraft(historical);
  };

  const salesUpdateScope = draftScopeRef.current;
  const handleSalesUpdated = (updated: DraftOrder) => {
    if (salesUpdateScope !== draftScopeRef.current || updated.draft_order_id !== draft?.draft_order_id) return;
    const safe = sanitizeDraftForRole(updated, role);
    setDraft(safe);
    if (safe.approval?.status === "pending" && draft.approval?.status !== "pending") setSavedSnapshot(quoteSnapshot(safe.line_items));
    void loadActivePlan(safe.draft_order_id, role);
  };

  const handleAccountSaved = (updated: Account, created: boolean) => {
    const nextAccounts = (bootstrap?.accounts ?? []).filter((account) => account.account_id !== updated.account_id);
    if (!updated.archived) nextAccounts.push(updated);
    nextAccounts.sort((left, right) => left.name.localeCompare(right.name));
    setBootstrap((current) => current ? { ...current, accounts: nextAccounts } : current);
    setAccountDetailsOpen(false);
    setNotice({ tone: "success", message: updated.archived ? "Account archived." : created ? "Account created." : "Account details saved." });
    if (created) requestAccountChange(updated.account_id);
    else if (updated.archived && updated.account_id === accountId && nextAccounts[0]) requestAccountChange(nextAccounts[0].account_id);
    else if (updated.account_id === accountId && draft) {
      void api.getDraft(draft.draft_order_id, role).then((current) => {
        if (current.draft_order_id === draft.draft_order_id) handleSalesUpdated(current);
      }).catch(() => { /* Account details remain saved if the quote refresh is unavailable. */ });
    }
  };

  const toggleTheme = () => {
    const next = !dark;
    setDark(next);
    document.documentElement.classList.toggle("dark", next);
    document.documentElement.classList.toggle("light", !next);
    try { localStorage.setItem("quote-studio-theme", next ? "dark" : "light"); } catch { /* Storage may be disabled. */ }
  };

  if (loadError && !bootstrap) {
    return (
      <main className="fatal-state">
        <Alert variant="destructive">
          <TriangleAlert aria-hidden="true" />
          <AlertDescription>{loadError}</AlertDescription>
        </Alert>
        <Button onClick={() => void initialize()}><RefreshCw aria-hidden="true" /> Retry</Button>
      </main>
    );
  }

  const copilot = (
    <CopilotPanel
      messages={messages}
      planOriginMessageId={activePlan ? planMessageAnchorsRef.current.get(activePlan.plan_id) : undefined}
      stages={stages}
      currentLines={draft?.line_items ?? []}
      accountId={accountId}
      draftOrderId={draft?.draft_order_id}
      conversationThreadId={selectedThreadId}
      currentUserEmail={user?.email}
      threads={threads}
      threadsLoading={threadLoading}
      threadError={threadError}
      threadsHaveMore={threadsHaveMore}
      threadsLoadingMore={threadsLoadingMore}
      threadNavigationDisabled={loading || actionBusy || threadLoading || !draft}
      newThreadDisabled={loading || actionBusy || threadLoading || !draft || messages.length === 0 && !activePlan && !agentBusy}
      historyHasMore={historyHasMore}
      historyLoading={historyLoading}
      onThreadSelect={(threadId) => { void changeThread(threadId); }}
      onNewThread={() => { void changeThread("", true); }}
      onThreadsOpen={() => { void refreshThreads(); }}
      onOlderThreads={() => { void refreshThreads(true); }}
      onRefreshThread={() => { if (selectedThreadId) void changeThread(selectedThreadId, false, true); }}
      onEarlierMessages={() => { void loadEarlierMessages(); }}
      currentDraftStatus={draft?.status}
      currentDraftVersion={draft?.version}
      role={role}
      approvalThreshold={bootstrap?.quote_policy?.approval_threshold ?? QUOTE_APPROVAL_THRESHOLD}
      activePlan={activePlan}
      planLoading={planLoading}
      executionIdentity={executionIdentity}
      busy={agentBusy}
      applyBusy={actionBusy}
      ready={!loading && !planLoading && !threadLoading && (!threadError || threadContextRef.current.loaded) && Boolean(draft)}
      onSubmit={submitPrompt}
      onCancel={() => controllerRef.current?.abort()}
      onApply={applyRecommendation}
      onPlanSelect={selectPlanScenario}
      onPlanConfirm={confirmPlan}
      onPlanCancel={cancelPlan}
      onPlanReload={() => draft ? loadActivePlan(draft.draft_order_id, role) : Promise.resolve()}
      undoAvailable={Boolean(draft?.undo_available && draft.status !== "quote-created")}
      undoSummary={draft?.undo_summary ?? undefined}
      onUndo={undoAgentEdit}
      onEvidence={openEvidence}
      onCollapse={compact ? undefined : () => setAssistantOpen(false)}
    />
  );
  const quote = (
    <QuotePanel
      account={activeAccount}
      draft={draft}
      freshness={bootstrap?.source_freshness ?? []}
      role={role}
      approvalThreshold={bootstrap?.quote_policy?.approval_threshold ?? QUOTE_APPROVAL_THRESHOLD}
      canEditNetPrice={role !== "seller" || (bootstrap?.quote_policy?.allow_seller_price_edits ?? true)}
      busy={actionBusy}
      agentBusy={agentBusy}
      loading={loading}
      dirty={dirty}
      onOpenProducts={() => setProductOpen(true)}
      onQuantity={handleQuantity}
      onSetPrice={handleSetPrice}
      onRemove={handleRemove}
      onSave={handleSave}
      onSend={handleGeneratePdf}
      onCreateRevision={handleCreateRevision}
      onOpenDetails={() => setQuoteDetailsOpen(true)}
      onSalesChanged={handleSalesUpdated}
    />
  );

  return (
    <TooltipProvider delayDuration={250}>
      <div className="app-shell">
        <WorkspaceHeader
          accounts={bootstrap?.accounts ?? []}
          accountId={accountId}
          user={user}
          role={role}
          allowedRoles={allowedRoles}
          dark={dark}
          busy={actionBusy || loading}
          agentBusy={agentBusy}
          historyDisabled={actionBusy || loading}
          onAccountChange={requestAccountChange}
          onCreateAccount={() => { setEditingAccount(null); setAccountDetailsOpen(true); }}
          onEditAccount={() => { setEditingAccount(activeAccount); setAccountDetailsOpen(true); }}
          onRoleChange={(value) => void changeRole(value)}
          onOpenAdmin={() => setAdminOpen(true)}
          onNewQuote={requestNewQuote}
          newQuoteDisabled={loading || planLoading || !draft || pristineBlankDraft}
          onHistory={() => setHistoryOpen(true)}
          onToggleTheme={toggleTheme}
        />

        {notice && (
          <Alert
            className={`app-notice notice-${notice.tone}`}
            variant={notice.tone === "error" ? "destructive" : "default"}
            role={notice.tone === "error" ? "alert" : "status"}
            aria-live={notice.tone === "error" ? "assertive" : "polite"}
          >
            <AlertDescription>{notice.message}</AlertDescription>
            {notice.refreshQuote && <Button size="sm" variant="outline" disabled={busy} onClick={() => void refreshFinalizedQuote()}>Refresh quote</Button>}
            <Button size="icon-sm" variant="ghost" onClick={() => setNotice(null)} aria-label="Dismiss notification"><X aria-hidden="true" /></Button>
          </Alert>
        )}

        {compact ? (
          <Tabs value={mobileTab} onValueChange={setMobileTab} className="compact-workspace">
            <TabsList className="compact-tabs">
              <TabsTrigger value="copilot">
                <Bot aria-hidden="true" /> Genie
                {agentBusy && <span className="tab-activity" aria-label="Assistant is working" />}
                {!agentBusy && copilotUnread && <Badge variant="secondary" aria-label="New assistant result">New</Badge>}
              </TabsTrigger>
              <TabsTrigger value="quote"><ShoppingCart aria-hidden="true" /> Quote</TabsTrigger>
            </TabsList>
            <TabsContent value="copilot" forceMount className="compact-panel">{copilot}</TabsContent>
            <TabsContent value="quote" forceMount className="compact-panel">{quote}</TabsContent>
          </Tabs>
        ) : (
          <div className="desktop-layout">
            {assistantOpen ? (
              <ResizablePanelGroup direction="horizontal" className="desktop-workspace" autoSaveId="agentic-cpq-quote-first-layout">
                <ResizablePanel defaultSize={68} minSize={52}>{quote}</ResizablePanel>
                <ResizableHandle withHandle />
                <ResizablePanel defaultSize={32} minSize={28} maxSize={48}>{copilot}</ResizablePanel>
              </ResizablePanelGroup>
            ) : (
              <>
                <div className="desktop-quote-only">{quote}</div>
                <aside className="assistant-launcher" aria-label="Genie collapsed">
                  <Button
                    variant="ghost"
                    size="icon"
                    onClick={() => setAssistantOpen(true)}
                    aria-label="Open Genie"
                  >
                    <Bot aria-hidden="true" />
                  </Button>
                  <span>Genie</span>
                  {(agentBusy || copilotUnread) && <i aria-label={agentBusy ? "Genie is working" : "New Genie result"} />}
                </aside>
              </>
            )}
          </div>
        )}

        <footer className="app-attribution" aria-label="Platform attribution">
          <span>Powered by <strong>Databricks</strong></span>
        </footer>

        <ProductDialog open={productOpen} products={bootstrap?.product_snapshot ?? []} role={role} accountId={accountId} draftId={draft?.draft_order_id} onOpenChange={setProductOpen} onAdd={handleAddProduct} />
        <AccountDetailsDialog open={accountDetailsOpen} account={editingAccount} accounts={bootstrap?.accounts ?? []} role={role} onOpenChange={setAccountDetailsOpen} onSaved={handleAccountSaved} onUseExisting={requestAccountChange} />
        <QuoteDetailsDialog open={quoteDetailsOpen} draft={draft} role={role} onOpenChange={setQuoteDetailsOpen} onSaved={handleSalesUpdated} />
        <HistoryPanel
          open={historyOpen}
          compact={compact}
          account={activeAccount}
          currentDraft={draft}
          role={role}
          onOpenChange={setHistoryOpen}
          onLoadDraft={requestHistoricalDraft}
        />
        <EvidencePanel open={evidenceOpen} compact={compact} evidence={selectedEvidence} onOpenChange={setEvidenceOpen} />
        {user?.can_manage && (
          <AdminSettingsPanel
            open={adminOpen}
            onOpenChange={setAdminOpen}
            onSaved={(updated) => {
              setBootstrap((current) => current ? { ...current, quote_policy: { ...updated.behavior } } : current);
            }}
          />
        )}
        <AlertDialog open={pendingAccountId != null} onOpenChange={(open) => { if (!open) setPendingAccountId(null); }}>
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>Switch before saving to history?</AlertDialogTitle>
              <AlertDialogDescription>
                Your edits are stored in this working draft, but it will not appear in quote history until you save it.
              </AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel>Keep editing</AlertDialogCancel>
              <AlertDialogAction onClick={() => {
                const nextAccountId = pendingAccountId;
                setPendingAccountId(null);
                if (nextAccountId) void changeAccount(nextAccountId);
              }}>Switch anyway</AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
        <AlertDialog open={pendingHistoricalDraft != null} onOpenChange={(open) => { if (!open) setPendingHistoricalDraft(null); }}>
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>Load another quote before saving?</AlertDialogTitle>
              <AlertDialogDescription>
                This quote has working changes. Save them first if you want a visible checkpoint in quote history.
              </AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel>Keep editing</AlertDialogCancel>
              <AlertDialogAction onClick={() => {
                const historical = pendingHistoricalDraft;
                setPendingHistoricalDraft(null);
                if (historical) void loadHistoricalDraft(historical);
              }}>Load anyway</AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
        <AlertDialog open={newQuoteConfirmationOpen} onOpenChange={setNewQuoteConfirmationOpen}>
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>Start a new quote?</AlertDialogTitle>
              <AlertDialogDescription>
                Save this work to History, then open a blank quote for {activeAccount?.name || "this account"}.
              </AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel>Keep editing</AlertDialogCancel>
              <AlertDialogAction onClick={() => void startNewQuote(true)}>Save &amp; start new</AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
      </div>
    </TooltipProvider>
  );
}

function updateStages(current: AgentStage[], event: Partial<AgentStage> & { key: string }): AgentStage[] {
  const status: AgentStage["status"] = event.status === "done" ? "done" : "active";
  const next = current.map((stage) => stage.status === "active" && stage.key !== event.key ? { ...stage, status: "done" as const } : stage);
  const index = next.findIndex((stage) => stage.key === event.key);
  const stage = { key: event.key, label: event.label || humanize(event.key), status };
  if (index === -1) return [...next, stage];
  return next.map((item, itemIndex) => itemIndex === index ? stage : item);
}

function toConversationHistory(messages: ConversationMessage[]): Array<{ role: string; content: string }> {
  return messages.slice(-8).flatMap((message) => {
    if (message.role === "user") return [{ role: "user", content: message.content }];
    if (message.kind === "answer") return [{ role: "assistant", content: message.content }];
    if (message.kind === "recommendation") return [{ role: "assistant", content: `${message.recommendation.summary} (${message.recommendation.items.length} quote lines)` }];
    return [];
  });
}

function savedConversationMessages(order: DraftOrder): ConversationMessage[] {
  return (order.conversation_history ?? []).flatMap((turn, index): ConversationMessage[] => {
    if (typeof turn.content !== "string" || !turn.content.trim()) return [];
    const id = `saved-${order.draft_order_id}-${index}-${turn.role}`;
    if (turn.role === "user") return [{ id, role: "user", kind: "text", content: turn.content }];
    if (turn.role === "assistant") return [{ id, role: "assistant", kind: "answer", content: turn.content }];
    return [];
  });
}


function threadConversationMessages(turns: ThreadMessage[]): ConversationMessage[] {
  return turns.flatMap((turn): ConversationMessage[] => {
    if (!turn.content.trim()) return [];
    const id = `thread-message-${turn.id}`;
    if (turn.role === "user") return [{ id, role: "user", kind: "text", content: turn.content, authorEmail: turn.author_email, authorName: turn.author_name, authorRole: turn.author_role, createdAt: turn.created_at }];
    return [{ id, role: "assistant", kind: "answer", content: turn.content, createdAt: turn.created_at }];
  });
}

function mergeThreads(current: QuoteThread[], incoming: QuoteThread[]): QuoteThread[] {
  const byId = new Map(current.map((thread) => [thread.thread_id, thread]));
  for (const thread of incoming) byId.set(thread.thread_id, thread);
  return [...byId.values()].sort((left, right) => (Date.parse(right.updated_at) || 0) - (Date.parse(left.updated_at) || 0) || right.thread_id.localeCompare(left.thread_id));
}

function activeThreadStorageKey(user: CurrentUser | null, draftId: string): string {
  return `${ACTIVE_THREAD_STORAGE_PREFIX}:${encodeURIComponent(storageIdentity(user))}:${encodeURIComponent(draftId)}`;
}

function readActiveThreadId(user: CurrentUser | null, draftId: string): string | undefined {
  try { return localStorage.getItem(activeThreadStorageKey(user, draftId))?.trim() || undefined; } catch { return undefined; }
}

function persistActiveThreadId(user: CurrentUser | null, draftId: string, threadId: string): void {
  try { localStorage.setItem(activeThreadStorageKey(user, draftId), threadId); } catch { /* Selection remains available in memory. */ }
}

function clearActiveThreadId(user: CurrentUser | null, draftId: string): void {
  try { localStorage.removeItem(activeThreadStorageKey(user, draftId)); } catch { /* Server-validated default remains available. */ }
}

function isExplicitUndoPrompt(prompt: string): boolean {
  return /^(?:(?:please|can you|could you|would you)\s+)*(?:undo|revert|roll back)(?:\s+(?:(?:that|the|my)\s+)?(?:(?:last|latest|previous)\s+)?(?:(?:assistant|agent|quote)\s+)?(?:change|edit|update|changes|edits)|\s+that)?(?:\s+please)?[.!?]*$/i.test(prompt.trim());
}


function latestRecommendationContext(messages: ConversationMessage[]): Record<string, unknown> {
  const recommendation = [...messages].reverse().find((message) => message.role === "assistant" && message.kind === "recommendation");
  return recommendation?.role === "assistant" && recommendation.kind === "recommendation" ? { ...recommendation.recommendation } : {};
}

function sanitizeQuotePlanForRole(plan: QuotePlan, role: ViewRole): QuotePlan {
  if (role !== "seller") return plan;
  return {
    ...plan,
    scenarios: plan.scenarios?.map((scenario) => ({
      ...scenario,
      recommendation: scenario.recommendation
        ? sanitizeRecommendationForRole(scenario.recommendation, role)
        : scenario.recommendation,
    })),
  };
}

function isRecommendation(value: unknown): value is Recommendation {
  if (!value || typeof value !== "object") return false;
  const record = value as Record<string, unknown>;
  return typeof record.summary === "string" && Array.isArray(record.items);
}

function isQuotePlan(value: unknown): value is QuotePlan {
  if (!value || typeof value !== "object") return false;
  const record = value as Record<string, unknown>;
  return typeof record.plan_id === "string"
    && typeof record.goal === "string"
    && typeof record.status === "string"
    && typeof record.revision === "number";
}

function makeId(prefix: string): string {
  return `${prefix}-${typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID() : `${Date.now()}-${Math.random()}`}`;
}

function humanize(value: string): string {
  return value.replaceAll("_", " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function isAbortError(cause: unknown): boolean {
  return cause instanceof DOMException && cause.name === "AbortError";
}

function publicError(cause: unknown, fallback: string): string {
  if (!(cause instanceof Error) || !cause.message) return fallback;
  if (/\{\s*"detail"/i.test(cause.message)) {
    try {
      const parsed = JSON.parse(cause.message) as { detail?: string };
      return parsed.detail || fallback;
    } catch { return fallback; }
  }
  return cause.message;
}

async function resolveDraftForAccount(
  user: CurrentUser | null,
  accountId: string,
  role: ViewRole,
): Promise<DraftOrder> {
  const persistedDraftId = readActiveDraftId(user, accountId);
  if (persistedDraftId) {
    try {
      const candidate = await api.getDraft(persistedDraftId, role);
      if (candidate.account_id === accountId) return candidate;
      clearActiveDraftId(user, accountId);
    } catch (cause) {
      if (!isDefinitiveStoredDraftMiss(cause)) throw cause;
      clearActiveDraftId(user, accountId);
    }
  }

  const resumable = await api.resumeDraft(accountId, role);
  return resumable.draft ?? await api.createDraft(accountId, role);
}

function isDefinitiveStoredDraftMiss(cause: unknown): boolean {
  return cause instanceof ApiError && [400, 403, 404, 409].includes(cause.status);
}

function storageIdentity(user: CurrentUser | null): string {
  return (user?.email || user?.username || "anonymous").trim().toLocaleLowerCase();
}

function activeDraftStorageKey(user: CurrentUser | null, accountId: string): string {
  return `${ACTIVE_DRAFT_STORAGE_PREFIX}:${encodeURIComponent(storageIdentity(user))}:${encodeURIComponent(accountId)}`;
}

function readActiveDraftId(user: CurrentUser | null, accountId: string): string | null {
  try {
    return localStorage.getItem(activeDraftStorageKey(user, accountId))?.trim() || null;
  } catch {
    return null;
  }
}

function persistActiveDraftId(user: CurrentUser | null, accountId: string, draftId: string): void {
  try {
    localStorage.setItem(activeDraftStorageKey(user, accountId), draftId);
  } catch {
    // The workspace remains usable when browser storage is disabled.
  }
}

function clearActiveDraftId(user: CurrentUser | null, accountId: string): void {
  try {
    localStorage.removeItem(activeDraftStorageKey(user, accountId));
  } catch {
    // The fallback resume path remains available when browser storage is disabled.
  }
}

function activeAccountStorageKey(user: CurrentUser | null): string {
  return `${ACTIVE_ACCOUNT_STORAGE_PREFIX}:${encodeURIComponent(storageIdentity(user))}`;
}

function readActiveAccountId(user: CurrentUser | null): string | null {
  try {
    return localStorage.getItem(activeAccountStorageKey(user))?.trim() || null;
  } catch {
    return null;
  }
}

function persistActiveAccountId(user: CurrentUser | null, accountId: string): void {
  try {
    localStorage.setItem(activeAccountStorageKey(user), accountId);
  } catch {
    // Account selection remains in memory when browser storage is disabled.
  }
}

function clearActiveAccountId(user: CurrentUser | null): void {
  try {
    localStorage.removeItem(activeAccountStorageKey(user));
  } catch {
    // Bootstrap's configured default account remains available.
  }
}
