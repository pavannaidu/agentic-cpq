import { TooltipProvider } from "@databricks/appkit-ui/react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterAll, beforeAll, describe, expect, it, vi } from "vitest";
import type { ConversationMessage, QuotePlan } from "../types";
import { CopilotPanel } from "./CopilotPanel";

const GOAL = "Build a scanner upgrade quote for BrightSmile";
const SUMMARY = "Add a chairside scanner with Equipment Care.";
const TITLE = "Chairside scanner expansion";
const FOLLOW_UP = "What is the lead time?";
const ANSWER = "The scanner has a 28-day lead time.";

function plan(overrides: Partial<QuotePlan> = {}): QuotePlan {
  return {
    plan_id: "plan-scanner",
    account_id: "account-brightsmile",
    draft_order_id: "draft-scanner",
    base_draft_version: 4,
    revision: 3,
    goal: GOAL,
    status: "completed",
    metadata: { summary: SUMMARY },
    created_at: "2026-12-02T18:00:01Z",
    updated_at: "2026-12-02T18:01:00Z",
    selected_scenario_id: "scanner-option",
    scenarios: [{
      scenario_id: "scanner-option",
      title: TITLE,
      recommendation: {
        summary: SUMMARY,
        recommendation_id: "recommendation-scanner",
        revision: 1,
        draft_version: 4,
        items: [{ sku: "SCANNER-1", title: "Chairside scanner", category: "Imaging", quantity: 1, unit_price: 13_483 }],
      },
    }],
    ...overrides,
  };
}

function user(id: string, content: string, createdAt: string): ConversationMessage {
  return { id, role: "user", kind: "text", content, createdAt };
}

function answer(id: string, content: string, createdAt: string): ConversationMessage {
  return { id, role: "assistant", kind: "answer", content, createdAt };
}

function renderPanel(messages: ConversationMessage[], activePlan = plan(), options: { busy?: boolean; planOriginMessageId?: string; onCancel?: () => void; onUndo?: () => Promise<void> } = {}) {
  return render(
    <TooltipProvider>
      <CopilotPanel
        messages={messages}
        currentLines={[]}
        currentDraftVersion={4}
        stages={options.busy ? [{ key: "availability", label: "Checking availability", status: "active" }] : []}
        role="seller"
        activePlan={activePlan}
        planOriginMessageId={options.planOriginMessageId}
        busy={options.busy}
        onSubmit={vi.fn(async () => undefined)}
        onCancel={options.onCancel ?? vi.fn()}
        onApply={vi.fn(async () => undefined)}
        onEvidence={vi.fn()}
        undoAvailable={Boolean(options.onUndo)}
        onUndo={options.onUndo}
      />
    </TooltipProvider>,
  );
}

function expectBefore(earlier: Element, later: Element) {
  expect(earlier.compareDocumentPosition(later) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
}

const originalScrollIntoView = Object.getOwnPropertyDescriptor(Element.prototype, "scrollIntoView");

beforeAll(() => {
  Object.defineProperty(Element.prototype, "scrollIntoView", { configurable: true, value: vi.fn() });
  vi.stubGlobal("ResizeObserver", class {
    observe() {}
    unobserve() {}
    disconnect() {}
  });
});

afterAll(() => {
  vi.unstubAllGlobals();
  if (originalScrollIntoView) Object.defineProperty(Element.prototype, "scrollIntoView", originalScrollIntoView);
  else delete (Element.prototype as Partial<Element>).scrollIntoView;
});

describe("quote plans in the conversation", () => {
  it("keeps Undo inside the applied proposal instead of a standalone conversation row", () => {
    renderPanel([user("request", GOAL, "2026-12-02T18:00:00Z")], plan(), { onUndo: vi.fn(async () => undefined) });
    const card = screen.getByLabelText("Quote plan review").querySelector(".recommendation-card");
    expect(card).not.toBeNull();
    expect(within(card! as HTMLElement).getByRole("button", { name: "Undo" })).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Undo" })).toHaveLength(1);
  });
  it("keeps the applied quote result before a live follow-up and its answer", () => {
    renderPanel([
      user("request", GOAL, "2026-12-02T18:00:00Z"),
      user("followup", "?", "2026-12-02T18:02:00Z"),
      answer("reply", ANSWER, "2026-12-02T18:02:10Z"),
    ], plan(), { planOriginMessageId: "request" });

    const card = screen.getByLabelText("Quote plan review");
    expect(within(card).getByRole("heading", { name: TITLE })).toBeInTheDocument();
    expectBefore(screen.getByText(GOAL), card);
    expectBefore(card, screen.getByText("?", { exact: true }));
    expectBefore(screen.getByText("?", { exact: true }), screen.getByText(ANSWER));
  });

  it("restores the same order from saved messages without repeating the plan summary", () => {
    renderPanel([
      user("thread-message-10", GOAL, "2026-12-02T18:00:20Z"),
      answer("thread-message-11", SUMMARY, "2026-12-02T18:00:20Z"),
      user("thread-message-12", FOLLOW_UP, "2026-12-02T18:02:00Z"),
      answer("thread-message-13", ANSWER, "2026-12-02T18:02:10Z"),
    ]);

    const card = screen.getByLabelText("Quote plan review");
    expectBefore(screen.getByText(GOAL), card);
    expectBefore(card, screen.getByText(FOLLOW_UP));
    expectBefore(screen.getByText(FOLLOW_UP), screen.getByText(ANSWER));
    expect(screen.getAllByText(SUMMARY)).toHaveLength(1);
  });

  it("preserves an evidenced answer when placing the card beside its original exchange", () => {
    const savedAnswer = answer("saved-summary", SUMMARY, "2026-12-02T18:00:20Z");
    if (savedAnswer.role !== "assistant" || savedAnswer.kind !== "answer") throw new Error("Expected assistant answer");
    savedAnswer.evidence = {
      citations: [{ source: "catalog", title: "Catalog evidence", detail: "Scanner availability" }],
      sql: "", columns: [], rows: [], checks: [], freshness: [], tools: [], truncated: false,
    };
    renderPanel([
      user("request", GOAL, "2026-12-02T18:00:00Z"), savedAnswer,
      user("followup", FOLLOW_UP, "2026-12-02T18:02:00Z"),
    ]);

    const card = screen.getByLabelText("Quote plan review");
    const evidenceAnswer = screen.getAllByText(SUMMARY).find((element) => element.closest("article"))?.closest("article");
    expect(evidenceAnswer).toBeInTheDocument();
    expect(within(evidenceAnswer!).getByRole("button", { name: "Details" })).toBeInTheDocument();
    expectBefore(card, screen.getByText(FOLLOW_UP));
  });

  it("shows the original clarification once, after the request that needs it", () => {
    const question = "How many scanners should this cover?";
    renderPanel([
      user("request", GOAL, "2026-12-02T18:00:00Z"),
      answer("saved-question", question, "2026-12-02T18:00:20Z"),
    ], plan({ status: "needs_input", metadata: { clarifying_question: question } }));

    const card = screen.getByRole("status", { name: "Quote plan needs input" });
    expectBefore(screen.getByText(GOAL), card);
    expect(screen.getAllByText(question)).toHaveLength(1);
    expect(screen.getByRole("textbox", { name: "Message Genie" })).toBeEnabled();
  });

  it("puts a resumed clarification after the supplied detail while keeping the earlier question", () => {
    const oldQuestion = "How many scanners should this cover?";
    const detail = "One scanner, shared between two sites";
    const newQuestion = "Which site should receive the scanner?";
    renderPanel([
      user("request", GOAL, "2026-12-02T18:00:00Z"),
      answer("first-question", oldQuestion, "2026-12-02T18:00:20Z"),
      user("clarification", detail, "2026-12-02T18:02:00Z"),
      answer("second-question", newQuestion, "2026-12-02T18:02:20Z"),
    ], plan({ status: "needs_input", metadata: { clarifying_question: newQuestion, clarifications: [detail] } }));

    const card = screen.getByRole("status", { name: "Quote plan needs input" });
    expectBefore(screen.getByText(oldQuestion), screen.getByText(detail));
    expectBefore(screen.getByText(detail), card);
    expect(screen.getAllByText(newQuestion)).toHaveLength(1);
  });

  it("shows cancellable follow-up progress while an earlier applied plan remains visible", async () => {
    const onCancel = vi.fn();
    renderPanel([
      user("request", GOAL, "2026-12-02T18:00:00Z"),
      user("followup", FOLLOW_UP, "2026-12-02T18:02:00Z"),
    ], plan(), { busy: true, planOriginMessageId: "request", onCancel });

    const progress = screen.getByRole("status", { name: "Genie progress" });
    expectBefore(screen.getByLabelText("Quote plan review"), screen.getByText(FOLLOW_UP));
    expectBefore(screen.getByText(FOLLOW_UP), progress);
    await userEvent.setup().click(within(progress).getByRole("button", { name: /^Cancel$/ }));
    expect(onCancel).toHaveBeenCalledOnce();
  });
});
