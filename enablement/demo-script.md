# Agentic CPQ: from expansion request to an approved quote

**Audience:** MedTech equipment sellers, sales managers, regional VPs, and solution architects.

Equipment quoting often spans a catalog, account pricing, an approval conversation, and a customer document. A room-count change can send the seller back through all four. This demonstration follows **Riverfront Dental Group**, a synthetic practice adding operatories, as the seller composes a quote, changes its scope, gets the required human approval, and preserves the final PDF in one workspace.

**Show the outcome:** the buyer's goal becomes priced product lines; a later request changes the actual quote after confirmation; the approval and customer document correspond to that commercial revision. Show observed quantities and totals rather than promising savings or a fixed response time.

## Prepare the demonstration

1. Follow the [isolated installation guide](https://github.com/databricks-field-eng/agentic-cpq/blob/main/setup/README.md) or the [existing-deployment setup guide](https://github.com/databricks-field-eng/agentic-cpq/blob/main/docs/setup.md). Open the installed app; the [reference workspace](https://agentic-cpq-7474645380671326.aws.databricksapps.com/) requires authorized access.
2. Select **Riverfront Dental Group**. Prepare synthetic quote details and commercial terms; retain a saved three-room quote and a generated quote in **History** as fallbacks. Setup preserves existing data; do not reset fixtures to prepare a presentation.
3. Arrange an authorized Seller and the role required by the configured policy. The user-menu role picker only simulates views already authorized for the signed-in identity. A Manager cannot approve a VP-only request.

Allow approximately **five minutes of narration**, plus variable agent and approval wait time. Keep the prepared checkpoints available when time is constrained, and identify them as saved examples.

## Five-minute story

| Time | Action | What to demonstrate |
| --- | --- | --- |
| 0:00–0:30 | Choose **New quote** for Riverfront, saving current work if prompted. Open **Quote details** and save the prepared name and terms. | A new quote retains the selected account while keeping earlier work recoverable in History. Continue directly if already on a pristine blank quote. |
| 0:30–1:45 | Send **Compose** below. Answer a clarification card if needed. Inspect the returned option and **Details**, then choose **Confirm & apply**. | Account-priced catalog lines, quantities, Equipment Care and totals appear in the quote pane only after seller confirmation. Explain the alternatives actually returned. |
| 1:45–2:45 | Send **Edit**. Review the proposed differences, then **Confirm & apply**. | Per-room scope changes from three to four; requested shared equipment stays at one. The seller sees the commercial effect before committing it. Correct incomplete scope before confirming. |
| 2:45–3:30 | If required, choose the displayed **Request VP approval** or **Request manager approval**, add a justification, and submit. The authorized reviewer opens **History → Pending approvals**, reviews and approves. | Policy determines the required human role; approval applies to the current commercial contents. There is no universal Manager-then-VP chain. If the quote needs no approval, show that actual result. |
| 3:30–4:05 | Once approval is current, choose **Finalize & download**. Open the PDF. | Finalization preserves the customer document and locks commercial edits. **View PDF** and **Download PDF** reopen that document without creating a revision. |
| 4:05–5:00 | Choose **New thread** beside Genie and send **Review**. Reopen the earlier thread, then choose **Create new version**. | The agent can review the selected generated quote. Discussions stay with their quote revision; a new editable version preserves the original customer document. |

### Compose

> Equip three new operatories. Show a cost-conscious setup and an upgraded option using catalog and account pricing. Include installation and consumables per room, paired Equipment Care, one shared scanner and one training day. Keep shared items at one. No existing equipment is available. Do not apply changes until I confirm.

### Edit

> Change this quote to four operatories. Keep the scanner, compressor/vacuum, and training at one each, and scale per-room equipment, care, installation, and consumables to four. Show a preview and wait for confirmation.

### Review

> Review this existing generated quote before we share it. Summarize scope, amount, approval, customer details, and what to verify. Do not change the quote or create another version.

## What makes the workflow agentic

The SDK **quote manager** delegates option building to an **option specialist**. Governed Genie evidence and account-priced catalog tools ground the proposal; backend preview tools calculate the commercial result. The seller confirms a selected option through APIs that recheck the quote version, policy and one-use confirmation. The **conversation agent** can then explain or review the selected quote. The SDK quote manager is distinct from the human Manager role.

One Databricks App hosts the interface, FastAPI APIs and OpenAI Agents SDK agents through Agent Bricks. Lakebase persists operational state; Unity Catalog supplies governed references and guidance. Where the optional quote CDF integration is installed, curated saved-quote views also become available to Genie asynchronously. See the [architecture](https://github.com/databricks-field-eng/agentic-cpq/blob/main/docs/architecture.md).

## Data behind the story

| Named datasets | Purpose |
| --- | --- |
| `accounts`, `account_history`, `installed_base` | Synthetic account context and installed-equipment evidence; installed equipment does not establish spare expansion capacity. |
| `products`, `pricebook`, `supplier_segment_pricing`, `supplier_price_book` | Catalog choices and deterministic commercial calculations; seller responses follow role-specific visibility. |
| `approval_rules`, `warranty_eligibility`, `promotions` | Approval routing, eligible Equipment Care and fixture promotions. |
| `operatory-expansion-playbook.docx`, `financing-and-approval-guide.docx`, `imaging-upgrade-guide.docx`, `software-onboarding-and-adoption.docx`, `zero-friction-quoting.docx` | Reviewed seller guidance attached to Genie. |
| Lakebase `cpq.draft_orders`, `cpq.draft_line_items`, `cpq.quotes`, quote threads | The persisted working quote, generated snapshot and associated discussions. |

Account records and prices used in this story are illustrative demo fixtures.

## Boundaries and follow-through

Approval is a human action. Quote threads are shared with users who already have access to the quote; they do not grant another seller access automatically. Customer status is entered manually. The app does not email the PDF, obtain an e-signature or place an external order. As an optional close, record **Accepted** with a synthetic PO reference and show **Download order handoff**, a structured export for the next system.

Existing visuals: [quote workspace](https://github.com/databricks-field-eng/agentic-cpq/blob/main/docs/images/quote-workspace.png) and [existing-quote review](https://github.com/databricks-field-eng/agentic-cpq/blob/main/docs/images/existing-quote-review.png). For demo ownership, setup questions or reproducible defects, contact the repository maintainers through [GitHub Issues](https://github.com/databricks-field-eng/agentic-cpq/issues).
