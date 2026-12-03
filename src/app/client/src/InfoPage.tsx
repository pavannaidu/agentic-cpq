import { Button } from "@databricks/appkit-ui/react";
import { ArrowLeft, ArrowUpRight } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";

type WorkspaceAssetLink = { label: string; url: string };

const STEPS: { title: string; content: ReactNode }[] = [
  {
    title: "Choose an account",
    content: <>Search the account picker and select a customer. Use <strong>New account</strong> to add one, or <strong>Account details</strong> to update contacts and delivery details.</>,
  },
  {
    title: "Start or reopen a quote",
    content: <><strong>New quote</strong> starts a blank quote for the selected account; <strong>History</strong> reopens saved work. Open <strong>Quote details</strong> beside the quote title to add a name, references and terms, then <strong>Save details</strong>.</>,
  },
  {
    title: "Build and refine with Genie",
    content: <>Describe your goal, quantities and budget, or use <strong>Add product</strong> to search the catalog. Review the proposed scope and prices, then choose <strong>Confirm &amp; apply</strong>. Use <strong>New thread</strong> for a separate discussion and the thread picker to reopen earlier ones. Threads are shared with authorized quote viewers.</>,
  },
  {
    title: "Complete approval when required",
    content: <>Choose <strong>Request approval</strong> and add a business justification. An authorized <strong>Manager</strong> or <strong>Regional VP</strong> reviews it in <strong>History → Pending approvals</strong>. The demo user menu can simulate these roles when the signed-in user has access. Commercial edits may require <strong>Request approval again</strong>.</>,
  },
  {
    title: "Finalize the customer quote",
    content: <>Once required approval is current, choose <strong>Finalize &amp; download</strong> to save the final quote and download its PDF. This locks the quote. You can <strong>View PDF</strong> or <strong>Download PDF</strong> again anytime. Use <strong>Create new version</strong> for later edits.</>,
  },
  {
    title: "Record the customer response",
    content: <>Choose <strong>Record customer status</strong>, select Sent, Accepted or Declined, add a PO reference when relevant, then <strong>Save customer status</strong>. Accepted quotes offer <strong>Download order handoff</strong>.</>,
  },
];

const EXAMPLES = [
  {
    title: "Build options",
    prompt: "Equip three new operatories. Compare cost-conscious and upgraded options using account pricing. Include installation, consumables, Equipment Care and shared equipment. Preview only.",
  },
  {
    title: "Change the scope",
    prompt: "Change this quote to four operatories. Keep the scanner, compressor and training at one. Scale per-room equipment, care, installation and consumables to four. Preview the changes.",
  },
  {
    title: "Review a quote",
    prompt: "Review this quote: summarize scope, amount, approval and customer details. Flag anything to verify before sharing. Do not change it or create another version.",
  },
];

export function InfoPage() {
  const [assetLinks, setAssetLinks] = useState<WorkspaceAssetLink[]>([]);
  useEffect(() => {
    let active = true;
    fetch("/api/workspace-assets")
      .then((response) => response.ok ? response.json() : null)
      .then((payload: { links?: WorkspaceAssetLink[] } | null) => {
        if (active && Array.isArray(payload?.links)) setAssetLinks(payload.links);
      })
      .catch(() => { /* Optional workspace links must not interrupt the guide. */ });
    return () => { active = false; };
  }, []);

  return (
    <div className="info-page">
      <a className="info-skip-link" href="#info-content">Skip to content</a>
      <header className="info-header">
        <a className="info-brand" href="/" aria-label="Agentic CPQ workspace">Agentic CPQ</a>
        <Button variant="outline" size="sm" asChild>
          <a href="/"><ArrowLeft aria-hidden="true" /> Quote workspace</a>
        </Button>
      </header>

      <main className="info-content" id="info-content" tabIndex={-1}>
        <div className="info-intro">
          <p className="info-kicker">User guide</p>
          <h1>How to use Agentic CPQ</h1>
          <p>Create a quote, refine it with Genie, and take it through approval and customer follow-up.</p>
        </div>

        <div className="info-guide-layout">
          <section aria-label="Quote workflow">
            <ol className="info-steps">
              {STEPS.map(({ title, content }, index) => (
                <li key={title}>
                  <span className="info-step-number" aria-hidden="true">{index + 1}</span>
                  <div><h2>{title}</h2><p>{content}</p></div>
                </li>
              ))}
            </ol>
          </section>

          <aside className="info-examples" aria-labelledby="info-examples-title">
            <h2 id="info-examples-title">Try asking Genie</h2>
            {EXAMPLES.map(({ title, prompt }) => (
              <div className="info-example" key={title}>
                <h3>{title}</h3>
                <blockquote>{prompt}</blockquote>
              </div>
            ))}
          </aside>
        </div>

        <p className="info-scope-note">Customer status is recorded manually. The app does not send email or place an order.</p>
        {assetLinks.length > 0 && (
          <nav className="info-assets" aria-label="Databricks workspace assets">
            {assetLinks.map(({ label, url }) => (
              <a key={url} href={url} target="_blank" rel="noopener noreferrer">
                {label}<ArrowUpRight aria-hidden="true" size={14} />
              </a>
            ))}
          </nav>
        )}
      </main>
      <footer className="info-footer">Powered by <strong>Databricks</strong></footer>
    </div>
  );
}
