import {
  Alert,
  AlertDescription,
  Badge,
  Button,
  InputGroup,
  InputGroupAddon,
  InputGroupButton,
  InputGroupTextarea,
  ScrollArea,
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@databricks/appkit-ui/react";
import {
  ArrowUp,
  FileSearch,
  PanelRightClose,
  RefreshCw,
  SquarePen,
} from "lucide-react";
import { Fragment, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { quotePlanPlacement } from "../conversationTimeline";
import { safeExternalUrl } from "../domain";
import type { AgentStage, ConversationMessage, DraftLineItem, Evidence, QuotePlan, QuoteThread, ViewRole } from "../types";
import { AgentProgress } from "./AgentProgress";
import { DynamicPrompts } from "./DynamicPrompts";
import { clarificationPrompt, QuotePlanPresentation, QuotePlanSkeleton } from "./QuotePlanPresentation";
import { RecommendationCard } from "./RecommendationCard";
import { QuoteThreadPicker } from "./QuoteThreadPicker";

interface CopilotPanelProps {
  messages: ConversationMessage[];
  planOriginMessageId?: string;
  stages: AgentStage[];
  currentLines: DraftLineItem[];
  accountId?: string;
  draftOrderId?: string;
  conversationThreadId?: string;
  currentUserEmail?: string;
  threads?: QuoteThread[];
  threadsLoading?: boolean;
  threadError?: string;
  threadsHaveMore?: boolean;
  threadsLoadingMore?: boolean;
  threadNavigationDisabled?: boolean;
  newThreadDisabled?: boolean;
  historyHasMore?: boolean;
  historyLoading?: boolean;
  onThreadSelect?: (threadId: string) => void;
  onNewThread?: () => void;
  onThreadsOpen?: () => void;
  onOlderThreads?: () => void;
  onRefreshThread?: () => void;
  onEarlierMessages?: () => void;
  currentDraftStatus?: string;
  currentDraftVersion?: number;
  role: ViewRole;
  approvalThreshold?: number;
  activePlan?: QuotePlan | null;
  planLoading?: boolean;
  executionIdentity?: string;
  busy?: boolean;
  applyBusy?: boolean;
  ready?: boolean;
  onSubmit: (prompt: string) => Promise<void>;
  onCancel: () => void;
  onApply: (messageId: string) => Promise<void>;
  onPlanSelect?: (scenarioId: string) => Promise<void>;
  onPlanConfirm?: () => Promise<void>;
  onPlanCancel?: () => Promise<void>;
  onPlanReload?: () => Promise<void>;
  undoAvailable?: boolean;
  undoSummary?: string;
  onUndo?: () => Promise<void>;
  onEvidence: (evidence: Evidence) => void;
  onCollapse?: () => void;
}

export function CopilotPanel({
  messages,
  planOriginMessageId,
  stages,
  currentLines,
  accountId,
  draftOrderId,
  conversationThreadId,
  currentUserEmail,
  threads = [],
  threadsLoading,
  threadError,
  threadsHaveMore,
  threadsLoadingMore,
  threadNavigationDisabled,
  newThreadDisabled,
  historyHasMore,
  historyLoading,
  onThreadSelect,
  onNewThread,
  onThreadsOpen = () => undefined,
  onOlderThreads = () => undefined,
  onRefreshThread = () => undefined,
  onEarlierMessages = () => undefined,
  currentDraftStatus,
  currentDraftVersion,
  role,
  approvalThreshold,
  activePlan,
  planLoading,
  executionIdentity,
  busy,
  applyBusy,
  ready = true,
  onSubmit,
  onCancel,
  onApply,
  onPlanSelect = async () => undefined,
  onPlanConfirm = async () => undefined,
  onPlanCancel = async () => undefined,
  onPlanReload = async () => undefined,
  undoAvailable,
  undoSummary,
  onUndo,
  onEvidence,
  onCollapse,
}: CopilotPanelProps) {
  const [prompt, setPrompt] = useState("");
  const endRef = useRef<HTMLDivElement>(null);
  const lastMessageId = messages.at(-1)?.id;
  const controlsBusy = Boolean(busy || applyBusy || !ready);
  const appliedPlan = Boolean(activePlan && ["completed", "ready_for_pdf", "awaiting_approval"].includes(activePlan.status));
  const planQuestion = !planLoading && activePlan?.status === "needs_input"
    && (currentDraftVersion == null || currentDraftVersion === activePlan.base_draft_version)
    ? clarificationPrompt(activePlan).trim().replace(/\s+/g, " ")
    : "";
  const lastAssistantMessage = [...messages].reverse().find((message) => message.role === "assistant");
  const redundantClarification = planQuestion && lastAssistantMessage?.kind === "answer"
    && !lastAssistantMessage.evidence && !lastAssistantMessage.error
    && lastAssistantMessage.content.trim().replace(/\s+/g, " ") === planQuestion
    ? lastAssistantMessage
    : null;
  const lastAppliedMessage = [...messages].reverse().find((message) => message.role === "assistant" && message.kind === "recommendation" && message.applied);
  const undoAction = undoAvailable && onUndo ? (
    <Button variant="ghost" size="sm" disabled={controlsBusy} title={undoSummary || "Undo the last assistant edit"} onClick={() => void onUndo()}>Undo</Button>
  ) : null;

  useEffect(() => {
    if (messages.length || busy) {
      endRef.current?.scrollIntoView({ block: "nearest", behavior: messages.length > 1 ? "smooth" : "auto" });
    }
  }, [activePlan, busy, lastMessageId, planLoading, stages]);

  useEffect(() => {
    setPrompt("");
  }, [draftOrderId, conversationThreadId, role]);

  const submit = async (value = prompt) => {
    const trimmed = value.trim();
    if (!trimmed || controlsBusy) return;
    setPrompt("");
    await onSubmit(trimmed);
  };

  const planPlacement = activePlan
    ? quotePlanPlacement(messages, activePlan, planOriginMessageId)
    : { index: messages.length };
  const showsPlanResponse = !planLoading && activePlan && (
    Boolean(planQuestion)
    || ["ready", "completed", "ready_for_pdf", "awaiting_approval"].includes(activePlan.status)
  );
  const redundantPlanMessageId = showsPlanResponse ? planPlacement.redundantMessageId : undefined;

  const planPresentation = planLoading ? <QuotePlanSkeleton /> : activePlan ? (
    <>
      <QuotePlanPresentation
        plan={activePlan}
        currentLines={currentLines}
        currentDraftVersion={currentDraftVersion}
        role={role}
        approvalThreshold={approvalThreshold}
        executionIdentity={executionIdentity}
        busy={controlsBusy}
        onSelectScenario={onPlanSelect}
        onConfirm={onPlanConfirm}
        onCancel={onPlanCancel}
        onRefresh={() => submit(activePlan.goal)}
        onPlanReload={onPlanReload}
        onEvidence={onEvidence}
      />
      {appliedPlan && undoAction && <div className="answer-footer">{undoAction}</div>}
    </>
  ) : null;

  const renderMessage = (message: ConversationMessage) => {
    if (message.id === redundantPlanMessageId || (planPlacement.index === messages.length && message === redundantClarification)) return null;
    if (message.role === "user") {
      return (
        <div className="message-row message-user" aria-label={message.authorEmail && message.authorEmail.toLowerCase() !== currentUserEmail?.toLowerCase() ? `Message from ${message.authorName || message.authorEmail}` : message.authorEmail ? "Your message" : "Quote message"} key={message.id}>
          {(message.authorEmail || message.authorName) && <span className="thread-message-author">{message.authorEmail && message.authorEmail.toLowerCase() === currentUserEmail?.toLowerCase() ? "You" : message.authorName || message.authorEmail?.split("@")[0]}{message.authorRole ? ` · ${message.authorRole === "vp" ? "Regional VP" : message.authorRole === "manager" ? "Manager" : message.authorRole === "seller" ? "Seller" : message.authorRole}` : ""}</span>}
          <p>{message.content}</p>
        </div>
      );
    }
    if (message.kind === "recommendation") {
      return (
        <div className="message-row message-agent message-recommendation" key={message.id}>
          <RecommendationCard
            recommendation={message.recommendation}
            currentLines={currentLines}
            currentDraftVersion={currentDraftVersion}
            role={role}
            approvalThreshold={approvalThreshold}
            applied={message.applied}
            busy={busy || applyBusy}
            onApply={() => onApply(message.id)}
            onRefresh={() => submit("Update the proposal for the current quote.")}
            onEvidence={onEvidence}
            evidence={message.evidence}
          />
          {!appliedPlan && lastAppliedMessage?.id === message.id && undoAction && <div className="answer-footer">{undoAction}</div>}
        </div>
      );
    }
    if (message.kind === "answer") {
      return (
        <article className="message-answer" key={message.id}>
          {message.error && <Badge variant="destructive" className="answer-status">Some information unavailable</Badge>}
          <div className="answer-copy">{renderAnswer(message.content || "Response unavailable.")}</div>
          {message.evidence && (
            <div className="answer-footer">
              <Button variant="outline" size="sm" onClick={() => { if (message.evidence) onEvidence(message.evidence); }}><FileSearch aria-hidden="true" /> Details</Button>
            </div>
          )}
        </article>
      );
    }
    return (
      <Alert variant="destructive" className="message-error" key={message.id}>
        <AlertDescription>
          <span>{message.content}</span>
          {message.retryPrompt && (
            <Button variant="outline" size="sm" disabled={controlsBusy} onClick={() => void submit(message.retryPrompt)}>
              <RefreshCw aria-hidden="true" /> Retry
            </Button>
          )}
        </AlertDescription>
      </Alert>
    );

  };

  return (
    <section className="copilot-workspace" aria-labelledby="copilot-title">
      <header className="copilot-header">
        <div className="copilot-header-copy">
          <div className="copilot-title-line">
            <h2 id="copilot-title">Genie</h2>
            {onThreadSelect && <QuoteThreadPicker threads={threads} selectedId={conversationThreadId} disabled={threadNavigationDisabled} loading={threadsLoading} error={threadError} hasMore={threadsHaveMore} loadingMore={threadsLoadingMore} onSelect={onThreadSelect} onOpen={onThreadsOpen} onLoadMore={onOlderThreads} onRefresh={onRefreshThread} refreshDisabled={busy} />}
          </div>
        </div>
        <div className="copilot-header-actions">
          {onNewThread && (
            <Tooltip>
              <TooltipTrigger asChild><Button variant="ghost" size="icon-sm" onClick={onNewThread} disabled={newThreadDisabled} aria-label="New thread"><SquarePen aria-hidden="true" /></Button></TooltipTrigger>
              <TooltipContent>New thread</TooltipContent>
            </Tooltip>
          )}
          {onCollapse && (
            <Tooltip>
              <TooltipTrigger asChild>
                <Button variant="ghost" size="icon-sm" onClick={onCollapse} aria-label="Collapse Genie">
                  <PanelRightClose aria-hidden="true" />
                </Button>
              </TooltipTrigger>
              <TooltipContent>Collapse Genie</TooltipContent>
            </Tooltip>
          )}
        </div>
      </header>

      <ScrollArea className="conversation-scroll">
        <div className="conversation-log" role="log" aria-live="polite" aria-busy={busy} aria-label="Genie conversation">
          {historyHasMore && <Button className="thread-earlier-messages" variant="ghost" size="sm" disabled={historyLoading} onClick={onEarlierMessages}>{historyLoading ? "Loading…" : "Earlier messages"}</Button>}
          {messages.length === 0 && !activePlan && !planLoading ? (
            <div className="copilot-empty-state">
              <h3>Start with a request</h3>
              <p>Ask about this quote or request changes.</p>
            </div>
          ) : messages.map((message, index) => (
              <Fragment key={message.id}>
                {activePlan && planPlacement.index === index && planPresentation}
                {renderMessage(message)}
              </Fragment>
            ))}

          {(!activePlan || planPlacement.index >= messages.length) && planPresentation}

          {!planLoading && !activePlan && (
            <DynamicPrompts
              accountId={accountId}
              draftOrderId={draftOrderId}
              conversationThreadId={conversationThreadId}
              draftVersion={currentDraftVersion}
              draftStatus={currentDraftStatus}
              lines={currentLines}
              messages={messages}
              role={role}
              ready={ready}
              disabled={controlsBusy}
              emptyConversation={messages.length === 0}
              onSelect={(suggestion) => { void submit(suggestion); }}
            />
          )}

          {!planLoading && !appliedPlan && !lastAppliedMessage && undoAction && <div className="answer-footer">{undoAction}</div>}

          {busy && !planLoading && (!activePlan || !["planning", "applying"].includes(activePlan.status)) && <AgentProgress stages={stages} onCancel={onCancel} />}
          <div ref={endRef} />
        </div>
      </ScrollArea>

      <div className="copilot-composer">
        <form onSubmit={(event) => { event.preventDefault(); void submit(); }}>
          <InputGroup className="composer-input-group">
            <InputGroupTextarea
              value={prompt}
              onChange={(event) => setPrompt(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
                  event.preventDefault();
                  void submit();
                }
              }}
              disabled={!ready}
              placeholder="Message Genie…"
              aria-label="Message Genie"
              rows={1}
            />
            <InputGroupAddon align="inline-end" className="composer-addon">
              <InputGroupButton type="submit" size="icon-sm" variant="default" disabled={controlsBusy || !prompt.trim()} aria-label="Send message">
                <ArrowUp aria-hidden="true" />
              </InputGroupButton>
            </InputGroupAddon>
          </InputGroup>
        </form>
        <p className="copilot-disclaimer">AI-generated. Review Details for sources and query.</p>
      </div>
    </section>
  );
}

function renderAnswer(value: string): ReactNode[] {
  const linkPattern = /\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)|(https?:\/\/[^\s),;]+)/g;
  const nodes: ReactNode[] = [];
  let cursor = 0;
  for (const match of value.matchAll(linkPattern)) {
    const index = match.index ?? 0;
    if (index > cursor) nodes.push(value.slice(cursor, index));
    const rawUrl = match[2] || match[3];
    const url = safeExternalUrl(rawUrl.replace(/(?:%20)+$/i, ""));
    nodes.push(url ? (
      <a href={url} target="_blank" rel="noreferrer" key={`${index}-${url}`}>{match[1] || rawUrl}</a>
    ) : (match[1] || rawUrl));
    cursor = index + match[0].length;
  }
  if (cursor < value.length) nodes.push(value.slice(cursor));
  return nodes;
}
