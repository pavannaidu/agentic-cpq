export type QuoteRequestIntent = "edit" | "document" | "read";

const EDIT_ACTION = /\b(?:add|remove|delete|replace|swap|change|update|revise|edit|set|increase|decrease|reduce|expand|scale|trim|make|build|create|compose|prepare|stage|apply|rebalance|optimize|adjust|equip|configure|defer|omit|drop)\b/i;
const READ_INTRO = /^(?:what|how|why|which|when|where|who|should|would|does|do|is|are|can i|could i|tell me|explain|review|research|show|summari[sz]e|analy[sz]e|compare)\b/i;
const QUESTION_INTRO = /^(?:what|how|why|which|when|where|who|should|would|does|do|is|are|can i|could i)\b/i;
const NEGATION = /\b(?:no|not|never|without|avoid|(?:don|doesn|didn|won|wouldn|can|couldn|shouldn|mustn)['’]t|cannot)\b/i;
const PDF_ACTION = /\b(?:create|prepare|make|update|generate|download|export|print|regenerate|refresh)\s+(?:(?:a|an|the|this|that|my|our|current|existing|updated|new|another|same)\s+)*(?:quote\s+)?pdfs?\b/gi;
const QUOTE_TO_PDF = /\b(?:make|prepare|create|export|print)\s+(?:(?:this|that|the|my|our|current|existing)\s+)*quote\s+(?:as|into|in|a)\s+(?:a\s+)?pdf\b/gi;
const READINESS_PREPARATION = /\bprepare\s+(?:(?:the|this|that|my|our|current|existing|saved)\s+)*quote\s+for\s+(?:customer\s+review|review|sending)\b/gi;

function withoutCourtesy(text: string): string {
  return text.trim().replace(/^(?:(?:please|can you|could you|would you|will you)\s+)+/i, "");
}

function requestsOptions(text: string): boolean {
  if (/^(?:compare|show)\b/i.test(text)
    && /\b(?:these|existing|saved|current)\s+(?:quote\s+)?(?:options|alternatives|versions|scenarios|packages|bundles)\b/i.test(text)) return false;
  return /\b(?:compare|show|construct|prepare|create|build|make|compose)\b/i.test(text)
    && /\b(?:options|alternatives|versions|scenarios|packages|bundles)\b/i.test(text)
    && /\b(?:quote|essential|complete|future[ -]ready)\b/i.test(text)
    && (!READ_INTRO.test(text) || /^(?:compare|show)\b/i.test(text));
}

function withoutDocumentWork(text: string): string {
  return text.replace(PDF_ACTION, " ").replace(QUOTE_TO_PDF, " ").replace(READINESS_PREPARATION, " ");
}

function affirmativeEdit(text: string): boolean {
  const commercial = withoutCourtesy(withoutDocumentWork(text));
  if (requestsOptions(commercial)) return true;
  if (READ_INTRO.test(commercial)) return false;
  return EDIT_ACTION.test(commercial)
    || /\bbring\s+(?:this|it|that)(?:\s+(?:quote|order))?\s+(?:under|below|within)\s+(?:\$?\s*\d|(?:(?:a|the|my|our)\s+)?budget\b)/i.test(commercial);
}

/** Controls automatic working-copy creation; the original request still goes to the agent. */
export function quoteRequestIntent(prompt: string): QuoteRequestIntent {
  const text = withoutCourtesy(prompt.replace(/"[^"\n]*"|“[^”\n]*”|`[^`\n]*`|(?<!\w)'[^'\n]+'(?!\w)/g, " "));
  const mentionsPdf = /\bpdfs?\b/i.test(text);
  for (const sentence of text.split(/[.!?;]+/)) {
    if (!NEGATION.test(sentence) && requestsOptions(withoutCourtesy(withoutDocumentWork(sentence)))) return "edit";
    let negated = false;
    let question = QUESTION_INTRO.test(withoutCourtesy(sentence));
    for (const part of sentence.split(/\b(and|then|also|but)\b/i)) {
      if (/^(?:and|then|also|but)$/i.test(part)) {
        if (/^but$/i.test(part)) { negated = false; question = false; }
        continue;
      }
      const clause = withoutCourtesy(part);
      const negative = NEGATION.exec(clause);
      const affirmative = negative ? clause.slice(0, negative.index) : clause;
      if (!negated && !question && affirmativeEdit(affirmative)) return "edit";
      // A shared "do not … and …" stays negative until a new sentence or explicit contrast.
      if (negative && negative[0].toLowerCase() !== "without") negated = true;
    }
  }
  return mentionsPdf ? "document" : "read";
}
