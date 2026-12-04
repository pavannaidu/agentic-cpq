import type { ConversationMessage, QuotePlan } from "./types";

export interface QuotePlanPlacement {
  /** Insert before this index in the original, unfiltered message array. */
  index: number;
  redundantMessageId?: string;
}

/** The durable text counterpart of a plan card, kept when a newer card replaces it. */
export function quotePlanResponse(plan: QuotePlan): string | undefined {
  if (!["needs_input", "ready", "completed", "ready_for_pdf", "awaiting_approval"].includes(plan.status)) return undefined;
  const metadata = plan.metadata;
  const clarification = metadata?.clarification;
  const question = text(metadata?.clarifying_question)
    || (typeof clarification === "string" ? text(clarification)
      : clarification && typeof clarification === "object" && "question" in clarification ? text(clarification.question) : "");
  return question || text(metadata?.summary)
    || (plan.scenarios?.length ? `Prepared ${plan.scenarios.length} grounded quote option(s).` : "Quote plan prepared.");
}

interface MatchScore {
  identities: number;
  matches: number;
  timeDistance: number;
}

/** Reconcile optimistic turns with a chronological server page, without text-set deduplication. */
export function mergeConversationMessages(
  current: ConversationMessage[],
  persisted: ConversationMessage[],
): ConversationMessage[] {
  const scores: MatchScore[][] = Array.from({ length: current.length + 1 }, () =>
    Array.from({ length: persisted.length + 1 }, () => ({ identities: 0, matches: 0, timeDistance: 0 })));
  const choices: ("match" | "current" | "persisted")[][] = Array.from({ length: current.length }, () => []);
  for (let i = current.length - 1; i >= 0; i -= 1) {
    for (let j = persisted.length - 1; j >= 0; j -= 1) {
      let best = scores[i + 1][j];
      let choice: "match" | "current" | "persisted" = "current";
      if (betterScore(scores[i][j + 1], best)) {
        best = scores[i][j + 1];
        choice = "persisted";
      }
      if (sameTurn(current[i], persisted[j])) {
        const next = scores[i + 1][j + 1];
        const leftTime = messageTime(current[i]);
        const rightTime = messageTime(persisted[j]);
        const candidate = {
          identities: next.identities + Number(current[i].id === persisted[j].id),
          matches: next.matches + 1,
          timeDistance: next.timeDistance + (leftTime != null && rightTime != null ? Math.abs(leftTime - rightTime) : 0),
        };
        if (!betterScore(best, candidate)) {
          best = candidate;
          choice = "match";
        }
      }
      scores[i][j] = best;
      choices[i][j] = choice;
    }
  }

  const result: ConversationMessage[] = [];
  let currentStart = 0;
  let persistedStart = 0;
  let i = 0;
  let j = 0;
  while (i < current.length && j < persisted.length) {
    if (choices[i][j] === "match") {
      appendUnmatched(result, current.slice(currentStart, i), persisted.slice(persistedStart, j));
      result.push(authoritativeMessage(current[i], persisted[j]));
      currentStart = ++i;
      persistedStart = ++j;
    } else if (choices[i][j] === "current") i += 1;
    else j += 1;
  }
  appendUnmatched(result, current.slice(currentStart), persisted.slice(persistedStart));
  return result;
}

function betterScore(left: MatchScore, right: MatchScore): boolean {
  return left.identities !== right.identities ? left.identities > right.identities
    : left.matches !== right.matches ? left.matches > right.matches
      : left.timeDistance < right.timeDistance;
}

function sameTurn(local: ConversationMessage, saved: ConversationMessage): boolean {
  if (local.id === saved.id) return true;
  // A different server ID is a different turn, even when someone repeats a prompt.
  if (/^(?:thread-message-|saved-)/.test(local.id) || local.role !== saved.role || local.kind !== saved.kind) return false;
  if (!("content" in local) || !("content" in saved) || !sameText(local.content, saved.content)) return false;
  if (local.role === "user" && saved.role === "user" && local.authorEmail && saved.authorEmail
      && local.authorEmail.toLowerCase() !== saved.authorEmail.toLowerCase()) return false;
  const localTime = messageTime(local);
  const savedTime = messageTime(saved);
  // Persistence follows submission. Do not consume a genuinely later repeated prompt.
  return localTime == null || savedTime == null || localTime <= savedTime + 5000;
}

function authoritativeMessage(local: ConversationMessage, saved: ConversationMessage): ConversationMessage {
  const clientId = local.clientId || (!/^(?:thread-message-|saved-)/.test(local.id) ? local.id : undefined);
  if (local.role === "assistant" && local.kind === "answer" && saved.role === "assistant" && saved.kind === "answer") {
    return { ...local, ...saved, ...(clientId ? { clientId } : {}), evidence: saved.evidence ?? local.evidence, error: saved.error ?? local.error };
  }
  return { ...local, ...saved, ...(clientId ? { clientId } : {}) } as ConversationMessage;
}

function appendUnmatched(result: ConversationMessage[], current: ConversationMessage[], persisted: ConversationMessage[]): void {
  let i = 0;
  let j = 0;
  while (i < current.length || j < persisted.length) {
    if (i === current.length) result.push(persisted[j++]);
    else if (j === persisted.length) result.push(current[i++]);
    else {
      const currentTime = messageTime(current[i]);
      const persistedTime = messageTime(persisted[j]);
      const currentId = /^thread-message-(\d+)$/.exec(current[i].id);
      const persistedId = /^thread-message-(\d+)$/.exec(persisted[j].id);
      const serverFirst = currentTime != null && persistedTime != null
        ? persistedTime < currentTime
        : currentId && persistedId && Number(persistedId[1]) < Number(currentId[1]);
      result.push(serverFirst ? persisted[j++] : current[i++]);
    }
  }
}

/** Keep a quote result beside the exchange that produced it, ahead of later questions. */
export function quotePlanPlacement(
  messages: ConversationMessage[],
  plan: QuotePlan,
  originMessageId?: string,
): QuotePlanPlacement {
  const explicitOrigin = originMessageId
    ? messages.findIndex((message) => (message.id === originMessageId || message.clientId === originMessageId) && message.role === "user")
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
  const responsePrefix = `plan-response-${plan.plan_id}-`;
  const redundant = messages.slice(origin + 1, end).find((message) => message.role === "assistant"
    && message.kind === "answer" && !message.evidence && !message.error
    && ([message.id, message.clientId].some((id) => id?.startsWith(responsePrefix))
      || (![message.id, message.clientId].some((id) => id?.startsWith("plan-response-"))
        && summaries.some((summary) => sameText(message.content, summary)))));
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
