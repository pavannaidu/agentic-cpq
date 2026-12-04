import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentProps } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, type AgentRequest } from "./api";
import type { AgentStreamEvent, DraftOrder, Evidence, QuotePlan, QuoteThread, ThreadHistoryPage, ThreadMessage, ViewRole } from "./types";

const mocks = vi.hoisted(() => ({
  bootstrap: vi.fn(),
  me: vi.fn(),
  createDraft: vi.fn(),
  createRevision: vi.fn(),
  undoAgentEdit: vi.fn(),
  saveDraft: vi.fn(),
  generateQuotePdf: vi.fn(),
  patchDraft: vi.fn(),
  resumeDraft: vi.fn(),
  getDraft: vi.fn(),
  threads: vi.fn(),
  thread: vi.fn(),
  createThread: vi.fn(),
  activePlan: vi.fn(),
  resumePlan: vi.fn(),
  selectPlanScenario: vi.fn(),
  cancelPlan: vi.fn(),
  confirmPlanApply: vi.fn(),
  agentQuery: vi.fn(),
  followups: vi.fn(),
  streamAgent: vi.fn(),
  realCopilot: false,
  historicalDraft: null as DraftOrder | null,
}));

vi.mock("./api", () => ({
  ApiError: class ApiError extends Error {
    constructor(message: string, readonly status: number) {
      super(message);
    }
  },
  api: {
    bootstrap: mocks.bootstrap,
    me: mocks.me,
    createDraft: mocks.createDraft,
    createRevision: mocks.createRevision,
    undoAgentEdit: mocks.undoAgentEdit,
    saveDraft: mocks.saveDraft,
    generateQuotePdf: mocks.generateQuotePdf,
    patchDraft: mocks.patchDraft,
    resumeDraft: mocks.resumeDraft,
    getDraft: mocks.getDraft,
    threads: mocks.threads,
    thread: mocks.thread,
    createThread: mocks.createThread,
    activePlan: mocks.activePlan,
    resumePlan: mocks.resumePlan,
    selectPlanScenario: mocks.selectPlanScenario,
    cancelPlan: mocks.cancelPlan,
    confirmPlanApply: mocks.confirmPlanApply,
    agentQuery: mocks.agentQuery,
    followups: mocks.followups,
  },
  streamAgent: mocks.streamAgent,
}));

vi.mock("./hooks/useCompactLayout", () => ({ useCompactLayout: () => true }));

vi.mock("./components/WorkspaceHeader", () => ({
  WorkspaceHeader: ({
    accountId,
    role,
    onRoleChange,
    onAccountChange,
    onNewQuote,
    newQuoteDisabled,
  }: {
    accountId: string;
    role: ViewRole;
    onRoleChange: (role: ViewRole) => void;
    onAccountChange: (accountId: string) => void;
    onNewQuote: () => void;
    newQuoteDisabled?: boolean;
  }) => (
    <div>
      <span data-testid="active-account">{accountId}</span>
      <span data-testid="active-role">{role}</span>
      <span data-testid="new-quote-disabled">{String(Boolean(newQuoteDisabled))}</span>
      <button type="button" disabled={newQuoteDisabled} onClick={onNewQuote}>New quote</button>
      <button type="button" onClick={() => onRoleChange("seller")}>Switch to seller</button>
      <button type="button" onClick={() => onAccountChange("account-2")}>Switch to account two</button>
    </div>
  ),
}));

vi.mock("./components/CopilotPanel", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./components/CopilotPanel")>();
  return {
    CopilotPanel: (props: ComponentProps<typeof actual.CopilotPanel>) => {
      if (mocks.realCopilot) return <actual.CopilotPanel {...props} />;
      const { messages, activePlan, onSubmit, onPlanConfirm, onPlanReload, onEvidence, undoAvailable, onUndo, onNewThread, onThreadSelect, newThreadDisabled, conversationThreadId, onEarlierMessages, historyHasMore, onOlderThreads, threadsHaveMore } = props;
      const answer = messages.find((message) => message.role === "assistant" && message.kind === "answer");
      const error = messages.find((message) => message.role === "assistant" && message.kind === "error");
      return (
        <div>
          <span data-testid="message-count">{messages.length}</span>
          <span data-testid="plan-status">{activePlan?.status ?? "none"}</span>
          <span data-testid="thread-id">{conversationThreadId ?? "none"}</span>
          <button type="button" disabled={newThreadDisabled} onClick={onNewThread}>New thread</button>
          <button type="button" onClick={() => onThreadSelect?.("thread-b")}>Switch to thread B</button>
          <button type="button" onClick={() => onThreadSelect?.("thread-a")}>Switch to thread A</button>
          {historyHasMore && <button type="button" onClick={onEarlierMessages}>Earlier messages</button>}
          {threadsHaveMore && <button type="button" onClick={onOlderThreads}>Older threads</button>}
          <div data-testid="conversation-copy">{messages.flatMap((message) => (
            message.role === "user" || message.kind === "answer"
              ? [<p key={message.id}>{message.content}</p>]
              : []
          ))}</div>
          <button type="button" onClick={() => void onSubmit("Show account performance")}>Ask Copilot</button>
          {activePlan?.status === "ready" && <button type="button" onClick={() => void onPlanConfirm?.()}>Confirm plan</button>}
          {activePlan?.status === "ready" && <button type="button" onClick={() => void onPlanReload?.()}>Reload plan</button>}
          {undoAvailable && <button type="button" onClick={() => void onUndo?.()}>Undo</button>}
          {answer?.role === "assistant" && answer.kind === "answer" && answer.evidence && (
            <button type="button" onClick={() => { if (answer.evidence) onEvidence(answer.evidence); }}>Open evidence</button>
          )}
          {error?.role === "assistant" && error.kind === "error" && (
            <div>
              <span>{error.content}</span>
              {error.retryPrompt && <button type="button" onClick={() => void onSubmit(error.retryPrompt ?? "")}>Retry</button>}
            </div>
          )}
        </div>
      );
    },
  };
});

vi.mock("./components/QuotePanel", () => ({
  QuotePanel: ({ draft, busy, agentBusy, dirty, onCreateRevision, onSend, onQuantity, onSalesChanged }: { draft: DraftOrder | null; busy?: boolean; agentBusy?: boolean; dirty?: boolean; onCreateRevision: () => Promise<void>; onSend: () => Promise<void>; onQuantity: (line: DraftOrder["line_items"][number], quantity: number) => Promise<void>; onSalesChanged?: (draft: DraftOrder) => void }) => (
    <div>
      <span data-testid="draft-id">{draft?.draft_order_id}</span>
      <span data-testid="draft-status">{draft?.status}</span>
      <span data-testid="draft-version">{draft?.version}</span>
      <span data-testid="quote-write-busy">{String(Boolean(busy))}</span>
      <span data-testid="quote-agent-busy">{String(Boolean(agentBusy))}</span>
      <span data-testid="quote-dirty">{String(Boolean(dirty))}</span>
      <span data-testid="draft-revision">{draft?.revision_number}</span>
      <span data-testid="draft-line-count">{draft?.line_items.length ?? 0}</span>
      <span data-testid="draft-parent">{draft?.parent_draft_order_id ?? "none"}</span>
      <span data-testid="draft-source">{draft?.source_quote_id ?? "none"}</span>
      <span data-testid="approval-status">{draft?.approval?.status ?? "none"}</span>
      {draft && draft.status !== "quote-created" && <button type="button" onClick={() => void onSend()}>Finalize quote test action</button>}
      {draft?.line_items[0] && <button type="button" onClick={() => void onQuantity(draft.line_items[0], draft.line_items[0].quantity + 1)}>Change quantity test action</button>}
      {draft && onSalesChanged && <button type="button" onClick={() => onSalesChanged({ ...draft, approval: { status: "pending", required_role: "vp", can_request: false, can_decide: false } })}>Record pending approval test action</button>}
      {draft?.status === "quote-created" && <button type="button" onClick={() => void onCreateRevision()}>Create new version</button>}
    </div>
  ),
}));
vi.mock("./components/EvidencePanel", () => ({
  EvidencePanel: ({ open, evidence }: { open: boolean; evidence: Evidence | null }) => open
    ? <div data-testid="evidence-panel">{evidence?.sql}</div>
    : null,
}));
vi.mock("./components/HistoryPanel", () => ({
  HistoryPanel: ({ onLoadDraft }: { onLoadDraft: (draft: DraftOrder) => Promise<void> }) => (
    <button type="button" onClick={() => void onLoadDraft(mocks.historicalDraft ?? {
      draft_order_id: "draft-history",
      account_id: "account-1",
      status: "saved",
      line_items: [],
      subtotal: 0,
      grand_total: 0,
      version: 3,
      revision_number: 1,
    })}>Load historical quote</button>
  ),
}));
vi.mock("./components/ProductDialog", () => ({ ProductDialog: () => null }));

import App from "./App";

const MANAGER_DRAFT: DraftOrder = {
  draft_order_id: "draft-1",
  account_id: "account-1",
  status: "draft",
  line_items: [],
  subtotal: 0,
  grand_total: 0,
  version: 17,
};

const SELLER_DRAFT: DraftOrder = {
  ...MANAGER_DRAFT,
  version: 18,
};

const QUOTE_LINE = {
  sku: "IMAGING-CHAIR",
  title: "Imaging Chair",
  category: "Imaging",
  quantity: 1,
  unit_price: 12_500,
  total_price: 12_500,
};

const WORKING_DRAFT: DraftOrder = {
  ...MANAGER_DRAFT,
  draft_order_id: "draft-working",
  line_items: [QUOTE_LINE],
  subtotal: 12_500,
  grand_total: 12_500,
  revision_number: 1,
};

const NEW_BLANK_DRAFT: DraftOrder = {
  ...MANAGER_DRAFT,
  draft_order_id: "draft-new-blank",
  version: 1,
  revision_number: 1,
  parent_draft_order_id: null,
  source_quote_id: null,
};

const ACTIVE_DRAFT_STORAGE_KEY = "agentic-cpq-active-draft:v1:manager:account-1";
const ACTIVE_ACCOUNT_STORAGE_KEY = "agentic-cpq-active-account:v1:manager";

const storageState = new Map<string, string>();
const storageMock: Storage = {
  get length() { return storageState.size; },
  clear: () => storageState.clear(),
  getItem: (key) => storageState.get(key) ?? null,
  key: (index) => [...storageState.keys()][index] ?? null,
  removeItem: (key) => { storageState.delete(key); },
  setItem: (key, value) => { storageState.set(key, String(value)); },
};

function quotePlan(status: QuotePlan["status"]): QuotePlan {
  return {
    plan_id: "plan-1",
    account_id: "account-1",
    draft_order_id: "draft-1",
    base_draft_version: 17,
    revision: 2,
    goal: "Build an imaging quote",
    status,
    scenarios: [],
    action_proposal: status === "ready" ? {
      proposal_id: "proposal-1",
      action_type: "apply_scenario",
      summary: "Apply the selected quote",
      draft_version: 17,
      plan_revision: 2,
      idempotency_key: "idem-1",
      confirmation: {
        token: "token-1",
        token_id: "token-id-1",
        idempotency_key: "idem-1",
        expires_at: "2099-09-14T20:00:00Z",
      },
    } : null,
  };
}

function deferred<T>() {
  let resolve!: (value: T | PromiseLike<T>) => void;
  let reject!: (cause: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

const THREADS: QuoteThread[] = ["a", "b", "c"].map((letter) => ({ thread_id: `thread-${letter}`, draft_order_id: "draft-1", title: `Quote conversation ${letter.toUpperCase()}`, created_by: null, created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-01T00:00:00Z", message_count: letter === "a" ? 2 : 0 }));
function threadPage(threadId: string, messages: ThreadMessage[] = [], overrides: Partial<ThreadHistoryPage> = {}): ThreadHistoryPage {
  return { thread: THREADS.find((thread) => thread.thread_id === threadId) ?? { ...THREADS[0], thread_id: threadId }, messages, has_more: false, next_before_id: null, ...overrides };
}

function configureQuoteThreads() {
  mocks.createDraft.mockResolvedValue({ ...MANAGER_DRAFT, conversation_thread_id: "thread-a" });
  mocks.threads.mockResolvedValue({ items: THREADS.slice(0, 2), has_more: false, next_before_id: null });
  mocks.thread.mockImplementation(async (_draftId: string, threadId: string) => threadPage(threadId, threadId === "thread-a" ? [{ id: 1, role: "user", content: "Original scope" }, { id: 2, role: "assistant", content: "Original response" }] : []));
  mocks.createThread.mockResolvedValue({ thread: THREADS[1] });
}

describe("App role-scoped agent state", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.realCopilot = false;
    mocks.historicalDraft = null;
    storageState.clear();
    vi.stubGlobal("localStorage", storageMock);
    mocks.bootstrap.mockResolvedValue({
      default_account_id: "account-1",
      accounts: [{ account_id: "account-1", name: "River Dental" }],
      sample_prompts: [],
      source_freshness: [],
      product_snapshot: [],
    });
    mocks.me.mockResolvedValue({
      username: "Manager",
      authenticated: true,
      allowed_views: ["seller", "manager"],
      default_view: "manager",
      execution_identity: "service_principal",
    });
    mocks.createDraft.mockResolvedValue(MANAGER_DRAFT);
    mocks.saveDraft.mockResolvedValue({ ...MANAGER_DRAFT, status: "saved" });
    mocks.resumeDraft.mockResolvedValue({ draft: null });
    mocks.activePlan.mockResolvedValue(null);
    mocks.threads.mockResolvedValue({ items: [], has_more: false, next_before_id: null });
    mocks.thread.mockResolvedValue({ thread: { thread_id: "thread-b", draft_order_id: "draft-1", title: "New thread", created_by: null, created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-01T00:00:00Z", message_count: 0 }, messages: [], has_more: false, next_before_id: null });
    mocks.createThread.mockResolvedValue({ thread: { thread_id: "thread-new" } });
    mocks.agentQuery.mockRejectedValue(new Error("Agent query fallback should not run in this test."));
    mocks.followups.mockResolvedValue({ suggestions: [] });
    mocks.streamAgent.mockImplementation(async (_request, _signal, onEvent) => {
      onEvent({
        event: "conversation",
        data: {
          answer: "Manager-only account analysis",
          sql: "select manager_margin from governed_sales",
          conversation_id: "manager-conversation",
        },
      });
    });
  });

  describe("quote conversation threads", () => {
    it("loads the remembered shared thread and sends its identity with the next request", async () => {
      const user = userEvent.setup();
      configureQuoteThreads();
      storageState.set("agentic-cpq-active-thread:v1:manager:draft-1", "thread-b");
      render(<App />);
      await waitFor(() => expect(screen.getByTestId("thread-id")).toHaveTextContent("thread-b"));
      await waitFor(() => expect(mocks.activePlan).toHaveBeenCalledWith("draft-1", "manager", "thread-b"));
      await user.click(screen.getByRole("button", { name: "Ask Copilot" }));
      await waitFor(() => expect(mocks.streamAgent).toHaveBeenCalled());
      expect(mocks.streamAgent.mock.calls[0][0]).toMatchObject({ draft_order_id: "draft-1", conversation_thread_id: "thread-b", conversation_history: [] });
      expect(mocks.createDraft).toHaveBeenCalledOnce();
      expect(screen.getByTestId("draft-version")).toHaveTextContent("17");
    });

    it("starts a separate thread during a run and ignores every late event from the old thread", async () => {
      const user = userEvent.setup();
      configureQuoteThreads();
      const pending = deferred<void>();
      let oldSignal!: AbortSignal;
      let emit!: (event: AgentStreamEvent) => void;
      mocks.streamAgent.mockImplementation((_request, signal, onEvent) => { oldSignal = signal; emit = onEvent; return pending.promise; });
      render(<App />);
      await waitFor(() => expect(screen.getByTestId("conversation-copy")).toHaveTextContent("Original response"));
      await user.click(screen.getByRole("button", { name: "Ask Copilot" }));
      expect(screen.getByTestId("quote-agent-busy")).toHaveTextContent("true");
      expect(screen.getByRole("button", { name: "New thread" })).toBeEnabled();
      await user.click(screen.getByRole("button", { name: "New thread" }));
      await waitFor(() => expect(screen.getByTestId("thread-id")).toHaveTextContent("thread-b"));
      expect(oldSignal.aborted).toBe(true);
      expect(mocks.createThread).toHaveBeenCalledWith("draft-1", "manager");
      expect(screen.getByTestId("message-count")).toHaveTextContent("0");
      expect(screen.getByRole("button", { name: "New thread" })).toBeDisabled();
      await act(async () => { emit({ event: "conversation", data: { answer: "Late thread A answer" } }); emit({ event: "plan", data: quotePlan("ready") }); pending.resolve(); await pending.promise; });
      expect(screen.getByTestId("conversation-copy")).not.toHaveTextContent("Late thread A answer");
      expect(screen.getByTestId("plan-status")).toHaveTextContent("none");
      expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-1");
      expect(screen.getByTestId("draft-version")).toHaveTextContent("17");
      expect(mocks.createDraft).toHaveBeenCalledOnce();
      expect(storageState.get("agentic-cpq-active-thread:v1:manager:draft-1")).toBe("thread-b");
    });

    it("falls back from a stale remembered thread only after server validation", async () => {
      configureQuoteThreads();
      storageState.set("agentic-cpq-active-thread:v1:manager:draft-1", "removed-thread");
      mocks.thread.mockImplementation(async (_draftId: string, threadId: string) => { if (threadId === "removed-thread") throw new ApiError("Thread not found", 404); return threadPage(threadId); });
      render(<App />);
      await waitFor(() => expect(screen.getByTestId("thread-id")).toHaveTextContent("thread-a"));
      expect(mocks.thread).toHaveBeenCalledWith("draft-1", "removed-thread", "manager");
      expect(mocks.thread).toHaveBeenCalledWith("draft-1", "thread-a", "manager");
      expect(storageState.get("agentic-cpq-active-thread:v1:manager:draft-1")).toBe("thread-a");
    });

    it("can restore a valid older thread outside the first list page", async () => {
      configureQuoteThreads();
      mocks.threads.mockResolvedValue({ items: [THREADS[0]], has_more: true, next_before_id: "thread-a" });
      storageState.set("agentic-cpq-active-thread:v1:manager:draft-1", "thread-b");
      render(<App />);
      await waitFor(() => expect(screen.getByTestId("thread-id")).toHaveTextContent("thread-b"));
      expect(mocks.thread).toHaveBeenCalledWith("draft-1", "thread-b", "manager");
    });

    it("never paints default-thread history while a secondary thread reloads for another role", async () => {
      const user = userEvent.setup();
      configureQuoteThreads();
      const sellerThread = deferred<ThreadHistoryPage>();
      storageState.set("agentic-cpq-active-thread:v1:manager:draft-1", "thread-b");
      mocks.thread.mockImplementation(async (_draftId: string, threadId: string, viewRole: ViewRole) => viewRole === "seller"
        ? sellerThread.promise
        : threadPage(threadId, [{ id: 10, role: "assistant", content: "Secondary thread manager reply" }]));
      mocks.getDraft.mockResolvedValueOnce({
        ...SELLER_DRAFT,
        conversation_thread_id: "thread-a",
        conversation_history: [{ role: "assistant", content: "Default-thread legacy reply" }],
      });
      render(<App />);
      await waitFor(() => expect(screen.getByTestId("conversation-copy")).toHaveTextContent("Secondary thread manager reply"));

      await user.click(screen.getByRole("button", { name: "Switch to seller" }));
      await waitFor(() => expect(mocks.thread).toHaveBeenCalledWith("draft-1", "thread-b", "seller"));
      expect(screen.getByTestId("active-role")).toHaveTextContent("seller");
      expect(screen.getByTestId("conversation-copy")).not.toHaveTextContent("Default-thread legacy reply");
      expect(screen.getByTestId("conversation-copy")).not.toHaveTextContent("Secondary thread manager reply");

      await act(async () => sellerThread.resolve(threadPage("thread-b", [{ id: 10, role: "assistant", content: "Secondary thread seller reply" }])));
      await waitFor(() => expect(screen.getByTestId("conversation-copy")).toHaveTextContent("Secondary thread seller reply"));
      expect(screen.getByTestId("thread-id")).toHaveTextContent("thread-b");
      expect(screen.getByTestId("conversation-copy")).not.toHaveTextContent("Default-thread legacy reply");
      expect(storageState.get("agentic-cpq-active-thread:v1:manager:draft-1")).toBe("thread-b");
    });

    it("loads earlier messages separately from older thread pages", async () => {
      const user = userEvent.setup();
      configureQuoteThreads();
      mocks.threads.mockResolvedValueOnce({ items: [THREADS[0]], has_more: true, next_before_id: "thread-a" }).mockResolvedValue({ items: [THREADS[1]], has_more: false, next_before_id: null });
      mocks.thread.mockImplementation(async (_draftId: string, threadId: string, _role: ViewRole, beforeId?: number) => beforeId === 51
        ? threadPage(threadId, [{ id: 1, role: "user", content: "First saved question" }])
        : threadPage(threadId, [{ id: 51, role: "assistant", content: "Latest saved answer" }], { has_more: true, next_before_id: 51 }));
      render(<App />);
      await waitFor(() => expect(screen.getByTestId("conversation-copy")).toHaveTextContent("Latest saved answer"));
      await user.click(screen.getByRole("button", { name: "Earlier messages" }));
      await waitFor(() => expect(screen.getByTestId("conversation-copy")).toHaveTextContent("First saved question"));
      expect(mocks.thread).toHaveBeenCalledWith("draft-1", "thread-a", "manager", 51);
      expect(screen.queryByRole("button", { name: "Earlier messages" })).not.toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "Older threads" }));
      await waitFor(() => expect(mocks.threads).toHaveBeenCalledWith("draft-1", "manager", "thread-a"));
      expect(screen.getByTestId("message-count")).toHaveTextContent("2");
      expect(screen.getByTestId("draft-version")).toHaveTextContent("17");
    });

    it("keeps the new-quote checkpoint warning for a plan in another thread", async () => {
      const user = userEvent.setup();
      configureQuoteThreads();
      mocks.createDraft.mockResolvedValue({ ...MANAGER_DRAFT, conversation_thread_id: "thread-a", has_active_plan: true, active_plan_thread_id: "thread-a" });
      storageState.set("agentic-cpq-active-thread:v1:manager:draft-1", "thread-b");
      mocks.thread.mockImplementation(async (_draftId: string, threadId: string) => threadPage(threadId, [], { has_active_plan: true, active_plan_thread_id: "thread-a" }));
      render(<App />);
      await waitFor(() => expect(mocks.activePlan).toHaveBeenCalledWith("draft-1", "manager", "thread-b"));
      expect(screen.getByTestId("plan-status")).toHaveTextContent("none");
      expect(screen.getByRole("button", { name: "New thread" })).toBeDisabled();
      expect(screen.getByRole("button", { name: "New quote" })).toBeEnabled();
      await user.click(screen.getByRole("button", { name: "New quote" }));
      expect(screen.getByRole("alertdialog")).toHaveTextContent("Start a new quote?");
    });

    it("refreshes a detached planning run in its originating thread without a new invocation", async () => {
      configureQuoteThreads();
      mocks.activePlan.mockResolvedValueOnce(quotePlan("planning")).mockResolvedValue(quotePlan("ready"));
      vi.useFakeTimers();
      try {
        render(<App />);
        await act(async () => { await Promise.resolve(); await Promise.resolve(); });
        expect(screen.getByTestId("plan-status")).toHaveTextContent("planning");
        mocks.thread.mockResolvedValue(threadPage("thread-a", [{ id: 3, role: "assistant", content: "Detached run completed" }]));
        await act(async () => { await vi.advanceTimersByTimeAsync(4000); });
        expect(screen.getByTestId("plan-status")).toHaveTextContent("ready");
        expect(screen.getByTestId("conversation-copy")).toHaveTextContent("Detached run completed");
        expect(mocks.streamAgent).not.toHaveBeenCalled();
      } finally { vi.useRealTimers(); }
    });
  });

  it("keeps the Databricks attribution in the global footer", async () => {
    render(<App />);

    await waitFor(() => expect(screen.getByTestId("active-role")).toHaveTextContent("manager"));
    expect(mocks.activePlan).toHaveBeenCalledWith("draft-1", "manager");
    expect(screen.getByRole("contentinfo", { name: "Platform attribution" })).toHaveTextContent(
      "Powered by Databricks",
    );
  });

  it("allows a versioned manual edit while Genie runs without letting its late result replace the edit", async () => {
    let finishRequest!: () => void;
    mocks.resumeDraft.mockResolvedValueOnce({ draft: WORKING_DRAFT });
    mocks.patchDraft.mockResolvedValueOnce({
      ...WORKING_DRAFT,
      version: 18,
      line_items: [{ ...QUOTE_LINE, quantity: 2 }],
    });
    mocks.streamAgent.mockImplementationOnce(async (_request, _signal, onEvent) => {
      await new Promise<void>((resolve) => { finishRequest = resolve; });
      onEvent({ event: "plan", data: { ...quotePlan("ready"), draft_order_id: WORKING_DRAFT.draft_order_id } });
    });
    render(<App />);
    await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-working"));
    fireEvent.click(screen.getByRole("button", { name: "Ask Copilot" }));
    await waitFor(() => expect(screen.getByTestId("quote-agent-busy")).toHaveTextContent("true"));

    expect(screen.getByTestId("quote-write-busy")).toHaveTextContent("false");
    fireEvent.click(screen.getByRole("button", { name: "Change quantity test action" }));
    await waitFor(() => expect(screen.getByTestId("draft-version")).toHaveTextContent("18"));
    expect(mocks.patchDraft).toHaveBeenCalledWith("draft-working", [{ ...QUOTE_LINE, quantity: 2 }], "manager", 17);
    expect(screen.getByTestId("quote-agent-busy")).toHaveTextContent("true");
    fireEvent.click(screen.getByRole("button", { name: "Finalize quote test action" }));
    expect(mocks.generateQuotePdf).not.toHaveBeenCalled();

    await act(async () => finishRequest());
    expect(screen.getByTestId("draft-version")).toHaveTextContent("18");
    expect(screen.getByTestId("quote-agent-busy")).toHaveTextContent("false");
  });

  it("keeps the current quote selected while a manual write is pending", async () => {
    let finishEdit!: (order: DraftOrder) => void;
    mocks.resumeDraft.mockResolvedValueOnce({ draft: WORKING_DRAFT });
    mocks.patchDraft.mockReturnValueOnce(new Promise((resolve) => { finishEdit = resolve; }));
    render(<App />);
    await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-working"));
    fireEvent.click(screen.getByRole("button", { name: "Change quantity test action" }));
    await waitFor(() => expect(screen.getByTestId("quote-write-busy")).toHaveTextContent("true"));
    fireEvent.click(screen.getByRole("button", { name: "Load historical quote" }));
    fireEvent.click(screen.getByRole("button", { name: "Switch to account two" }));
    fireEvent.click(screen.getByRole("button", { name: "Switch to seller" }));
    expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-working");
    expect(screen.getByTestId("active-account")).toHaveTextContent("account-1");
    expect(screen.getByTestId("active-role")).toHaveTextContent("manager");
    expect(mocks.resumeDraft).toHaveBeenCalledOnce();
    expect(mocks.getDraft).not.toHaveBeenCalled();
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();

    await act(async () => finishEdit({ ...WORKING_DRAFT, version: 18, line_items: [{ ...QUOTE_LINE, quantity: 2 }] }));
    expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-working");
    expect(screen.getByTestId("draft-version")).toHaveTextContent("18");
  });

  it("drops old Genie events when another quote is loaded from History", async () => {
    let finishRequest!: () => void;
    let signal!: AbortSignal;
    mocks.resumeDraft.mockResolvedValueOnce({ draft: WORKING_DRAFT });
    mocks.streamAgent.mockImplementationOnce(async (_request, requestSignal, onEvent) => {
      signal = requestSignal;
      await new Promise<void>((resolve) => { finishRequest = resolve; });
      onEvent({ event: "conversation", data: { answer: "Old quote answer" } });
    });
    render(<App />);
    await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-working"));
    fireEvent.click(screen.getByRole("button", { name: "Ask Copilot" }));
    await waitFor(() => expect(screen.getByTestId("quote-agent-busy")).toHaveTextContent("true"));
    fireEvent.click(screen.getByRole("button", { name: "Load historical quote" }));
    await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-history"));
    expect(signal.aborted).toBe(true);
    await act(async () => finishRequest());
    expect(screen.queryByText("Old quote answer")).not.toBeInTheDocument();
    expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-history");
    expect(screen.getByTestId("quote-agent-busy")).toHaveTextContent("false");
  });

  it("waits for initial quote loading to complete before accepting account or role switches", async () => {
    const initialPlan = deferred<QuotePlan | null>();
    mocks.resumeDraft.mockResolvedValueOnce({ draft: WORKING_DRAFT });
    mocks.activePlan.mockReturnValueOnce(initialPlan.promise);
    render(<App />);
    await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-working"));
    expect(screen.getByTestId("active-role")).toHaveTextContent("manager");
    expect(screen.getByTestId("new-quote-disabled")).toHaveTextContent("true");

    fireEvent.click(screen.getByRole("button", { name: "Switch to account two" }));
    fireEvent.click(screen.getByRole("button", { name: "Switch to seller" }));
    expect(mocks.resumeDraft).toHaveBeenCalledOnce();
    expect(mocks.getDraft).not.toHaveBeenCalled();
    expect(screen.getByTestId("active-account")).toHaveTextContent("account-1");
    expect(screen.getByTestId("active-role")).toHaveTextContent("manager");

    await act(async () => initialPlan.resolve(null));
    expect(screen.getByTestId("new-quote-disabled")).toHaveTextContent("false");
  });

  it("detaches Genie before loading another account and ignores old events during the fetch", async () => {
    const oldRequest = deferred<void>();
    const destination = deferred<{ draft: DraftOrder }>();
    let oldSignal!: AbortSignal;
    let emitOld!: (event: AgentStreamEvent) => void;
    const nextDraft: DraftOrder = {
      ...WORKING_DRAFT, draft_order_id: "draft-account-2", account_id: "account-2", status: "saved", version: 30,
      conversation_history: [{ role: "assistant", content: "Lakeside account context." }],
    };
    mocks.bootstrap.mockResolvedValueOnce({
      default_account_id: "account-1",
      accounts: [{ account_id: "account-1", name: "River Dental" }, { account_id: "account-2", name: "Lakeside Dental" }],
      sample_prompts: [], source_freshness: [], product_snapshot: [],
    });
    mocks.resumeDraft.mockResolvedValueOnce({ draft: WORKING_DRAFT }).mockReturnValueOnce(destination.promise);
    mocks.streamAgent.mockImplementationOnce(async (_request, signal, onEvent) => {
      oldSignal = signal;
      emitOld = onEvent;
      onEvent({ event: "plan", data: { ...quotePlan("planning"), draft_order_id: "draft-working" } });
      await oldRequest.promise;
    });
    render(<App />);
    await waitFor(() => expect(screen.getByTestId("new-quote-disabled")).toHaveTextContent("false"));
    fireEvent.click(screen.getByRole("button", { name: "Ask Copilot" }));
    await waitFor(() => expect(screen.getByTestId("plan-status")).toHaveTextContent("planning"));

    fireEvent.click(screen.getByRole("button", { name: "Switch to account two" }));
    await waitFor(() => expect(mocks.resumeDraft).toHaveBeenLastCalledWith("account-2", "manager"));
    expect(oldSignal.aborted).toBe(true);
    expect(screen.getByTestId("active-account")).toHaveTextContent("account-1");
    expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-working");
    expect(screen.getByTestId("quote-agent-busy")).toHaveTextContent("false");
    expect(screen.getByTestId("plan-status")).toHaveTextContent("none");
    act(() => {
      emitOld({ event: "conversation", data: { answer: "Late River-only account analysis" } });
      emitOld({ event: "plan", data: quotePlan("ready") });
    });
    expect(screen.queryByText("Late River-only account analysis")).not.toBeInTheDocument();
    expect(screen.getByTestId("plan-status")).toHaveTextContent("none");

    await act(async () => destination.resolve({ draft: nextDraft }));
    expect(screen.getByTestId("active-account")).toHaveTextContent("account-2");
    expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-account-2");
    expect(screen.getByText("Lakeside account context.")).toBeInTheDocument();
    expect(storageState.get(ACTIVE_ACCOUNT_STORAGE_KEY)).toBe("account-2");
    await act(async () => oldRequest.resolve(undefined));
    expect(mocks.agentQuery).not.toHaveBeenCalled();
    expect(screen.queryByText(/Request canceled/)).not.toBeInTheDocument();
  });

  it("retains the current account and quote when a switch fails without leaving detached planning progress", async () => {
    const oldRequest = deferred<void>();
    const destination = deferred<{ draft: DraftOrder }>();
    let oldSignal!: AbortSignal;
    mocks.resumeDraft.mockResolvedValueOnce({ draft: WORKING_DRAFT }).mockReturnValueOnce(destination.promise);
    mocks.streamAgent.mockImplementationOnce(async (_request, signal, onEvent) => {
      oldSignal = signal;
      onEvent({ event: "plan", data: { ...quotePlan("planning"), draft_order_id: "draft-working" } });
      await oldRequest.promise;
    });
    render(<App />);
    await waitFor(() => expect(screen.getByTestId("new-quote-disabled")).toHaveTextContent("false"));
    fireEvent.click(screen.getByRole("button", { name: "Ask Copilot" }));
    await waitFor(() => expect(screen.getByTestId("plan-status")).toHaveTextContent("planning"));
    fireEvent.click(screen.getByRole("button", { name: "Switch to account two" }));
    await waitFor(() => expect(mocks.resumeDraft).toHaveBeenLastCalledWith("account-2", "manager"));
    await act(async () => destination.reject(new Error("Lakeside is temporarily unavailable.")));

    expect(oldSignal.aborted).toBe(true);
    expect(screen.getByTestId("active-account")).toHaveTextContent("account-1");
    expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-working");
    expect(screen.getByTestId("draft-version")).toHaveTextContent("17");
    expect(screen.getByTestId("quote-dirty")).toHaveTextContent("false");
    expect(screen.getByTestId("plan-status")).toHaveTextContent("none");
    expect(screen.getByTestId("quote-write-busy")).toHaveTextContent("false");
    expect(storageState.get(ACTIVE_ACCOUNT_STORAGE_KEY)).toBe("account-1");
    fireEvent.click(screen.getByRole("button", { name: "Ask Copilot" }));
    await waitFor(() => expect(mocks.streamAgent).toHaveBeenCalledTimes(2));
    expect(mocks.streamAgent.mock.calls[1][0]).toMatchObject({ account_id: "account-1", draft_order_id: "draft-working" });
    await act(async () => oldRequest.resolve(undefined));
    expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-working");
  });

  it("hands a running manager request to the seller view without leaking results or letting old cleanup stop the next request", async () => {
    const oldRequest = deferred<void>();
    const newRequest = deferred<void>();
    const sellerProjection = deferred<DraftOrder>();
    let oldSignal!: AbortSignal;
    let emitOld!: (event: AgentStreamEvent) => void;
    const sellerDraft = { ...WORKING_DRAFT, version: 18 };
    mocks.resumeDraft.mockResolvedValueOnce({ draft: WORKING_DRAFT });
    mocks.getDraft.mockReturnValueOnce(sellerProjection.promise);
    mocks.activePlan.mockResolvedValueOnce(null).mockResolvedValueOnce({ ...quotePlan("planning"), draft_order_id: "draft-working" });
    mocks.streamAgent
      .mockImplementationOnce(async (_request, signal, onEvent) => {
        oldSignal = signal;
        emitOld = onEvent;
        onEvent({ event: "plan", data: { ...quotePlan("planning"), draft_order_id: "draft-working" } });
        await oldRequest.promise;
      })
      .mockImplementationOnce(async (_request, _signal, onEvent) => {
        await newRequest.promise;
        onEvent({ event: "conversation", data: { answer: "Seller-safe account summary." } });
      });
    render(<App />);
    await waitFor(() => expect(screen.getByTestId("new-quote-disabled")).toHaveTextContent("false"));
    fireEvent.click(screen.getByRole("button", { name: "Ask Copilot" }));
    await waitFor(() => expect(screen.getByTestId("quote-agent-busy")).toHaveTextContent("true"));
    fireEvent.click(screen.getByRole("button", { name: "Switch to seller" }));
    await waitFor(() => expect(mocks.getDraft).toHaveBeenCalledWith("draft-working", "seller"));
    expect(oldSignal.aborted).toBe(true);
    expect(screen.getByTestId("active-role")).toHaveTextContent("manager");
    expect(screen.getByTestId("draft-version")).toHaveTextContent("17");
    act(() => emitOld({ event: "conversation", data: { answer: "Private manager margin result", sql: "select supplier_cost" } }));
    expect(screen.queryByText("Private manager margin result")).not.toBeInTheDocument();

    await act(async () => sellerProjection.resolve(sellerDraft));
    expect(screen.getByTestId("active-role")).toHaveTextContent("seller");
    expect(screen.getByTestId("draft-version")).toHaveTextContent("18");
    expect(screen.getByTestId("plan-status")).toHaveTextContent("none");
    expect(screen.getByTestId("quote-agent-busy")).toHaveTextContent("false");
    fireEvent.click(screen.getByRole("button", { name: "Ask Copilot" }));
    await waitFor(() => expect(mocks.streamAgent).toHaveBeenCalledTimes(2));
    expect(mocks.streamAgent.mock.calls[1][0]).toMatchObject({
      view_role: "seller", expected_revision: 18, conversation_history: [], genie_conversation_id: null,
    });
    expect(screen.getByTestId("quote-agent-busy")).toHaveTextContent("true");
    await act(async () => oldRequest.reject(new DOMException("Aborted", "AbortError")));
    expect(screen.getByTestId("quote-agent-busy")).toHaveTextContent("true");
    expect(screen.queryByText(/Request canceled/)).not.toBeInTheDocument();
    await act(async () => newRequest.resolve(undefined));
    expect(screen.getByText("Seller-safe account summary.")).toBeInTheDocument();
    expect(screen.getByTestId("quote-agent-busy")).toHaveTextContent("false");
  });

  it("keeps Genie running when a dirty account switch is declined and preserves the checkpoint through a role change", async () => {
    const oldRequest = deferred<void>();
    let oldSignal!: AbortSignal;
    const edited = { ...WORKING_DRAFT, version: 18, line_items: [{ ...QUOTE_LINE, quantity: 2 }] };
    mocks.resumeDraft.mockResolvedValueOnce({ draft: WORKING_DRAFT });
    mocks.patchDraft.mockResolvedValueOnce(edited);
    mocks.getDraft.mockResolvedValueOnce(edited);
    mocks.streamAgent.mockImplementationOnce(async (_request, signal) => {
      oldSignal = signal;
      await oldRequest.promise;
    });
    render(<App />);
    await waitFor(() => expect(screen.getByTestId("new-quote-disabled")).toHaveTextContent("false"));
    fireEvent.click(screen.getByRole("button", { name: "Ask Copilot" }));
    await waitFor(() => expect(screen.getByTestId("quote-agent-busy")).toHaveTextContent("true"));
    fireEvent.click(screen.getByRole("button", { name: "Change quantity test action" }));
    await waitFor(() => expect(screen.getByTestId("quote-dirty")).toHaveTextContent("true"));
    fireEvent.click(screen.getByRole("button", { name: "Switch to account two" }));
    expect(screen.getByRole("alertdialog", { name: "Switch before saving to history?" })).toBeInTheDocument();
    expect(oldSignal.aborted).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Keep editing" }));
    expect(oldSignal.aborted).toBe(false);
    expect(screen.getByTestId("quote-agent-busy")).toHaveTextContent("true");
    expect(mocks.resumeDraft).toHaveBeenCalledOnce();

    fireEvent.click(screen.getByRole("button", { name: "Switch to seller" }));
    await waitFor(() => expect(screen.getByTestId("active-role")).toHaveTextContent("seller"));
    expect(oldSignal.aborted).toBe(true);
    expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-working");
    expect(screen.getByTestId("draft-status")).toHaveTextContent("draft");
    expect(screen.getByTestId("quote-dirty")).toHaveTextContent("true");
    await act(async () => oldRequest.resolve(undefined));
    expect(screen.getByTestId("quote-agent-busy")).toHaveTextContent("false");
  });

  it("turns an empty Genie response into a retryable error", async () => {
    mocks.streamAgent
      .mockImplementationOnce(async (_request, _signal, onEvent) => {
        onEvent({ event: "conversation", data: { answer: "   " } });
      })
      .mockImplementationOnce(async (_request, _signal, onEvent) => {
        onEvent({ event: "conversation", data: { answer: "Quote updated." } });
      });
    render(<App />);

    await waitFor(() => expect(screen.getByTestId("active-role")).toHaveTextContent("manager"));
    fireEvent.click(screen.getByRole("button", { name: "Ask Copilot" }));

    expect(await screen.findByText("Genie didn't return a usable response. Try again.")).toBeInTheDocument();
    expect(screen.queryByText("No answer was returned.")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(mocks.streamAgent).toHaveBeenCalledTimes(2));
    const firstRequest = mocks.streamAgent.mock.calls[0]?.[0] as AgentRequest;
    const retryRequest = mocks.streamAgent.mock.calls[1]?.[0] as AgentRequest;
    expect(firstRequest.invocation_id).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i);
    expect(retryRequest.invocation_id).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i);
    expect(retryRequest.invocation_id).not.toBe(firstRequest.invocation_id);
  });

  it("keeps manager context until the seller projection succeeds, then clears all scoped conversation state", async () => {
    let resolveSellerDraft: (draft: DraftOrder) => void = () => undefined;
    mocks.getDraft.mockReturnValueOnce(new Promise<DraftOrder>((resolve) => { resolveSellerDraft = resolve; }));
    render(<App />);

    await waitFor(() => expect(screen.getByTestId("active-role")).toHaveTextContent("manager"));
    fireEvent.click(screen.getByRole("button", { name: "Ask Copilot" }));
    await waitFor(() => expect(screen.getByTestId("message-count")).toHaveTextContent("2"));
    expect((mocks.streamAgent.mock.calls[0]?.[0] as AgentRequest).expected_revision).toBe(17);

    fireEvent.click(screen.getByRole("button", { name: "Open evidence" }));
    expect(screen.getByTestId("evidence-panel")).toHaveTextContent("manager_margin");

    fireEvent.click(screen.getByRole("button", { name: "Switch to seller" }));
    await waitFor(() => expect(mocks.getDraft).toHaveBeenCalledWith("draft-1", "seller"));
    expect(screen.getByTestId("active-role")).toHaveTextContent("manager");
    expect(screen.getByTestId("message-count")).toHaveTextContent("2");
    expect(screen.getByTestId("evidence-panel")).toBeInTheDocument();

    await act(async () => { resolveSellerDraft(SELLER_DRAFT); });
    await waitFor(() => expect(screen.getByTestId("active-role")).toHaveTextContent("seller"));
    expect(screen.getByTestId("message-count")).toHaveTextContent("0");
    expect(screen.queryByTestId("evidence-panel")).not.toBeInTheDocument();
    expect(screen.getByTestId("draft-version")).toHaveTextContent("18");

    fireEvent.click(screen.getByRole("button", { name: "Ask Copilot" }));
    await waitFor(() => expect(mocks.streamAgent).toHaveBeenCalledTimes(2));
    const sellerRequest = mocks.streamAgent.mock.calls[1]?.[0] as AgentRequest;
    expect(sellerRequest).toMatchObject({
      view_role: "seller",
      expected_revision: 18,
      genie_conversation_id: null,
      conversation_history: [],
      recommendation_context: {},
    });
  });

  it("confirms before history replaces an unsaved revision", async () => {
    mocks.resumeDraft.mockResolvedValueOnce({
      draft: {
        ...MANAGER_DRAFT,
        revision_number: 2,
        parent_draft_order_id: "draft-sent",
        source_quote_id: "PPQ-1",
      },
    });
    render(<App />);

    await waitFor(() => expect(screen.getByTestId("draft-version")).toHaveTextContent("17"));
    fireEvent.click(screen.getByRole("button", { name: "Load historical quote" }));

    expect(screen.getByRole("alertdialog", { name: "Load another quote before saving?" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Keep editing" }));
    expect(screen.getByTestId("draft-version")).toHaveTextContent("17");

    fireEvent.click(screen.getByRole("button", { name: "Load historical quote" }));
    fireEvent.click(screen.getByRole("button", { name: "Load anyway" }));
    await waitFor(() => expect(screen.getByTestId("draft-version")).toHaveTextContent("3"));
  });

  it("rehydrates and confirms a version-bound plan without adding global workspace chrome", async () => {
    const readyPlan = quotePlan("ready");
    const completedPlan = { ...readyPlan, status: "completed" as const };
    mocks.activePlan.mockResolvedValueOnce(readyPlan);
    mocks.confirmPlanApply.mockResolvedValueOnce({
      plan: completedPlan,
      order: { ...MANAGER_DRAFT, version: 18 },
    });
    render(<App />);

    await waitFor(() => expect(screen.getByTestId("plan-status")).toHaveTextContent("ready"));
    expect(screen.getByRole("contentinfo", { name: "Platform attribution" })).toHaveTextContent("Powered by Databricks");
    fireEvent.click(screen.getByRole("button", { name: "Confirm plan" }));

    await waitFor(() => expect(mocks.confirmPlanApply).toHaveBeenCalledWith("plan-1", {
      expected_plan_revision: 2,
      expected_draft_version: 17,
      confirmation_token: "token-1",
      idempotency_key: "idem-1",
      view_role: "manager",
    }));
    expect(screen.getByTestId("draft-version")).toHaveTextContent("18");
    expect(screen.getByTestId("plan-status")).toHaveTextContent("completed");
  });

  it("reloads a confirmation through the authoritative active-plan endpoint", async () => {
    const readyPlan = quotePlan("ready");
    mocks.activePlan
      .mockResolvedValueOnce(readyPlan)
      .mockResolvedValueOnce({
        ...readyPlan,
        revision: 3,
        action_proposal: {
          ...readyPlan.action_proposal!,
          plan_revision: 3,
          confirmation: {
            ...readyPlan.action_proposal!.confirmation!,
            token: "token-2",
            token_id: "token-id-2",
          },
        },
      });
    render(<App />);

    await waitFor(() => expect(screen.getByTestId("plan-status")).toHaveTextContent("ready"));
    fireEvent.click(screen.getByRole("button", { name: "Reload plan" }));

    await waitFor(() => expect(mocks.activePlan).toHaveBeenCalledTimes(2));
    expect(mocks.activePlan).toHaveBeenLastCalledWith("draft-1", "manager");
    expect(mocks.streamAgent).not.toHaveBeenCalled();
  });

  it("resumes a clarification plan instead of starting a replacement stream", async () => {
    mocks.activePlan.mockResolvedValueOnce({
      ...quotePlan("needs_input"),
      metadata: { clarifying_question: "How many operatories?" },
    });
    mocks.resumePlan.mockResolvedValueOnce(quotePlan("ready"));
    render(<App />);

    await waitFor(() => expect(screen.getByTestId("plan-status")).toHaveTextContent("needs_input"));
    fireEvent.click(screen.getByRole("button", { name: "Ask Copilot" }));

    await waitFor(() => expect(mocks.resumePlan).toHaveBeenCalledWith("plan-1", {
      invocation_id: expect.stringMatching(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i),
      input: "Show account performance",
      expected_plan_revision: 2,
      expected_draft_version: 17,
      view_role: "manager",
    }));
    expect(mocks.streamAgent).not.toHaveBeenCalled();
    expect(screen.getByTestId("plan-status")).toHaveTextContent("ready");
  });

  it("retries a failed plan's original goal with a fresh invocation UUID", async () => {
    const originalScrollIntoView = Object.getOwnPropertyDescriptor(Element.prototype, "scrollIntoView");
    Object.defineProperty(Element.prototype, "scrollIntoView", { configurable: true, value: vi.fn() });
    vi.stubGlobal("ResizeObserver", class ResizeObserverStub {
      observe() {}
      unobserve() {}
      disconnect() {}
    });
    try {
      mocks.realCopilot = true;
      const failedPlan = {
        ...quotePlan("failed"),
        goal: "Build a two-operatory quote with imaging for River Dental.",
        error_message: "Pricing data was unavailable. Your quote was not changed.",
      };
      mocks.activePlan.mockResolvedValueOnce(failedPlan);
      mocks.streamAgent.mockImplementation(async (_request, _signal, onEvent) => {
        onEvent({ event: "plan", data: failedPlan });
      });
      const user = userEvent.setup();
      render(<App />);

      await user.click(await screen.findByRole("button", { name: "Try again" }));
      await waitFor(() => expect(mocks.streamAgent).toHaveBeenCalledOnce());
      await waitFor(() => expect(screen.getByRole("button", { name: "Try again" })).toBeEnabled());
      await user.click(screen.getByRole("button", { name: "Try again" }));
      await waitFor(() => expect(mocks.streamAgent).toHaveBeenCalledTimes(2));

      const firstRequest = mocks.streamAgent.mock.calls[0]?.[0] as AgentRequest;
      const nextRequest = mocks.streamAgent.mock.calls[1]?.[0] as AgentRequest;
      expect(firstRequest.query).toBe(failedPlan.goal);
      expect(nextRequest.query).toBe(failedPlan.goal);
      expect(firstRequest.invocation_id).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i);
      expect(nextRequest.invocation_id).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i);
      expect(nextRequest.invocation_id).not.toBe(firstRequest.invocation_id);
    } finally {
      mocks.realCopilot = false;
      vi.unstubAllGlobals();
      if (originalScrollIntoView) Object.defineProperty(Element.prototype, "scrollIntoView", originalScrollIntoView);
      else delete (Element.prototype as Partial<Element>).scrollIntoView;
    }
  });

  it("preserves a plan returned by the blocking fallback", async () => {
    mocks.streamAgent.mockImplementationOnce(async () => undefined);
    mocks.agentQuery.mockResolvedValueOnce(quotePlan("ready"));
    render(<App />);

    await waitFor(() => expect(screen.getByTestId("plan-status")).toHaveTextContent("none"));
    fireEvent.click(screen.getByRole("button", { name: "Ask Copilot" }));

    await waitFor(() => expect(screen.getByTestId("plan-status")).toHaveTextContent("ready"));
    expect(screen.getByTestId("message-count")).toHaveTextContent("2");
    const streamedRequest = mocks.streamAgent.mock.calls[0]?.[0] as AgentRequest;
    const fallbackRequest = mocks.agentQuery.mock.calls[0]?.[0] as AgentRequest;
    expect(streamedRequest.invocation_id).toBeDefined();
    expect(fallbackRequest.invocation_id).toBe(streamedRequest.invocation_id);
    expect(fallbackRequest).toBe(streamedRequest);
  });

  it("retains each proposal response when a later quote request replaces its card", async () => {
    mocks.streamAgent
      .mockImplementationOnce(async (_request, _signal, onEvent) => {
        onEvent({ event: "plan", data: { ...quotePlan("ready_for_pdf"), metadata: { summary: "Three rooms with shared imaging." } } });
      })
      .mockImplementationOnce(async (_request, _signal, onEvent) => {
        onEvent({ event: "plan", data: { ...quotePlan("ready"), plan_id: "plan-expansion", metadata: { summary: "Four rooms; the scanner stays at one." } } });
      });
    render(<App />);
    await waitFor(() => expect(screen.getByTestId("plan-status")).toHaveTextContent("none"));

    fireEvent.click(screen.getByRole("button", { name: "Ask Copilot" }));
    await waitFor(() => expect(screen.getByTestId("plan-status")).toHaveTextContent("ready_for_pdf"));
    fireEvent.click(screen.getByRole("button", { name: "Ask Copilot" }));
    await waitFor(() => expect(screen.getByTestId("plan-status")).toHaveTextContent("ready"));

    expect(within(screen.getByTestId("conversation-copy")).getAllByRole("paragraph").map((node) => node.textContent)).toEqual([
      "Show account performance", "Three rooms with shared imaging.",
      "Show account performance", "Four rooms; the scanner stays at one.",
    ]);
    expect((mocks.streamAgent.mock.calls[1][0] as AgentRequest).conversation_history).toEqual([
      { role: "user", content: "Show account performance" },
      { role: "assistant", content: "Three rooms with shared imaging." },
    ]);
  });

  it("does not invent a prepared response during planning or duplicate repeated streamed plan events", async () => {
    const pending = deferred<void>();
    mocks.streamAgent.mockImplementationOnce(async (_request, _signal, onEvent) => {
      onEvent({ event: "plan", data: quotePlan("planning") });
      await pending.promise;
      const ready = { ...quotePlan("ready"), metadata: { summary: "The quote option is ready for review." } };
      onEvent({ event: "plan", data: ready });
      onEvent({ event: "plan", data: ready });
    });
    render(<App />);
    await waitFor(() => expect(screen.getByTestId("plan-status")).toHaveTextContent("none"));
    fireEvent.click(screen.getByRole("button", { name: "Ask Copilot" }));
    await waitFor(() => expect(screen.getByTestId("plan-status")).toHaveTextContent("planning"));
    expect(screen.getByTestId("message-count")).toHaveTextContent("1");
    await act(async () => pending.resolve(undefined));
    await waitFor(() => expect(screen.getByTestId("plan-status")).toHaveTextContent("ready"));
    expect(screen.getByTestId("message-count")).toHaveTextContent("2");
    expect(screen.getAllByText("The quote option is ready for review.")).toHaveLength(1);
  });

  describe("flow recovery", () => {
    const pending: DraftOrder = { ...WORKING_DRAFT, status: "saved", approval: { status: "pending", required_role: "vp", can_request: false, can_decide: false } };
    const approved: DraftOrder = { ...pending, approval: { ...pending.approval!, status: "approved" } };

    it("keeps the current account quote open when the destination resume read fails", async () => {
      mocks.resumeDraft.mockResolvedValueOnce({ draft: { ...WORKING_DRAFT, status: "saved" } }).mockRejectedValueOnce(new ApiError("Resume temporarily unavailable", 503));
      render(<App />);
      await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-working"));
      fireEvent.click(screen.getByRole("button", { name: "Switch to account two" }));
      expect(await screen.findByRole("alert")).toHaveTextContent("Resume temporarily unavailable");
      expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-working");
      expect(storageState.get(ACTIVE_DRAFT_STORAGE_KEY)).toBe("draft-working");
      expect(storageState.has("agentic-cpq-active-draft:v1:manager:account-2")).toBe(false);
      expect(mocks.createDraft).not.toHaveBeenCalled();
      mocks.createDraft.mockResolvedValueOnce({ ...NEW_BLANK_DRAFT, account_id: "account-2" });
      fireEvent.click(screen.getByRole("button", { name: "Switch to account two" }));
      await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-new-blank"));
      expect(mocks.createDraft).toHaveBeenCalledWith("account-2", "manager");
    });

    it("offers startup retry without creating a quote after a transient resume error", async () => {
      mocks.resumeDraft.mockRejectedValueOnce(new ApiError("Resume temporarily unavailable", 503));
      render(<App />);
      expect(await screen.findByRole("alert")).toHaveTextContent("Resume temporarily unavailable");
      expect(mocks.createDraft).not.toHaveBeenCalled();
      fireEvent.click(screen.getByRole("button", { name: "Retry" }));
      await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-1"));
      expect(mocks.createDraft).toHaveBeenCalledOnce();
    });

    it("refreshes a pending approval and its plan on window return while coalescing duplicate events", async () => {
      let resolveRefresh!: (order: DraftOrder) => void;
      mocks.resumeDraft.mockResolvedValueOnce({ draft: pending });
      mocks.activePlan.mockResolvedValueOnce(quotePlan("awaiting_approval")).mockResolvedValueOnce(quotePlan("ready_for_pdf"));
      mocks.getDraft.mockReturnValueOnce(new Promise((resolve) => { resolveRefresh = resolve; }));
      render(<App />);
      await waitFor(() => expect(screen.getByTestId("plan-status")).toHaveTextContent("awaiting_approval"));
      fireEvent(window, new Event("focus"));
      fireEvent(window, new Event("focus"));
      fireEvent(document, new Event("visibilitychange"));
      expect(mocks.getDraft).toHaveBeenCalledOnce();
      await act(async () => resolveRefresh(approved));
      expect(screen.getByTestId("approval-status")).toHaveTextContent("approved");
      expect(screen.getByTestId("plan-status")).toHaveTextContent("ready_for_pdf");
    });

    it("does not let a late approval response replace a quote loaded from History", async () => {
      let resolveRefresh!: (order: DraftOrder) => void;
      mocks.resumeDraft.mockResolvedValueOnce({ draft: pending });
      mocks.activePlan.mockResolvedValueOnce(quotePlan("awaiting_approval")).mockResolvedValueOnce(quotePlan("ready_for_pdf")).mockResolvedValue(null);
      mocks.getDraft.mockReturnValueOnce(new Promise((resolve) => { resolveRefresh = resolve; }));
      render(<App />);
      await waitFor(() => expect(screen.getByTestId("plan-status")).toHaveTextContent("awaiting_approval"));
      fireEvent(window, new Event("focus"));
      fireEvent.click(screen.getByRole("button", { name: "Load historical quote" }));
      await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-history"));
      await act(async () => resolveRefresh(approved));
      expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-history");
      expect(screen.getByTestId("plan-status")).toHaveTextContent("none");
    });

    it("refreshes approval after becoming visible and retains the hold if the read fails", async () => {
      const visibility = Object.getOwnPropertyDescriptor(document, "visibilityState");
      mocks.resumeDraft.mockResolvedValueOnce({ draft: pending });
      mocks.getDraft.mockRejectedValueOnce(new Error("Approval refresh unavailable")).mockResolvedValueOnce(approved);
      try {
        render(<App />);
        await waitFor(() => expect(screen.getByTestId("approval-status")).toHaveTextContent("pending"));
        Object.defineProperty(document, "visibilityState", { configurable: true, value: "hidden" });
        fireEvent(document, new Event("visibilitychange"));
        expect(mocks.getDraft).not.toHaveBeenCalled();
        Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
        await act(async () => { fireEvent(document, new Event("visibilitychange")); });
        expect(mocks.getDraft).toHaveBeenCalledOnce();
        expect(screen.getByTestId("approval-status")).toHaveTextContent("pending");
        fireEvent(window, new Event("focus"));
        await waitFor(() => expect(screen.getByTestId("approval-status")).toHaveTextContent("approved"));
      } finally {
        if (visibility) Object.defineProperty(document, "visibilityState", visibility); else Reflect.deleteProperty(document, "visibilityState");
      }
    });

    it("drops an approval refresh while a commercial edit is in progress", async () => {
      let resolveRefresh!: (order: DraftOrder) => void;
      let resolveEdit!: (order: DraftOrder) => void;
      mocks.resumeDraft.mockResolvedValueOnce({ draft: pending });
      mocks.getDraft.mockReturnValueOnce(new Promise((resolve) => { resolveRefresh = resolve; }));
      mocks.patchDraft.mockReturnValueOnce(new Promise((resolve) => { resolveEdit = resolve; }));
      render(<App />);
      await waitFor(() => expect(screen.getByTestId("approval-status")).toHaveTextContent("pending"));
      fireEvent(window, new Event("focus"));
      fireEvent.click(screen.getByRole("button", { name: "Change quantity test action" }));
      await act(async () => resolveRefresh(approved));
      expect(screen.getByTestId("approval-status")).toHaveTextContent("pending");
      await act(async () => resolveEdit({ ...pending, version: 18, line_items: [{ ...QUOTE_LINE, quantity: 2 }], approval: { ...pending.approval!, status: "stale" } }));
      expect(screen.getByTestId("draft-version")).toHaveTextContent("18");
      expect(screen.getByTestId("approval-status")).toHaveTextContent("stale");
    });

    it("can refresh an approval requested immediately after an authoritative line edit", async () => {
      const initial = { ...pending, approval: { ...pending.approval!, status: "not_requested" as const } };
      const edited = { ...initial, version: 18, line_items: [{ ...QUOTE_LINE, quantity: 2 }] };
      mocks.resumeDraft.mockResolvedValueOnce({ draft: initial });
      mocks.patchDraft.mockResolvedValueOnce(edited);
      mocks.getDraft.mockResolvedValueOnce({ ...edited, approval: approved.approval });
      render(<App />);
      await waitFor(() => expect(screen.getByTestId("approval-status")).toHaveTextContent("not_requested"));
      fireEvent.click(screen.getByRole("button", { name: "Change quantity test action" }));
      await waitFor(() => expect(screen.getByTestId("draft-version")).toHaveTextContent("18"));
      fireEvent.click(screen.getByRole("button", { name: "Record pending approval test action" }));
      await waitFor(() => expect(screen.getByTestId("approval-status")).toHaveTextContent("pending"));
      await waitFor(() => expect(mocks.activePlan).toHaveBeenCalledTimes(2));
      fireEvent(window, new Event("focus"));
      await waitFor(() => expect(screen.getByTestId("approval-status")).toHaveTextContent("approved"));
    });

    it("does not repeat successful PDF finalization when refreshing its details fails", async () => {
      const saved = { ...WORKING_DRAFT, status: "saved" };
      const finalized = { ...saved, status: "quote-created", quote_id: "Q-final", version: 18 };
      mocks.resumeDraft.mockResolvedValueOnce({ draft: saved });
      mocks.generateQuotePdf.mockResolvedValueOnce({ blob: new Blob(["%PDF-generated"]), filename: "quote-Q-final-r1.pdf" });
      mocks.getDraft.mockRejectedValueOnce(new Error("Refresh unavailable")).mockRejectedValueOnce(new Error("Still unavailable")).mockResolvedValueOnce(finalized);
      const createDescriptor = Object.getOwnPropertyDescriptor(URL, "createObjectURL");
      const revokeDescriptor = Object.getOwnPropertyDescriptor(URL, "revokeObjectURL");
      const revoke = vi.fn();
      Object.defineProperty(URL, "createObjectURL", { configurable: true, value: vi.fn(() => "blob:final-pdf") });
      Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: revoke });
      const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
      const timers = vi.spyOn(window, "setTimeout");
      try {
        render(<App />);
        await waitFor(() => expect(screen.getByTestId("draft-status")).toHaveTextContent("saved"));
        fireEvent.click(screen.getByRole("button", { name: "Finalize quote test action" }));
        expect(await screen.findByText(/was generated and downloaded.*latest details could not be refreshed/)).toBeInTheDocument();
        expect(screen.getByTestId("draft-status")).toHaveTextContent("quote-created");
        expect(screen.getByTestId("draft-revision")).toHaveTextContent("1");
        expect(screen.queryByRole("button", { name: "Finalize quote test action" })).not.toBeInTheDocument();
        expect(click).toHaveBeenCalledOnce();
        expect(revoke).not.toHaveBeenCalled();
        expect(timers).toHaveBeenCalledWith(expect.any(Function), 60_000);
        fireEvent.click(screen.getByRole("button", { name: "Refresh quote" }));
        expect(await screen.findByRole("alert")).toHaveTextContent("The quote is already finalized. Still unavailable");
        fireEvent.click(screen.getByRole("button", { name: "Refresh quote" }));
        await waitFor(() => expect(screen.getByTestId("draft-version")).toHaveTextContent("18"));
        expect(mocks.generateQuotePdf).toHaveBeenCalledOnce();
        expect(mocks.getDraft).toHaveBeenCalledTimes(3);
        expect(mocks.createRevision).not.toHaveBeenCalled();
      } finally {
        timers.mock.calls.forEach((call, index) => { if (call[1] === 60_000) window.clearTimeout(timers.mock.results[index].value); });
        if (createDescriptor) Object.defineProperty(URL, "createObjectURL", createDescriptor); else Reflect.deleteProperty(URL, "createObjectURL");
        if (revokeDescriptor) Object.defineProperty(URL, "revokeObjectURL", revokeDescriptor); else Reflect.deleteProperty(URL, "revokeObjectURL");
      }
    });

    it("keeps an editable quote open after the PDF POST itself fails", async () => {
      mocks.resumeDraft.mockResolvedValueOnce({ draft: { ...WORKING_DRAFT, status: "saved" } });
      mocks.generateQuotePdf.mockRejectedValueOnce(new Error("PDF service unavailable"));
      render(<App />);
      await waitFor(() => expect(screen.getByTestId("draft-status")).toHaveTextContent("saved"));
      fireEvent.click(screen.getByRole("button", { name: "Finalize quote test action" }));
      expect(await screen.findByRole("alert")).toHaveTextContent("PDF service unavailable");
      expect(screen.getByTestId("draft-status")).toHaveTextContent("saved");
      expect(screen.getByRole("button", { name: "Finalize quote test action" })).toBeEnabled();
      expect(mocks.getDraft).not.toHaveBeenCalled();
      expect(screen.queryByRole("button", { name: "Refresh quote" })).not.toBeInTheDocument();
    });
  });

  describe("assistant editing and undo", () => {
    let originalScrollIntoView: PropertyDescriptor | undefined;
    const generatedDraft: DraftOrder = {
      ...WORKING_DRAFT,
      draft_order_id: "draft-generated",
      status: "quote-created",
      quote_id: "PPQ-original",
      undo_available: true,
      conversation_history: [{ role: "assistant", content: "Original quote discussion." }],
    };
    const workingCopy: DraftOrder = {
      ...WORKING_DRAFT,
      draft_order_id: "draft-copy",
      status: "draft",
      version: 1,
      revision_number: 2,
      parent_draft_order_id: generatedDraft.draft_order_id,
      source_quote_id: generatedDraft.quote_id,
      line_items: [{ ...QUOTE_LINE, quantity: 2, total_price: 25_000 }],
      undo_available: false,
    };

    beforeEach(() => {
      mocks.realCopilot = true;
      mocks.createRevision.mockReset();
      mocks.undoAgentEdit.mockReset();
      originalScrollIntoView = Object.getOwnPropertyDescriptor(Element.prototype, "scrollIntoView");
      Object.defineProperty(Element.prototype, "scrollIntoView", { configurable: true, value: vi.fn() });
      vi.stubGlobal("ResizeObserver", class ResizeObserverStub {
        observe() {}
        unobserve() {}
        disconnect() {}
      });
    });

    afterEach(() => {
      mocks.realCopilot = false;
      vi.unstubAllGlobals();
      if (originalScrollIntoView) Object.defineProperty(Element.prototype, "scrollIntoView", originalScrollIntoView);
      else delete (Element.prototype as Partial<Element>).scrollIntoView;
    });

    async function sendPrompt(prompt: string) {
      const input = await screen.findByRole("textbox", { name: "Message Genie" });
      await waitFor(() => expect(input).toBeEnabled());
      fireEvent.change(input, { target: { value: prompt } });
      fireEvent.click(screen.getByRole("button", { name: "Send message" }));
    }

    it("uses the server policy threshold and care total in the live quote-plan approval preview", async () => {
      const equipment = { ...QUOTE_LINE, unit_price: 45_000, total_price: 45_000 };
      const care = { ...QUOTE_LINE, sku: "CARE-CHAIR", title: "Chair care", is_addon: true, covers_sku: QUOTE_LINE.sku, unit_price: 4500, total_price: 4500 };
      const proposed = [
        { ...equipment, unit_price: 59_000, total_price: 59_000 },
        { ...care, unit_price: 5900, total_price: 5900 },
      ];
      mocks.bootstrap.mockResolvedValueOnce({
        default_account_id: "account-1",
        accounts: [{ account_id: "account-1", name: "River Dental" }],
        source_freshness: [],
        product_snapshot: [],
        quote_policy: { approval_threshold: 60_000, max_seller_discount_pct: 10, auto_attach_care_plan: true, allow_seller_price_edits: true },
      });
      mocks.resumeDraft.mockResolvedValueOnce({ draft: { ...WORKING_DRAFT, line_items: [equipment, care], subtotal: 49_500, grand_total: 49_500 } });
      mocks.activePlan.mockResolvedValueOnce({
        ...quotePlan("ready"),
        scenarios: [{
          scenario_id: "selected",
          title: "Equipment upgrade",
          requires_approval: false,
          recommendation: { summary: "Upgrade equipment and care.", items: proposed, apply_mode: "replace", recommendation_id: "approval-recommendation", revision: 1 },
        }],
        selected_scenario_id: "selected",
      });
      render(<App />);

      const impact = await screen.findByLabelText("Recommendation impact");
      expect(within(impact).getByText("$64,900")).toBeInTheDocument();
      expect(within(impact).getByText("Becomes required")).toBeInTheDocument();
      expect(within(impact).getByText("Required before PDF")).toBeInTheDocument();
      expect(within(impact).queryByText("No hold")).not.toBeInTheDocument();
    });

    it("creates one working copy and submits the full edit goal with that copy's authoritative context", async () => {
      let resolveCopy!: (order: DraftOrder) => void;
      const originalSnapshot = structuredClone(generatedDraft);
      mocks.resumeDraft.mockResolvedValueOnce({ draft: generatedDraft });
      mocks.createRevision.mockReturnValueOnce(new Promise((resolve) => { resolveCopy = resolve; }));
      render(<App />);
      const goal = "Actually, make that three operatories. Keep imaging once.";
      await sendPrompt(goal);
      expect(mocks.createRevision).toHaveBeenCalledOnce();
      expect(mocks.createRevision).toHaveBeenCalledWith("draft-generated", "manager");
      expect(mocks.streamAgent).not.toHaveBeenCalled();
      expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-generated");
      fireEvent.click(screen.getByRole("button", { name: "Send message" }));
      await act(async () => resolveCopy(workingCopy));

      await waitFor(() => expect(mocks.streamAgent).toHaveBeenCalledOnce());
      expect(mocks.streamAgent.mock.calls[0][0] as AgentRequest).toMatchObject({
        query: goal,
        draft_order_id: "draft-copy",
        account_id: "account-1",
        expected_revision: 1,
        current_order_lines: workingCopy.line_items,
        genie_conversation_id: null,
        recommendation_context: {},
        conversation_history: [],
      });
      expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-copy");
      expect(storageState.get(ACTIVE_DRAFT_STORAGE_KEY)).toBe("draft-copy");
      expect(screen.getByText(goal)).toBeInTheDocument();
      expect(screen.queryByText("Original quote discussion.")).not.toBeInTheDocument();
      expect(generatedDraft).toEqual(originalSnapshot);
      expect(mocks.saveDraft).not.toHaveBeenCalled();

      await sendPrompt("Trim this quote to the essential scope.");
      await waitFor(() => expect(mocks.streamAgent).toHaveBeenCalledTimes(2));
      expect(mocks.createRevision).toHaveBeenCalledOnce();
      expect(mocks.streamAgent.mock.calls[1][0]).toMatchObject({ draft_order_id: "draft-copy", query: "Trim this quote to the essential scope." });
    });

    it.each([
      "Scale this to three operatories, keeping shared imaging once.",
      "Trim the quote to fit the budget.",
      "Compose an essential package for this quote.",
      "Swap the scanner for a less expensive model.",
      "Compare quote options.",
      "Show cheaper alternatives for this quote.",
      "Show essential, complete, and future-ready versions.",
      "Keep the two Core operatory setups, installation, consumables, care, and one team training day. Defer the shared scanner and its care to later. Bring this below $75,000 without changing any unit prices.",
      "Defer the shared scanner and its care until later.",
      "Omit the shared scanner for now.",
      "Drop the shared scanner and its care.",
      "Bring this below $75,000 without changing unit prices.",
      "Bring it under budget.",
      "Bring that within the budget.",
      "Review this quote and bring it within budget.",
      "Create a PDF and add another scanner.",
      "Prepare a PDF, then change the scanner quantity to two.",
      "Make a PDF and reduce the chair price.",
      "Download PDF and update the delivery address.",
      "Do not change any prices. Add another scanner.",
      "Do not change prices, but add a scanner.",
    ])("creates a working copy before planning: %s", async (goal) => {
      mocks.resumeDraft.mockResolvedValueOnce({ draft: generatedDraft });
      mocks.createRevision.mockResolvedValueOnce(workingCopy);
      render(<App />);
      await sendPrompt(goal);
      await waitFor(() => expect(mocks.streamAgent).toHaveBeenCalledOnce());
      expect(mocks.createRevision).toHaveBeenCalledOnce();
      expect(mocks.streamAgent.mock.calls[0][0]).toMatchObject({ query: goal, draft_order_id: "draft-copy", expected_revision: 1 });
      expect(screen.getByTestId("draft-revision")).toHaveTextContent("2");
      expect(screen.getByTestId("draft-parent")).toHaveTextContent("draft-generated");
      expect(screen.getByTestId("draft-source")).toHaveTextContent("PPQ-original");
    });

    it("keeps the original active and offers the full goal for retry if making the copy fails", async () => {
      mocks.resumeDraft.mockResolvedValueOnce({ draft: generatedDraft });
      mocks.createRevision.mockRejectedValueOnce(new Error("Working copy could not be created."));
      render(<App />);
      await sendPrompt("Actually, make that three operatories. Keep imaging once.");
      expect(await screen.findByText("Working copy could not be created.")).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Retry" })).toBeEnabled();
      expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-generated");
      expect(storageState.get(ACTIVE_DRAFT_STORAGE_KEY)).toBe("draft-generated");
      expect(mocks.streamAgent).not.toHaveBeenCalled();
    });

    it.each([
      "Create a PDF",
      "Prepare a PDF",
      "Make a PDF",
      "Update PDF",
      "Create a PDF of this quote",
      "Please create a PDF",
      "Generate PDF",
      "Download PDF",
      "Can you prepare the PDF for this quote?",
      "Update the PDF for the current quote.",
      "Create a PDF without changes",
      "Prepare the PDF without changing any prices.",
      "Update the PDF, do not change the quote.",
      "Don't change the quote. Create a PDF.",
      "Create a PDF of this quote and do not add any products.",
      "Create another PDF of the same quote.",
    ])("preserves the generated quote and its revision for a PDF-only request: %s", async (prompt) => {
      const originalSnapshot = structuredClone(generatedDraft);
      mocks.resumeDraft.mockResolvedValueOnce({ draft: generatedDraft });
      render(<App />);
      await sendPrompt(prompt);
      await waitFor(() => expect(mocks.streamAgent).toHaveBeenCalledOnce());
      expect(mocks.createRevision).not.toHaveBeenCalled();
      expect(mocks.streamAgent.mock.calls[0][0]).toMatchObject({
        query: prompt,
        draft_order_id: generatedDraft.draft_order_id,
        expected_revision: generatedDraft.version,
        current_order_lines: originalSnapshot.line_items,
      });
      expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-generated");
      expect(screen.getByTestId("draft-status")).toHaveTextContent("quote-created");
      expect(screen.getByTestId("draft-revision")).toHaveTextContent("1");
      expect(screen.getByTestId("draft-parent")).toHaveTextContent("none");
      expect(screen.getByTestId("draft-source")).toHaveTextContent("none");
      expect(storageState.get(ACTIVE_DRAFT_STORAGE_KEY)).toBe("draft-generated");
      expect(generatedDraft).toEqual(originalSnapshot);
    });

    it.each([
      "Review the existing quote before I send it.",
      "What would change if we add another scanner?",
      "Compare the prices of the scanner and milling unit.",
      "Show the current total.",
      "Explain how to make changes to a generated quote.",
      "Explain how to compare quote options.",
      "Explain how to defer scanner.",
      "What if we defer the scanner?",
      "What if we bring this below $75,000?",
      "Prepare the saved quote for customer review",
      "Do not change prices or add another scanner.",
      "What if we add a scanner and remove training?",
      "Should we add a scanner and remove training?",
    ])("keeps a generated quote read-only for research: %s", async (question) => {
      mocks.resumeDraft.mockResolvedValueOnce({ draft: generatedDraft });
      render(<App />);
      await sendPrompt(question);
      await waitFor(() => expect(mocks.streamAgent).toHaveBeenCalledOnce());
      expect(mocks.createRevision).not.toHaveBeenCalled();
      expect(mocks.streamAgent.mock.calls[0][0]).toMatchObject({ query: question, draft_order_id: "draft-generated", expected_revision: 17 });
      expect(screen.getByTestId("draft-status")).toHaveTextContent("quote-created");
    });

    it("reveals Undo from the confirmed apply response without requiring a page reload", async () => {
      const ready = {
        ...quotePlan("ready"),
        scenarios: [{
          scenario_id: "essential",
          title: "Essential",
          recommendation: {
            summary: "Add one imaging chair.",
            items: [QUOTE_LINE],
            recommendation_id: "recommendation-1",
            revision: 1,
          },
        }],
        selected_scenario_id: "essential",
      };
      mocks.activePlan.mockResolvedValueOnce(ready);
      mocks.confirmPlanApply.mockResolvedValueOnce({
        plan: { ...ready, status: "completed" },
        order: { ...WORKING_DRAFT, version: 18, undo_available: true, undo_summary: "Added imaging chair." },
      });
      render(<App />);
      fireEvent.click(await screen.findByRole("button", { name: "Confirm & apply" }));
      expect(await screen.findByRole("button", { name: "Undo" })).toBeEnabled();
      expect(screen.getAllByRole("button", { name: "Undo" })).toHaveLength(1);
      expect(screen.getByTestId("draft-version")).toHaveTextContent("18");
      expect(mocks.confirmPlanApply).toHaveBeenCalledOnce();
    });

    it("shows one Undo beside the applied plan and restores the quote with a version-bound UUID request", async () => {
      mocks.resumeDraft.mockResolvedValueOnce({ draft: {
        ...WORKING_DRAFT, undo_available: true, undo_summary: "Expanded to three operatories.",
        conversation_history: [{ role: "assistant", content: "Expanded to three operatories." }],
      } });
      mocks.activePlan.mockResolvedValueOnce(quotePlan("completed")).mockResolvedValueOnce(null);
      mocks.undoAgentEdit.mockResolvedValueOnce({ order: { ...WORKING_DRAFT, version: 18, undo_available: false }, already_undone: false });
      render(<App />);
      const undo = await screen.findByRole("button", { name: "Undo" });
      expect(screen.getAllByRole("button", { name: "Undo" })).toHaveLength(1);
      expect(undo).toHaveAttribute("title", "Expanded to three operatories.");
      fireEvent.click(undo);

      await waitFor(() => expect(mocks.undoAgentEdit).toHaveBeenCalledOnce());
      expect(mocks.undoAgentEdit).toHaveBeenCalledWith("draft-working", {
        expected_version: 17,
        view_role: "manager",
        idempotency_key: expect.stringMatching(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i),
      });
      expect(await screen.findByText("Undid the last assistant change.")).toBeInTheDocument();
      expect(screen.getByText("Expanded to three operatories.")).toBeInTheDocument();
      expect(screen.getByTestId("draft-version")).toHaveTextContent("18");
      await waitFor(() => expect(mocks.activePlan).toHaveBeenCalledTimes(2));
      expect(screen.queryByRole("button", { name: "Undo" })).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Details" })).not.toBeInTheDocument();
      expect(mocks.streamAgent).not.toHaveBeenCalled();
    });

    it("routes an explicit undo follow-up directly to undo rather than resuming an old plan", async () => {
      mocks.resumeDraft.mockResolvedValueOnce({ draft: { ...WORKING_DRAFT, undo_available: true } });
      mocks.activePlan.mockResolvedValueOnce(quotePlan("needs_input")).mockResolvedValueOnce(null);
      mocks.undoAgentEdit.mockResolvedValueOnce({ order: { ...WORKING_DRAFT, version: 18, undo_available: false }, already_undone: false });
      render(<App />);
      await sendPrompt("Undo that last change.");
      expect(await screen.findByText("Undid the last assistant change.")).toBeInTheDocument();
      expect(mocks.undoAgentEdit).toHaveBeenCalledOnce();
      expect(mocks.resumePlan).not.toHaveBeenCalled();
      expect(mocks.streamAgent).not.toHaveBeenCalled();
    });

    it.each([
      'Explain "Undo that last change".',
      '"Undo that last change"',
      "What does undo that last change do?",
    ])("does not execute quoted or explanatory undo text: %s", async (question) => {
      mocks.resumeDraft.mockResolvedValueOnce({ draft: { ...WORKING_DRAFT, undo_available: true } });
      render(<App />);
      await sendPrompt(question);
      await waitFor(() => expect(mocks.streamAgent).toHaveBeenCalledOnce());
      expect(mocks.undoAgentEdit).not.toHaveBeenCalled();
      expect(mocks.streamAgent.mock.calls[0][0]).toMatchObject({ query: question });
    });

    it("never offers or executes Undo on a generated quote", async () => {
      mocks.resumeDraft.mockResolvedValueOnce({ draft: generatedDraft });
      render(<App />);
      await sendPrompt("Undo that last change");
      expect(await screen.findByText("This generated quote is read-only. Create a working copy to make changes.")).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Undo" })).not.toBeInTheDocument();
      expect(mocks.undoAgentEdit).not.toHaveBeenCalled();
      expect(mocks.createRevision).not.toHaveBeenCalled();
      expect(mocks.streamAgent).not.toHaveBeenCalled();
    });

    it("refreshes stale undo state without claiming the quote was restored", async () => {
      mocks.resumeDraft.mockResolvedValueOnce({ draft: { ...WORKING_DRAFT, undo_available: true } });
      mocks.undoAgentEdit.mockRejectedValueOnce(new ApiError("The draft is stale.", 409));
      mocks.getDraft.mockResolvedValueOnce({ ...WORKING_DRAFT, version: 23, undo_available: false });
      render(<App />);
      fireEvent.click(await screen.findByRole("button", { name: "Undo" }));
      await waitFor(() => expect(screen.getByTestId("draft-version")).toHaveTextContent("23"));
      expect(screen.getByRole("alert")).toHaveTextContent("The workspace has been refreshed to the latest version.");
      expect(screen.queryByText("Undid the last assistant change.")).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Undo" })).not.toBeInTheDocument();
      expect(mocks.getDraft).toHaveBeenCalledWith("draft-working", "manager");
    });

    it("discards a late working-copy response after another quote is activated", async () => {
      let resolveCopy!: (order: DraftOrder) => void;
      mocks.resumeDraft.mockResolvedValueOnce({ draft: generatedDraft });
      mocks.createRevision.mockReturnValueOnce(new Promise((resolve) => { resolveCopy = resolve; }));
      render(<App />);
      await sendPrompt("Make that three operatories.");
      fireEvent.click(screen.getByRole("button", { name: "Load historical quote" }));
      await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-history"));
      await act(async () => resolveCopy(workingCopy));
      expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-history");
      expect(storageState.get(ACTIVE_DRAFT_STORAGE_KEY)).toBe("draft-history");
      expect(mocks.streamAgent).not.toHaveBeenCalled();
      expect(screen.queryByText("Make that three operatories.")).not.toBeInTheDocument();
    });

    it("waits for undo to complete before loading another quote", async () => {
      let resolveUndo!: (result: { order: DraftOrder; already_undone: boolean }) => void;
      mocks.resumeDraft.mockResolvedValueOnce({ draft: { ...WORKING_DRAFT, undo_available: true } });
      mocks.undoAgentEdit.mockReturnValueOnce(new Promise((resolve) => { resolveUndo = resolve; }));
      render(<App />);
      fireEvent.click(await screen.findByRole("button", { name: "Undo" }));
      fireEvent.click(screen.getByRole("button", { name: "Load historical quote" }));
      expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-working");
      await act(async () => resolveUndo({ order: { ...WORKING_DRAFT, version: 18, undo_available: false }, already_undone: false }));
      fireEvent.click(screen.getByRole("button", { name: "Load historical quote" }));
      await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-history"));
      expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-history");
      expect(screen.queryByText("Undid the last assistant change.")).not.toBeInTheDocument();
      expect(await screen.findByRole("textbox", { name: "Message Genie" })).toBeEnabled();
    });
  });

  describe("saved conversation", () => {
    const savedPrompt = "Review the existing quote before I send it.";
    const fullAnswer = `This quote is ready for review. ${"Verify each installed item and delivery requirement. ".repeat(40)}Final check: confirm the installation date.`;
    const savedDraft: DraftOrder = {
      ...WORKING_DRAFT,
      status: "saved",
      conversation_history: [
        { role: "user", content: savedPrompt },
        { role: "assistant", content: fullAnswer },
      ],
    };

    it("restores the full canonical conversation after refresh and retains it in a follow-up", async () => {
      mocks.resumeDraft.mockResolvedValueOnce({ draft: savedDraft });
      const firstRender = render(<App />);
      await waitFor(() => expect(screen.getByTestId("message-count")).toHaveTextContent("2"));
      expect(screen.getByText(savedPrompt)).toBeInTheDocument();
      expect(screen.getByText(fullAnswer)).toBeInTheDocument();
      firstRender.unmount();

      mocks.getDraft.mockResolvedValueOnce(savedDraft);
      render(<App />);
      await waitFor(() => expect(mocks.getDraft).toHaveBeenCalledWith("draft-working", "manager"));
      expect(await screen.findByText(savedPrompt)).toBeInTheDocument();
      expect(screen.getByText(fullAnswer)).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Open evidence" })).not.toBeInTheDocument();

      fireEvent.click(screen.getByRole("button", { name: "Ask Copilot" }));
      await waitFor(() => expect(mocks.streamAgent).toHaveBeenCalledOnce());
      const request = mocks.streamAgent.mock.calls[0]?.[0] as AgentRequest;
      expect(request.conversation_history).toEqual(savedDraft.conversation_history);
      expect(request.recommendation_context).toEqual({});
    });

    it("replaces the manager transcript only after the seller projection succeeds", async () => {
      let resolveSellerDraft: (draft: DraftOrder) => void = () => undefined;
      mocks.resumeDraft.mockResolvedValueOnce({ draft: savedDraft });
      mocks.getDraft.mockReturnValueOnce(new Promise<DraftOrder>((resolve) => { resolveSellerDraft = resolve; }));
      render(<App />);
      await screen.findByText(fullAnswer);

      fireEvent.click(screen.getByRole("button", { name: "Switch to seller" }));
      await waitFor(() => expect(mocks.getDraft).toHaveBeenCalledWith("draft-working", "seller"));
      expect(screen.getByText(fullAnswer)).toBeInTheDocument();
      await act(async () => resolveSellerDraft({
        ...savedDraft,
        conversation_history: [
          { role: "user", content: savedPrompt },
          { role: "assistant", content: "Seller-visible quote readiness." },
        ],
      }));

      expect(await screen.findByText("Seller-visible quote readiness.")).toBeInTheDocument();
      expect(screen.queryByText(fullAnswer)).not.toBeInTheDocument();
      expect(screen.getByTestId("active-role")).toHaveTextContent("seller");
    });

    it("hydrates the newly selected account without retaining the previous account's conversation", async () => {
      mocks.bootstrap.mockResolvedValueOnce({
        default_account_id: "account-1",
        accounts: [
          { account_id: "account-1", name: "River Dental" },
          { account_id: "account-2", name: "Lakeside Dental" },
        ],
        sample_prompts: [], source_freshness: [], product_snapshot: [],
      });
      mocks.resumeDraft
        .mockResolvedValueOnce({ draft: savedDraft })
        .mockResolvedValueOnce({ draft: {
          ...MANAGER_DRAFT,
          account_id: "account-2",
          draft_order_id: "draft-account-2",
          conversation_history: [
            { role: "user", content: "Review Lakeside's quote." },
            { role: "assistant", content: "Lakeside's quote has no staged products." },
          ],
        } });
      render(<App />);
      await screen.findByText(fullAnswer);

      fireEvent.click(screen.getByRole("button", { name: "Switch to account two" }));

      expect(await screen.findByText("Lakeside's quote has no staged products.")).toBeInTheDocument();
      expect(screen.queryByText(savedPrompt)).not.toBeInTheDocument();
      expect(screen.queryByText(fullAnswer)).not.toBeInTheDocument();
      expect(mocks.resumeDraft).toHaveBeenLastCalledWith("account-2", "manager");
    });

    it("finishes changing roles before loading a historical quote and its messages", async () => {
      let resolveSellerDraft: (draft: DraftOrder) => void = () => undefined;
      mocks.resumeDraft.mockResolvedValueOnce({ draft: savedDraft });
      mocks.getDraft.mockReturnValueOnce(new Promise<DraftOrder>((resolve) => { resolveSellerDraft = resolve; }));
      mocks.historicalDraft = {
        ...savedDraft,
        draft_order_id: "draft-history",
        conversation_history: [{ role: "assistant", content: "Historical quote discussion." }],
      };
      render(<App />);
      await screen.findByText(fullAnswer);

      fireEvent.click(screen.getByRole("button", { name: "Switch to seller" }));
      await waitFor(() => expect(mocks.getDraft).toHaveBeenCalledOnce());
      fireEvent.click(screen.getByRole("button", { name: "Load historical quote" }));
      expect(screen.queryByText("Historical quote discussion.")).not.toBeInTheDocument();
      expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-working");
      await act(async () => resolveSellerDraft({
        ...savedDraft,
        conversation_history: [{ role: "assistant", content: "Late previous-draft response." }],
      }));
      fireEvent.click(screen.getByRole("button", { name: "Load historical quote" }));
      expect(await screen.findByText("Historical quote discussion.")).toBeInTheDocument();

      expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-history");
      expect(screen.getByTestId("active-role")).toHaveTextContent("seller");
      expect(screen.getByText("Historical quote discussion.")).toBeInTheDocument();
      expect(screen.queryByText("Late previous-draft response.")).not.toBeInTheDocument();
      expect(screen.queryByText(fullAnswer)).not.toBeInTheDocument();
    });

    it("clears restored messages when a new blank quote is activated", async () => {
      mocks.resumeDraft.mockResolvedValueOnce({ draft: savedDraft });
      mocks.createDraft.mockResolvedValueOnce({ ...NEW_BLANK_DRAFT, conversation_history: [] });
      render(<App />);
      await screen.findByText(fullAnswer);

      fireEvent.click(screen.getByRole("button", { name: "New quote" }));

      await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-new-blank"));
      expect(screen.getByTestId("message-count")).toHaveTextContent("0");
      expect(screen.queryByText(savedPrompt)).not.toBeInTheDocument();
      expect(screen.queryByText(fullAnswer)).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Open evidence" })).not.toBeInTheDocument();
    });

    it("starts a new version without carrying the source quote's restored conversation", async () => {
      mocks.resumeDraft.mockResolvedValueOnce({ draft: { ...savedDraft, status: "quote-created" } });
      mocks.createRevision.mockResolvedValueOnce({
        ...WORKING_DRAFT,
        draft_order_id: "draft-version-2",
        revision_number: 2,
        parent_draft_order_id: savedDraft.draft_order_id,
      });
      render(<App />);
      await screen.findByText(fullAnswer);

      fireEvent.click(screen.getByRole("button", { name: "Create new version" }));

      await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-version-2"));
      expect(mocks.createRevision).toHaveBeenCalledWith("draft-working", "manager");
      expect(screen.getByTestId("message-count")).toHaveTextContent("0");
      expect(screen.queryByText(savedPrompt)).not.toBeInTheDocument();
      expect(screen.queryByText(fullAnswer)).not.toBeInTheDocument();
    });
  });

  describe("New quote", () => {
    it("disables the action while the current quote is a pristine blank draft", async () => {
      render(<App />);

      await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-1"));
      expect(screen.getByRole("button", { name: "New quote" })).toBeDisabled();
      expect(screen.getByTestId("new-quote-disabled")).toHaveTextContent("true");

      fireEvent.click(screen.getByRole("button", { name: "New quote" }));
      expect(mocks.createDraft).toHaveBeenCalledTimes(1);
    });

    it("shows the exact checkpoint confirmation for an editable quote with products", async () => {
      mocks.resumeDraft.mockResolvedValueOnce({ draft: WORKING_DRAFT });
      render(<App />);

      await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-working"));
      fireEvent.click(screen.getByRole("button", { name: "New quote" }));

      const dialog = screen.getByRole("alertdialog", { name: "Start a new quote?" });
      expect(within(dialog).getByText(
        "Save this work to History, then open a blank quote for River Dental.",
      )).toBeInTheDocument();
      expect(within(dialog).getByRole("button", { name: "Keep editing" })).toBeInTheDocument();
      expect(within(dialog).getByRole("button", { name: "Save & start new" })).toBeInTheDocument();
      expect(mocks.saveDraft).not.toHaveBeenCalled();
      expect(mocks.createDraft).not.toHaveBeenCalled();
    });

    it("shows the same checkpoint confirmation when an otherwise-empty quote has an active plan", async () => {
      mocks.activePlan.mockResolvedValueOnce(quotePlan("ready"));
      render(<App />);

      await waitFor(() => expect(screen.getByTestId("plan-status")).toHaveTextContent("ready"));
      fireEvent.click(screen.getByRole("button", { name: "New quote" }));

      const dialog = screen.getByRole("alertdialog", { name: "Start a new quote?" });
      expect(within(dialog).getByText(
        "Save this work to History, then open a blank quote for River Dental.",
      )).toBeInTheDocument();
      expect(within(dialog).getByRole("button", { name: "Save & start new" })).toBeInTheDocument();
    });

    it("saves before creating and keeps the old quote selected until creation succeeds", async () => {
      let resolveCreate: (draft: DraftOrder) => void = () => undefined;
      const savedDraft = { ...WORKING_DRAFT, status: "saved", version: 18 };
      mocks.resumeDraft.mockResolvedValueOnce({ draft: WORKING_DRAFT });
      mocks.saveDraft.mockResolvedValueOnce(savedDraft);
      mocks.createDraft.mockReturnValueOnce(new Promise<DraftOrder>((resolve) => { resolveCreate = resolve; }));
      render(<App />);

      await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-working"));
      fireEvent.click(screen.getByRole("button", { name: "New quote" }));
      fireEvent.click(screen.getByRole("button", { name: "Save & start new" }));

      await waitFor(() => expect(mocks.createDraft).toHaveBeenCalledWith("account-1", "manager"));
      expect(mocks.saveDraft).toHaveBeenCalledWith("draft-working", "manager");
      expect(mocks.saveDraft.mock.invocationCallOrder[0]).toBeLessThan(mocks.createDraft.mock.invocationCallOrder[0]);
      expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-working");

      await act(async () => { resolveCreate(NEW_BLANK_DRAFT); });
      await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-new-blank"));
      expect(screen.getByTestId("draft-line-count")).toHaveTextContent("0");
      expect(screen.getByTestId("draft-revision")).toHaveTextContent("1");
      expect(screen.getByTestId("draft-parent")).toHaveTextContent("none");
      expect(screen.getByTestId("draft-source")).toHaveTextContent("none");
      expect(localStorage.getItem(ACTIVE_DRAFT_STORAGE_KEY)).toBe("draft-new-blank");
    });

    it("retains the working quote and never creates when the checkpoint save fails", async () => {
      mocks.resumeDraft.mockResolvedValueOnce({ draft: WORKING_DRAFT });
      mocks.saveDraft.mockRejectedValueOnce(new Error("Save failed"));
      render(<App />);

      await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-working"));
      fireEvent.click(screen.getByRole("button", { name: "New quote" }));
      fireEvent.click(screen.getByRole("button", { name: "Save & start new" }));

      expect(await screen.findByRole("alert")).toHaveTextContent("Save failed");
      expect(mocks.createDraft).not.toHaveBeenCalled();
      expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-working");
      expect(screen.getByTestId("draft-status")).toHaveTextContent("draft");
    });

    it("retains the saved old quote when creating its replacement fails", async () => {
      const savedDraft = { ...WORKING_DRAFT, status: "saved", version: 18 };
      mocks.resumeDraft.mockResolvedValueOnce({ draft: WORKING_DRAFT });
      mocks.saveDraft.mockResolvedValueOnce(savedDraft);
      mocks.createDraft.mockRejectedValueOnce(new Error("Create failed"));
      render(<App />);

      await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-working"));
      fireEvent.click(screen.getByRole("button", { name: "New quote" }));
      fireEvent.click(screen.getByRole("button", { name: "Save & start new" }));

      expect(await screen.findByRole("alert")).toHaveTextContent("Create failed");
      expect(mocks.saveDraft.mock.invocationCallOrder[0]).toBeLessThan(mocks.createDraft.mock.invocationCallOrder[0]);
      expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-working");
      expect(screen.getByTestId("draft-status")).toHaveTextContent("saved");
      expect(localStorage.getItem(ACTIVE_DRAFT_STORAGE_KEY)).toBe("draft-working");
    });

    it.each([
      ["saved", { ...WORKING_DRAFT, draft_order_id: "draft-saved", status: "saved" }],
      ["generated", { ...WORKING_DRAFT, draft_order_id: "draft-generated", status: "quote-created" }],
    ])("starts immediately from a clean %s quote without another save", async (_label, currentDraft) => {
      mocks.resumeDraft.mockResolvedValueOnce({ draft: currentDraft });
      mocks.createDraft.mockResolvedValueOnce(NEW_BLANK_DRAFT);
      render(<App />);

      await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent(currentDraft.draft_order_id));
      fireEvent.click(screen.getByRole("button", { name: "New quote" }));

      await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-new-blank"));
      expect(screen.queryByRole("alertdialog", { name: "Start a new quote?" })).not.toBeInTheDocument();
      expect(mocks.saveDraft).not.toHaveBeenCalled();
      expect(mocks.createDraft).toHaveBeenCalledWith("account-1", "manager");
    });

    it("preserves the selected compact pane and role when starting a new quote", async () => {
      const interaction = userEvent.setup();
      const savedDraft = { ...WORKING_DRAFT, draft_order_id: "draft-saved", status: "saved" };
      mocks.resumeDraft.mockResolvedValueOnce({ draft: savedDraft });
      mocks.createDraft.mockResolvedValueOnce(NEW_BLANK_DRAFT);
      render(<App />);

      await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-saved"));
      await interaction.click(screen.getByRole("tab", { name: "Genie" }));
      expect(screen.getByRole("tab", { name: "Genie" })).toHaveAttribute("aria-selected", "true");

      await interaction.click(screen.getByRole("button", { name: "New quote" }));

      await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-new-blank"));
      expect(screen.getByRole("tab", { name: "Genie" })).toHaveAttribute("aria-selected", "true");
      expect(screen.getByTestId("active-role")).toHaveTextContent("manager");
    });

    it("clears conversation, plan, and evidence state when the new blank quote becomes active", async () => {
      const savedDraft = { ...WORKING_DRAFT, status: "saved", version: 18 };
      mocks.resumeDraft.mockResolvedValueOnce({ draft: WORKING_DRAFT });
      mocks.activePlan.mockResolvedValueOnce(quotePlan("ready"));
      mocks.saveDraft.mockResolvedValueOnce(savedDraft);
      mocks.createDraft.mockResolvedValueOnce(NEW_BLANK_DRAFT);
      render(<App />);

      await waitFor(() => expect(screen.getByTestId("plan-status")).toHaveTextContent("ready"));
      fireEvent.click(screen.getByRole("button", { name: "Ask Copilot" }));
      await waitFor(() => expect(screen.getByTestId("message-count")).toHaveTextContent("2"));
      fireEvent.click(screen.getByRole("button", { name: "Open evidence" }));
      expect(screen.getByTestId("evidence-panel")).toBeInTheDocument();

      fireEvent.click(screen.getByRole("button", { name: "New quote" }));
      fireEvent.click(screen.getByRole("button", { name: "Save & start new" }));

      await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-new-blank"));
      expect(screen.getByTestId("message-count")).toHaveTextContent("0");
      expect(screen.getByTestId("plan-status")).toHaveTextContent("none");
      expect(screen.queryByTestId("evidence-panel")).not.toBeInTheDocument();
    });

    it("restores a persisted empty active draft on remount without resuming or creating", async () => {
      const savedDraft = { ...WORKING_DRAFT, draft_order_id: "draft-saved", status: "saved" };
      mocks.resumeDraft.mockResolvedValueOnce({ draft: savedDraft });
      mocks.createDraft.mockResolvedValueOnce(NEW_BLANK_DRAFT);
      const firstRender = render(<App />);

      await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-saved"));
      fireEvent.click(screen.getByRole("button", { name: "New quote" }));
      await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-new-blank"));
      expect(localStorage.getItem(ACTIVE_DRAFT_STORAGE_KEY)).toBe("draft-new-blank");
      firstRender.unmount();

      mocks.getDraft.mockClear();
      mocks.resumeDraft.mockClear();
      mocks.createDraft.mockClear();
      mocks.getDraft.mockResolvedValueOnce(NEW_BLANK_DRAFT);
      render(<App />);

      await waitFor(() => expect(mocks.getDraft).toHaveBeenCalledWith("draft-new-blank", "manager"));
      expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-new-blank");
      expect(mocks.resumeDraft).not.toHaveBeenCalled();
      expect(mocks.createDraft).not.toHaveBeenCalled();
    });

    it("clears a stale stored draft and falls back to the normal resume path", async () => {
      const resumedDraft = { ...WORKING_DRAFT, draft_order_id: "draft-resumed", status: "saved" };
      localStorage.setItem(ACTIVE_DRAFT_STORAGE_KEY, "draft-stale");
      mocks.getDraft.mockRejectedValueOnce(new ApiError("Draft no longer exists", 404));
      mocks.resumeDraft.mockResolvedValueOnce({ draft: resumedDraft });
      render(<App />);

      await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-resumed"));
      expect(mocks.getDraft).toHaveBeenCalledWith("draft-stale", "manager");
      expect(mocks.resumeDraft).toHaveBeenCalledWith("account-1", "manager");
      expect(mocks.createDraft).not.toHaveBeenCalled();
      expect(localStorage.getItem(ACTIVE_DRAFT_STORAGE_KEY)).toBe("draft-resumed");
    });

    it("restores the last non-default account and its empty active draft after refresh", async () => {
      const accountTwoDraft = {
        ...NEW_BLANK_DRAFT,
        draft_order_id: "draft-account-2-empty",
        account_id: "account-2",
      };
      mocks.bootstrap.mockResolvedValueOnce({
        default_account_id: "account-1",
        accounts: [
          { account_id: "account-1", name: "River Dental" },
          { account_id: "account-2", name: "Lakeside Dental" },
        ],
        sample_prompts: [],
        source_freshness: [],
        product_snapshot: [],
      });
      localStorage.setItem(ACTIVE_ACCOUNT_STORAGE_KEY, "account-2");
      localStorage.setItem(
        "agentic-cpq-active-draft:v1:manager:account-2",
        "draft-account-2-empty",
      );
      mocks.getDraft.mockResolvedValueOnce(accountTwoDraft);

      render(<App />);

      await waitFor(() => expect(screen.getByTestId("draft-id")).toHaveTextContent("draft-account-2-empty"));
      expect(mocks.getDraft).toHaveBeenCalledWith("draft-account-2-empty", "manager");
      expect(mocks.resumeDraft).not.toHaveBeenCalled();
      expect(mocks.createDraft).not.toHaveBeenCalled();
      expect(localStorage.getItem(ACTIVE_ACCOUNT_STORAGE_KEY)).toBe("account-2");
    });

    it("preserves an empty-draft pointer and offers retry after a transient validation failure", async () => {
      localStorage.setItem(ACTIVE_DRAFT_STORAGE_KEY, "draft-empty-offline");
      mocks.getDraft.mockRejectedValueOnce(new Error("Network temporarily unavailable"));

      render(<App />);

      expect(await screen.findByRole("alert")).toHaveTextContent("Network temporarily unavailable");
      expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
      expect(localStorage.getItem(ACTIVE_DRAFT_STORAGE_KEY)).toBe("draft-empty-offline");
      expect(mocks.resumeDraft).not.toHaveBeenCalled();
      expect(mocks.createDraft).not.toHaveBeenCalled();
    });
  });
});
