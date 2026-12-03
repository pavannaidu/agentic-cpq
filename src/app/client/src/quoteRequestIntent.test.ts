import { describe, expect, it } from "vitest";
import { quoteRequestIntent } from "./quoteRequestIntent";

describe("quote request intent", () => {
  it.each([
    "Create a PDF without changes",
    "Prepare the PDF without changing any prices.",
    "Update the PDF, do not change the quote.",
    "Don't change the quote. Create a PDF.",
    "Create a PDF of this quote and do not add any products.",
    "Please make a PDF of the quote as-is.",
    "Create another PDF of the same quote.",
    "Make this quote into a PDF.",
    "Create a PDF. The customer said “do not change anything”.",
    "Create a PDF and don't change prices or add care.",
    "Without making changes, prepare a PDF.",
    "Create a PDF of the existing quote options.",
    "No prices should change. Create a PDF.",
    "Avoid any change to the quote. Prepare a PDF.",
  ])("keeps document-only and negated changes on the current version: %s", (prompt) => {
    expect(quoteRequestIntent(prompt)).toBe("document");
  });

  it.each([
    "Do not change any prices. Add another scanner.",
    "Don't change prices; add another scanner.",
    "Do not change prices, but add a scanner.",
    "Create a PDF and add another scanner.",
    "Create a PDF without changing prices and add another scanner.",
    "Prepare the saved quote for customer review and remove the scanner.",
    "Add a scanner without changing any existing unit prices.",
    "Show essential, complete, and future-ready versions.",
    "Show quote options.",
    "What if we add a scanner? Remove training.",
    "What if we add a scanner, but remove training.",
    "Keep two rooms and training, defer the scanner, and bring this below $75,000.",
  ])("recognizes affirmative commercial actions around constraints: %s", (prompt) => {
    expect(quoteRequestIntent(prompt)).toBe("edit");
  });

  it.each([
    "Prepare the saved quote for customer review",
    "Please prepare this quote for sending.",
    "Prepare quote for customer review.",
    "Do not change prices or add another scanner.",
    "Do not remove the scanner and add care.",
    "Never change the existing unit prices.",
    "Explain why the buyer said 'add another scanner'.",
    "Review the customer's “remove the scanner” request without changes.",
    "What would change if we add another scanner?",
    "Explain how to compare quote options.",
    "What if we add a scanner and remove training?",
    "Should we add a scanner and remove training?",
    "Compare these existing quote options and explain their totals.",
    "Show current quote options.",
    "Compare saved alternatives.",
    "Show these scenarios.",
  ])("leaves review, quoted examples and negative-only instructions read-only: %s", (prompt) => {
    expect(quoteRequestIntent(prompt)).toBe("read");
  });
});
