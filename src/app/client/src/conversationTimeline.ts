import type { ConversationMessage, QuotePlan } from "./types";

export interface QuotePlanPlacement {
  /** Insert before this index in the original, unfiltered message array. */
  index: number;
  redundantMessageId?: string;
}

/** Keep a quote result beside the exchange that produced it, ahead of later questions. */
export function quotePlanPlacement(
  messages: ConversationMessage[],
  plan: QuotePlan,
  originMessageId?: string,
): QuotePlanPlacement {
  const explicitOrigin = originMessageId
    ? messages.findIndex((message) => message.id === originMessageId && message.role === "user")
    : -1;
  const createdAt = parseTime(plan.created_at);
  const clarifications = clarificationInputs(plan);
  let origin = explicitOrigin;

  if (origin < 0) {
    origin = closestGoal(messages, plan.goal, createdAt);
    // Each saved clarification belongs to the next matching user exchange,
    // rather than an unrelated later follow-up that happens to repeat its text.
    for (const clarification of clarifications) {
      const match = messages.findIndex((message, index) => {
        const timestamp = messageTime(message);
        return index > origin && message.role === "user" && sameText(message.content, clarification)
          && (origin >= 0 || createdAt == null || timestamp == null || timestamp >= createdAt);
      });
      if (match >= 0) origin = match;
    }
  }

  if (origin < 0) {
    // An older request may be outside the current history page. The plan's
    // creation time remains stable when its confirmation or status changes.
    const boundary = createdAt == null ? -1 : messages.findIndex((message) => {
      const timestamp = messageTime(message);
      return timestamp != null && timestamp >= createdAt;
    });
    return { index: boundary < 0 ? messages.length : boundary };
  }

  const nextUser = messages.findIndex((message, index) => index > origin && message.role === "user");
  const end = nextUser < 0 ? messages.length : nextUser;
  const summaries = planSummaries(plan, clarifications.length > 0);
  const redundant = messages.slice(origin + 1, end).find((message) => message.role === "assistant"
    && message.kind === "answer" && !message.evidence && !message.error
    && summaries.some((summary) => sameText(message.content, summary)));
  return { index: end, ...(redundant ? { redundantMessageId: redundant.id } : {}) };
}

function closestGoal(messages: ConversationMessage[], goal: string, createdAt: number | undefined): number {
  const matches = messages.flatMap((message, index) => message.role === "user" && sameText(message.content, goal)
    ? [{ index, timestamp: messageTime(message) }] : []);
  if (matches.length === 0) return -1;
  if (createdAt == null) return matches[0].index;
  const dated = matches.flatMap((match) => match.timestamp == null ? [] : [{ index: match.index, distance: Math.abs(match.timestamp - createdAt) }]);
  if (dated.length === 0) return matches[0].index;
  return dated.reduce((closest, candidate) => candidate.distance < closest.distance ? candidate : closest).index;
}

function clarificationInputs(plan: QuotePlan): string[] {
  const values = plan.metadata?.clarifications;
  return Array.isArray(values) ? values.filter((value): value is string => typeof value === "string" && Boolean(value.trim())) : [];
}

function planSummaries(plan: QuotePlan, resumed: boolean): string[] {
  const metadata = plan.metadata;
  let question = text(metadata?.clarifying_question);
  if (!question) {
    const clarification = metadata?.clarification;
    question = typeof clarification === "string" ? clarification : clarification && typeof clarification === "object" && "question" in clarification
      ? text(clarification.question) : "";
  }
  const summary = text(metadata?.summary);
  const fallback = plan.scenarios?.length ? `Prepared ${plan.scenarios.length} grounded quote option(s).` : "Quote plan prepared.";
  return [question, summary, ...(!question && !summary ? [fallback, ...(resumed ? ["Quote plan updated."] : [])] : [])].filter(Boolean);
}

function sameText(left: string, right: string): boolean {
  return Boolean(right.trim()) && left.trim().replace(/\s+/g, " ") === right.trim().replace(/\s+/g, " ");
}

function text(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function parseTime(value: unknown): number | undefined {
  const timestamp = typeof value === "string" ? Date.parse(value) : Number.NaN;
  return Number.isFinite(timestamp) ? timestamp : undefined;
}

function messageTime(message: ConversationMessage): number | undefined {
  return parseTime(message.createdAt);
}
