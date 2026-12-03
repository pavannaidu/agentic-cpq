# Agentic CPQ

Build and revise equipment quotes in a conversational workspace on Databricks. The assistant uses account context and catalog pricing to propose changes for the seller to review and confirm.

Open **About Agentic CPQ → Open Genie space** to inspect the underlying Genie Agent in Databricks. The link uses the workspace host and Genie ID supplied by runtime configuration.

![Agentic CPQ previewing a four-room expansion beside the current three-room quote](docs/images/quote-workspace.png)

*Screenshots use synthetic accounts and demo pricing.*

## What it does

- Turn an expansion goal into priced quote options, including eligible Equipment Care.
- Create and maintain accounts, contacts and delivery details; name quotes and set commercial terms.
- Search products by description or price constraint, such as `chair under $20k`.
- Preview additions, removals and quantity changes before applying them.
- Undo the latest eligible assistant edit or create a new quote version.
- [Review an existing generated quote](docs/images/existing-quote-review.png) using its account and quote context.
- Start separate discussions for a quote and reopen earlier threads shared with its authorized reviewers.
- Ask Genie about saved quotes, their products and customer outcomes using operational data synced to the lakehouse.
- Request Manager or VP approval for the exact commercial revision, then generate an immutable PDF.
- Find saved quotes in History, record customer decisions and export an accepted quote with its PO reference for handoff.

Pricing, approval routing and revision checks run in the backend. Commercial changes invalidate prior approval. Supporting details vary by response, so sellers should verify the assistant’s advice.

## How it works

One Databricks App hosts the React interface, FastAPI APIs and OpenAI Agents SDK agents through Agent Bricks. A quote manager delegates to a quote specialist. Genie provides governed account evidence, while Lakebase supports catalog lookup and persistent quote state. Native Lakebase Change Data Feed makes curated quote data available to the same Genie Agent through Unity Catalog. Confirmations check the current draft version before applying changes.

See the [architecture overview](docs/architecture.md) for the agent and data flow.

## Demo walkthrough

Use the [five-minute presenter script](enablement/demo-script.md) to compose, edit, approve and review a quote. Watch the [40-second screenshot walkthrough](enablement/agentic-cpq-walkthrough.mp4) for the captured workflow; it is a captioned sequence of genuine application screenshots, with no live interaction or audio. [Video notes](enablement/README.md) describe the scenes and crops.

## Get started

For a fresh installation, follow the [setup and teardown lifecycle](setup/README.md). It uses existing Databricks platform prerequisites and creates an isolated demo namespace. Setup preserves existing reference data and quotes; fixture replacement requires the seed script's explicit `--reset-demo-data` option. The [setup guide](docs/setup.md) covers resource bindings, local development and updates to an existing deployment.

For an existing deployment, set the DAB variable `plan_confirmation_secret_scope` to its Databricks secret scope and `plan_confirmation_secret_key` to its key name (default: `agentic-cpq-plan-confirmation-secret`). The isolated lifecycle can create its own scope and signing key. The `plan-confirmation-secret` resource injects the value as `AGENTIC_CPQ_PLAN_CONFIRMATION_SECRET` at runtime. Databricks and Lakebase authentication use the app service principal and short-lived OAuth credentials. Unit tests generate temporary random signing keys and never read production secrets.

The checked-in bundle contains the reference workspace configuration. Override its bindings for your own installation. Accounts and prices are illustrative, and the app does not submit orders or send quotes to customers.

## Source layout

- `src/app/` — React client, API, agents and quote persistence.
- `src/shared/` — shared synthetic catalog and quoting logic.
- `src/bootstrap/` — data setup, seller-guidance sources and deployment helpers.
- `resources/` — Databricks bundle resource definitions.
- `setup/` — scoped installation, ownership tracking and teardown.
- `tests/` — backend tests; frontend tests live with the client.

## Usage data collection

To measure this demo's adoption, [dbdemos-tracker](https://github.com/databricks-field-eng/dbdemos-tracker) reports an event when `/` or `/info` is opened: the page path, workspace ID and, for `@databricks.com` users only, a SHA-256 hash of the email address. Other users are counted without an email hash. It sends no raw emails, names, quote contents or conversations. API calls, polling, streams and static files are excluded. This data supports internal adoption reporting by team in Buildpad. To disable collection, set `DBDEMOS_TRACKER_DISABLED=1` in the app environment. Tracking failures do not block the app.
