# Agentic CPQ: five-minute presenter guide

**Story:** a seller turns a practice expansion goal into a priced proposal, adapts the scope, reviews it with Genie, obtains approval, and produces a quote PDF. People confirm commercial changes; the app enforces pricing, version, and approval checks.

## Prepare

- Use a disposable demo deployment and a **recording-only synthetic quote**. Preserve existing quotes. Use Cedar Grove Dental if available, or select/create another synthetic practice. Start **New quote**, accepting **Save & start new** if existing work needs preserving. If already on a pristine blank quote, use it directly. Name it `Demo — Practice Expansion`.
- Verify catalog search, account pricing, Genie responses, History, PDF generation, and the required reviewer access work. Use an account/scope that routes to VP approval under the existing rules; do not change global thresholds just for the presentation.
- Confirm the signed-in presenter is authorized for Seller and Regional VP views. The role menu simulates authorized roles; it does not grant access. Have a second synthetic practice ready with a saved quote; the recording uses BrightSmile Orthodontics.
- Prepare synthetic customer details: contact `Demo Contact`, email `contact@example.invalid`, reference `DEMO-EXPANSION`, and address `100 Example Avenue, Demo City, IL 60000`. Use suitable future validity/delivery dates and supported payment terms.
- Model processing time varies. The timeline below is a narration target; pause for live results or trim waiting from a recording. Show returned results and confirmations before describing success.

For installation and prerequisites, see [setup](../setup/README.md); for the agent/data flow, see [architecture](../docs/architecture.md).

## Run of show

| Time | Show and say |
| --- | --- |
| **0:00–0:20** | Select the synthetic practice and open **New quote**. “We are preparing an equipment expansion for this practice, using its account context and catalog pricing.” |
| **0:20–1:05** | Send **Build** below. Inspect the proposal’s products, care, total, and approval impact. Open **Details** if useful. **Confirm & apply**. “Genie proposes the scope; the seller reviews it before the quote pane changes.” |
| **1:05–1:35** | Send **Expand**. Show quantities and the price difference before confirming. “Room equipment scales to four. Shared scanning and training stay at one.” Apply the proposal and show the updated quote. |
| **1:35–2:00** | Start **New thread** and send **Review**. “A fresh conversation reviews the existing quote without changing it.” Show the findings, then the thread picker: the build discussion and review remain attached to this quote and shared with people authorized to access it. |
| **2:00–2:25** | Complete **Quote details** with synthetic contact, billing/shipping, validity, delivery, and commercial terms; save. “Readiness includes the customer information needed to produce the document.” |
| **2:25–3:05** | Choose **Request VP approval** and enter the justification below. Switch to the authorized **Regional VP** view. Open **History → Pending approvals**, select this quote, and choose **Open quote**. Review the scope and amount, then use the workspace’s single decision form to **Approve** with a comment. “The decision is recorded against this commercial revision.” |
| **3:05–3:25** | Return to **Seller** and confirm the recorded approval. **Finalize & download**. Show **View PDF / Download PDF** and the generated state. Reopen it through **History**. “Finalization locks the quote; opening or downloading its PDF does not create another revision. Later commercial changes use a new version.” |
| **3:25–3:45** | Switch to the second synthetic practice and show its saved quote, account pricing, care coverage, and contextual suggestions. “Each practice resumes its own quote context.” Do not edit that quote during this walkthrough. |
| **3:45–4:25** | From the user menu, open **Workspace settings** if authorized. Show **Quote PDF** branding, layout, terms, list-price and savings options; then **Quote rules** review thresholds, seller pricing controls, and eligible care additions. “Shared defaults keep document presentation and commercial checks consistent.” Inspect only; close without saving. |
| **4:25–5:00** | Return to the expansion quote and its threads. “We have moved from a request to a reviewed, approved, shareable quote, with the conversation preserved. Genie helps move the work forward while people control commercial decisions.” |

## Copy-and-paste prompts

**Build**

> Create a quote for three new operatories. Include core chairs, delivery units, electric handpieces, consumables, installation, one shared chairside scanner and one training session. Add Equipment Care and use account pricing. Preview one option.

**Expand**

> Expand this quote to four operatories. Scale chairs, delivery units, handpieces, consumables, installation and their care coverage to four. Keep the scanner, scanner care and training at one. Preview the changes to this same quote.

**Review — in a new thread**

> Review this quote for completeness and approval readiness. Check room quantities, shared equipment, Equipment Care, account pricing, and missing customer or delivery details. Do not change the quote.

**Approval justification**

> Recording-only demo: four-operatory expansion using account pricing and Equipment Care. The shared scanner and training remain at one.

**Reviewer comment**

> Approved for the recording-only demo. Scope, account pricing, and care coverage reviewed; proceed with the agreed commercial terms.

## Reset and boundaries

Keep the finalized demo quote in History. For another run, start a **New quote**; use **Create new version** only when deliberately revising the generated quote. Return to Seller and the desired practice. Leave existing quotes, accounts, and workspace settings intact; never reset shared seed data to restart a presentation.

Do not imply that approval emails were sent, an order was placed, or the PDF was delivered automatically. This flow generates a document for sharing; customer communication and order submission remain outside the app.
