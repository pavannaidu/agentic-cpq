import { describe, expect, it } from "vitest";
import { mergeConversationMessages, quotePlanPlacement, quotePlanResponse } from "./conversationTimeline";
import type { ConversationMessage, QuotePlan } from "./types";

const plan: QuotePlan = {
  plan_id: "plan-1", account_id: "account-1", draft_order_id: "draft-1",
  base_draft_version: 1, revision: 2, goal: "Build a scanner quote", status: "ready_for_pdf",
  created_at: "2026-12-02T20:00:00Z", updated_at: "2026-12-02T22:00:00Z",
  metadata: { summary: "The scanner configuration is ready." },
};

const user = (id: string, content: string, createdAt?: string): Extract<ConversationMessage, { role: "user" }> => ({ id, role: "user", kind: "text", content, createdAt });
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

  it("replaces its own live reply when confirmation changes the plan summary", () => {
    const responseId = `plan-response-${plan.plan_id}-request`;
    const messages = [user("request", plan.goal), answer(responseId, "Original preview summary"), user("follow-up", "What next?")];
    const confirmed: QuotePlan = { ...plan, status: "awaiting_approval", metadata: { summary: "Applied; approval is now required." } };
    expect(quotePlanPlacement(messages, confirmed, "request")).toEqual({ index: 2, redundantMessageId: responseId });
  });

  it("recognizes the current plan's reply through its reconciled server alias", () => {
    const messages = mergeConversationMessages(
      [user("request", plan.goal), answer(`plan-response-${plan.plan_id}-request`, "Original preview summary")],
      [user("thread-message-10", plan.goal), answer("thread-message-11", "Original preview summary")],
    );
    const confirmed: QuotePlan = { ...plan, status: "awaiting_approval", metadata: { summary: "Applied; approval is now required." } };
    expect(quotePlanPlacement(messages, confirmed, "request")).toEqual({ index: 2, redundantMessageId: "thread-message-11" });
  });

  it("keeps replies belonging to other plans even when their text matches", () => {
    const messages = [
      user("request", plan.goal),
      answer("plan-response-other-plan-request", plan.metadata!.summary!),
      answer(`plan-response-${plan.plan_id}-request`, "An earlier preview of this plan"),
    ];
    expect(quotePlanPlacement(messages, plan, "request")).toEqual({ index: 3, redundantMessageId: `plan-response-${plan.plan_id}-request` });
    expect(quotePlanPlacement(messages.slice(0, 2), plan, "request")).toEqual({ index: 2 });
  });

  it("keeps evidenced and errored replies even when they have the current plan identity", () => {
    const evidence = { citations: [], sql: "", columns: [], rows: [], checks: [], freshness: [], tools: [], truncated: false };
    const response = { id: `plan-response-${plan.plan_id}-request`, role: "assistant" as const, kind: "answer" as const, content: "Original preview summary" };
    expect(quotePlanPlacement([user("request", plan.goal), { ...response, evidence }], plan, "request")).toEqual({ index: 2 });
    expect(quotePlanPlacement([user("request", plan.goal), { ...response, error: true }], plan, "request")).toEqual({ index: 2 });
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

describe("quotePlanResponse", () => {
  it("keeps the prepared summary as the historical assistant response", () => {
    expect(quotePlanResponse(plan)).toBe(plan.metadata!.summary);
    expect(quotePlanResponse({ ...plan, metadata: { summary: "  Updated scope.  " } })).toBe("Updated scope.");
  });

  it("prefers the clarification question, including older nested metadata", () => {
    expect(quotePlanResponse({ ...plan, status: "needs_input", metadata: { summary: "Scope so far", clarifying_question: "How many rooms?" } })).toBe("How many rooms?");
    expect(quotePlanResponse({ ...plan, status: "needs_input", metadata: { clarification: { question: "Which site?" } } })).toBe("Which site?");
    expect(quotePlanResponse({ ...plan, status: "needs_input", metadata: { clarification: "Which site?" } })).toBe("Which site?");
  });

  it("uses the server's prepared-plan fallback without creating premature answers", () => {
    expect(quotePlanResponse({ ...plan, metadata: {}, scenarios: [{ scenario_id: "one", title: "Recommended" }] })).toBe("Prepared 1 grounded quote option(s).");
    expect(quotePlanResponse({ ...plan, metadata: {} })).toBe("Quote plan prepared.");
    for (const status of ["planning", "applying", "failed", "cancelled", "stale"] as const) {
      expect(quotePlanResponse({ ...plan, status })).toBeUndefined();
    }
  });
});

describe("mergeConversationMessages", () => {
  it("replaces optimistic IDs with the saved turn while retaining evidence and attribution", () => {
    const evidence = { citations: [], sql: "", columns: [], rows: [], checks: [], freshness: [], tools: [], truncated: false };
    const local: ConversationMessage[] = [
      { ...user("user-local", "Build a quote", "2026-12-04T10:00:00Z"), authorEmail: "seller@example.invalid", authorName: "Seller", authorRole: "seller" },
      { id: "plan-response-plan-1-user-local", role: "assistant", kind: "answer", content: "Scope ready", evidence, createdAt: "2026-12-04T10:00:02Z" },
    ];
    const saved: ConversationMessage[] = [
      { ...user("thread-message-11", "Build a quote", "2026-12-04T10:00:03Z"), authorEmail: "seller@example.invalid", authorName: "Avery", authorRole: "seller" },
      { id: "thread-message-12", role: "assistant", kind: "answer", content: "Scope ready", createdAt: "2026-12-04T10:00:03Z" },
    ];
    const original = structuredClone(local);
    const merged = mergeConversationMessages(local, saved);
    expect(merged.map((message) => message.id)).toEqual(["thread-message-11", "thread-message-12"]);
    expect(merged[0]).toMatchObject({ authorName: "Avery", authorEmail: "seller@example.invalid", authorRole: "seller" });
    expect(merged[1]).toMatchObject({ evidence, createdAt: "2026-12-04T10:00:03Z" });
    expect(local).toEqual(original);
  });

  it("matches repeated prompts one-to-one rather than collapsing their text", () => {
    const local = [user("user-first", "Use four rooms"), answer("answer-first", "Updated"), user("user-second", "Use four rooms"), answer("answer-second", "Updated")];
    const saved = [user("thread-message-1", "Use four rooms"), answer("thread-message-2", "Updated"), user("thread-message-3", "Use four rooms"), answer("thread-message-4", "Updated")];
    expect(mergeConversationMessages(local, saved).map((message) => message.id)).toEqual(saved.map((message) => message.id));
  });

  it("keeps distinct persisted repeated turns, including a newly added shared message", () => {
    const earlier = user("thread-message-1", "Use four rooms", "2026-12-04T09:00:00Z");
    const latest = user("thread-message-2", "Use four rooms", "2026-12-04T10:00:00Z");
    expect(mergeConversationMessages([earlier], [latest]).map((message) => message.id)).toEqual([earlier.id, latest.id]);
  });

  it("does not consume an unsaved later repetition when an older page arrives", () => {
    const pending = user("user-later", "Use four rooms", "2026-12-04T10:05:00Z");
    const saved = user("thread-message-1", "Use four rooms", "2026-12-04T10:00:00Z");
    expect(mergeConversationMessages([pending], [saved]).map((message) => message.id)).toEqual([saved.id, pending.id]);
  });

  it("uses the closest timestamp for a repeated optimistic prompt outside the current page", () => {
    const earlier = user("user-earlier", "Use four rooms", "2026-12-04T09:00:00Z");
    const latest = user("user-latest", "Use four rooms", "2026-12-04T10:00:00Z");
    const saved = user("thread-message-12", "Use four rooms", "2026-12-04T10:00:02Z");
    expect(mergeConversationMessages([earlier, latest], [saved]).map((message) => message.id)).toEqual([earlier.id, saved.id]);
  });

  it("preserves earlier paged history and places the new answer after its saved request", () => {
    const earlier = [user("thread-message-1", "Earlier scope"), answer("thread-message-2", "Earlier response")];
    const local = user("user-local", "Include care");
    const saved = [user("thread-message-3", "Include care"), answer("thread-message-4", "Care included")];
    expect(mergeConversationMessages([...earlier, local], saved).map((message) => message.id)).toEqual(["thread-message-1", "thread-message-2", "thread-message-3", "thread-message-4"]);
  });

  it("inserts newly persisted messages between known stable IDs", () => {
    const first = user("thread-message-1", "Build a quote");
    const second = user("thread-message-3", "Include care");
    const saved = [first, answer("thread-message-2", "Quote ready"), second, answer("thread-message-4", "Care included")];
    expect(mergeConversationMessages([first, second], saved)).toEqual(saved);
  });

  it("keeps the explicit origin after a long repeated request receives its server ID", () => {
    const goal = "Build a scanner quote";
    const earlier = [
      user("thread-message-1", goal, "2026-12-04T10:01:59Z"),
      answer("thread-message-2", "Earlier option"),
    ];
    const local = user("user-second", goal, "2026-12-04T10:02:00Z");
    const saved = [
      ...earlier,
      user("thread-message-3", goal, "2026-12-04T10:03:00Z"),
      answer("thread-message-4", "Later option"),
    ];
    const merged = mergeConversationMessages([...earlier, local], saved);
    const active = { ...plan, goal, created_at: "2026-12-04T10:02:00Z", metadata: { summary: "Later option" } };
    expect(merged[2]).toMatchObject({ id: "thread-message-3", clientId: "user-second" });
    expect(quotePlanPlacement(merged, active, "user-second")).toEqual({ index: 4, redundantMessageId: "thread-message-4" });
    const refreshed = mergeConversationMessages(merged, saved);
    expect(refreshed[2]).toMatchObject({ id: "thread-message-3", clientId: "user-second" });
    expect(quotePlanPlacement(refreshed, active, "user-second")).toEqual({ index: 4, redundantMessageId: "thread-message-4" });
    expect(refreshed[0].clientId).toBeUndefined();
    expect(refreshed[1].clientId).toBeUndefined();
    expect(refreshed[3].clientId).toBeUndefined();
  });

  it("does not match identical shared prompts submitted by different people", () => {
    const local = { ...user("user-local", "Include care"), authorEmail: "seller@example.invalid" };
    const saved = { ...user("thread-message-1", "Include care"), authorEmail: "manager@example.invalid" };
    expect(mergeConversationMessages([local], [saved])).toHaveLength(2);
  });

  it("keeps either side when the other page is empty", () => {
    const messages = [user("thread-message-1", "Build a quote")];
    expect(mergeConversationMessages(messages, [])).toEqual(messages);
    expect(mergeConversationMessages([], messages)).toEqual(messages);
  });
});
