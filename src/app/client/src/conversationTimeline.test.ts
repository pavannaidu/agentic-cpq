import { describe, expect, it } from "vitest";
import { quotePlanPlacement } from "./conversationTimeline";
import type { ConversationMessage, QuotePlan } from "./types";

const plan: QuotePlan = {
  plan_id: "plan-1", account_id: "account-1", draft_order_id: "draft-1",
  base_draft_version: 1, revision: 2, goal: "Build a scanner quote", status: "ready_for_pdf",
  created_at: "2026-12-02T20:00:00Z", updated_at: "2026-12-02T22:00:00Z",
  metadata: { summary: "The scanner configuration is ready." },
};

const user = (id: string, content: string, createdAt?: string): ConversationMessage => ({ id, role: "user", kind: "text", content, createdAt });
const answer = (id: string, content: string): ConversationMessage => ({ id, role: "assistant", kind: "answer", content });

describe("quotePlanPlacement", () => {
  it("keeps the original applied result ahead of a follow-up and its answer", () => {
    const messages = [user("goal", plan.goal), user("follow-up", "?"), answer("answer", "What would you like to change?")];
    expect(quotePlanPlacement(messages, plan)).toEqual({ index: 1 });
  });

  it("uses an explicit live origin even when the goal changed or repeats", () => {
    const messages = [user("older", plan.goal), user("live", "Use my clarified scope"), user("later", plan.goal)];
    expect(quotePlanPlacement(messages, plan, "live")).toEqual({ index: 2 });
  });

  it("ignores a missing or assistant-only explicit origin", () => {
    const messages = [user("goal", plan.goal), answer("answer", "Ready"), user("later", "What next?")];
    expect(quotePlanPlacement(messages, plan, "missing")).toEqual({ index: 2 });
    expect(quotePlanPlacement(messages, plan, "answer")).toEqual({ index: 2 });
  });

  it("replaces only the exact saved summary in its originating exchange", () => {
    const messages = [
      answer("older-summary", plan.metadata!.summary!),
      user("goal", `  Build a scanner\nquote  `),
      answer("detail", "I checked account pricing."),
      answer("summary", `  The scanner configuration\nis ready. `),
      user("follow-up", "Explain that"),
      answer("later-summary", plan.metadata!.summary!),
    ];
    expect(quotePlanPlacement(messages, plan)).toEqual({ index: 4, redundantMessageId: "summary" });
  });

  it("preserves evidence, errors, and extended summaries", () => {
    const evidence = { citations: [], sql: "", columns: [], rows: [], checks: [], freshness: [], tools: [], truncated: false };
    const messages: ConversationMessage[] = [
      user("goal", plan.goal),
      { ...answer("evidence", plan.metadata!.summary!), role: "assistant", kind: "answer", content: plan.metadata!.summary!, evidence },
      { id: "error", role: "assistant", kind: "answer", content: plan.metadata!.summary!, error: true },
      answer("extra", `${plan.metadata!.summary!} Review the quantities.`),
      user("follow-up", "Continue"),
    ];
    expect(quotePlanPlacement(messages, plan)).toEqual({ index: 4 });
  });

  it("chooses the repeated goal nearest stable creation time, ignoring later confirmation time", () => {
    const messages = [
      user("old", plan.goal, "2026-12-02T19:30:00Z"), answer("old-answer", "Earlier result"),
      user("goal", plan.goal, "2026-12-02T20:01:00Z"), answer("summary", plan.metadata!.summary!),
      user("later", plan.goal, "2026-12-02T22:00:00Z"),
    ];
    expect(quotePlanPlacement(messages, plan)).toEqual({ index: 4, redundantMessageId: "summary" });
  });

  it("uses the first matching goal when legacy messages have no timestamps", () => {
    const messages = [user("goal", plan.goal), user("later", plan.goal)];
    expect(quotePlanPlacement(messages, plan)).toEqual({ index: 1 });
  });

  it("anchors the resumed plan to its latest clarification, ahead of later questions", () => {
    const resumed: QuotePlan = { ...plan, metadata: { ...plan.metadata, clarifications: ["Three operatories", "Include care"] } };
    const messages = [
      user("goal", plan.goal), answer("question-1", "How many operatories?"),
      user("clarification-1", "Three operatories"), answer("question-2", "Include care?"),
      user("clarification-2", "Include care"), answer("summary", plan.metadata!.summary!),
      user("follow-up", "Why this scanner?"), answer("answer", "It fits the account."),
    ];
    expect(quotePlanPlacement(messages, resumed)).toEqual({ index: 6, redundantMessageId: "summary" });
  });

  it("does not move a resumed result to a later ordinary follow-up with the same text", () => {
    const resumed: QuotePlan = { ...plan, metadata: { ...plan.metadata, clarifications: ["Three"] } };
    const messages = [user("goal", plan.goal), user("clarification", "Three"), answer("summary", plan.metadata!.summary!), user("later", "Three")];
    expect(quotePlanPlacement(messages, resumed)).toEqual({ index: 3, redundantMessageId: "summary" });
  });

  it("handles a paged-out goal when its clarification remains visible", () => {
    const resumed: QuotePlan = { ...plan, metadata: { ...plan.metadata, clarifications: ["Three"] } };
    const messages = [
      user("unrelated-old", "Three", "2026-12-02T19:00:00Z"),
      user("clarification", "Three", "2026-12-02T20:05:00Z"), answer("summary", plan.metadata!.summary!),
      user("later", "Explain this", "2026-12-02T20:10:00Z"),
    ];
    expect(quotePlanPlacement(messages, resumed)).toEqual({ index: 3, redundantMessageId: "summary" });
  });

  it("recognizes an exact clarification question, including nested metadata", () => {
    const waiting: QuotePlan = { ...plan, status: "needs_input", metadata: { clarification: { question: "How many operatories?" } } };
    const messages = [user("goal", plan.goal), answer("question", "How many operatories?")];
    expect(quotePlanPlacement(messages, waiting)).toEqual({ index: 2, redundantMessageId: "question" });
  });

  it("recognizes the persisted default plan summary", () => {
    const defaultPlan: QuotePlan = { ...plan, metadata: {}, scenarios: [{ scenario_id: "one", title: "Recommended" }] };
    const messages = [user("goal", plan.goal), answer("summary", "Prepared 1 grounded quote option(s)."), user("next", "Explain")];
    expect(quotePlanPlacement(messages, defaultPlan)).toEqual({ index: 2, redundantMessageId: "summary" });
  });

  it("places a paged-out plan before later visible conversation without removing unrelated text", () => {
    const messages = [user("later", "Explain the care line", "2026-12-02T21:00:00Z"), answer("unrelated", plan.metadata!.summary!)];
    expect(quotePlanPlacement(messages, plan)).toEqual({ index: 0 });
  });

  it("uses a timestamp boundary when messages straddle the missing originating request", () => {
    const messages = [user("older", "An older question", "2026-12-02T19:00:00Z"), user("later", "A later question", "2026-12-02T21:00:00Z")];
    expect(quotePlanPlacement(messages, plan)).toEqual({ index: 1 });
  });

  it("handles empty histories and unknown legacy chronology without mutation", () => {
    expect(quotePlanPlacement([], plan)).toEqual({ index: 0 });
    const messages = [user("other", "Another question")];
    const original = structuredClone(messages);
    expect(quotePlanPlacement(messages, { ...plan, created_at: "invalid" })).toEqual({ index: 1 });
    expect(messages).toEqual(original);
  });
});
