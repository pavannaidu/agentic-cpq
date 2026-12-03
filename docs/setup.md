# Setup

Agentic CPQ runs as one Databricks App: a React interface, FastAPI quote APIs, and an OpenAI Agents SDK assistant hosted by Agent Bricks Runtime. Read [Architecture](architecture.md) for the data and execution boundaries.

For a new, isolated installation, start with the [setup and teardown lifecycle](../setup/README.md). It builds the frontend, provisions scoped demo resources in dependency order, deploys the app, and runs smoke checks. Its default commands show a plan; `--apply` performs the work. The guide below also covers existing deployments, manual resource bindings, and local development.

## Prerequisites

- Python 3.11 or later; Node.js 22 LTS, version 22.12 or later, or Node.js 24 LTS; npm.
- A current Databricks CLI with bundle and Postgres resource support, authenticated to the intended workspace.
- Workspace access to Databricks Apps and the managed Runtime Store and Session Store APIs used by the pinned `databricks-agentbricks==0.11.0` dependency. Enable the **Agent Memory Sessions** preview where required for Session Store access.
- A Unity Catalog catalog, source tables, a reviewed guidance Volume, and a SQL warehouse accessible to the curated Genie Agent.
- Access to the quote and follow-up Model Serving endpoints configured in the app resources.
- A Lakebase Postgres branch and database with synced reference tables. The app identity needs reference-data read access and ownership of its writable `cpq` schema and tables.
- A stable plan-confirmation secret supplied through a Databricks secret resource. Keep its value out of source files and command history.

Choose the workspace explicitly:

```bash
databricks auth login --host <WORKSPACE_URL> --profile <PROFILE>
databricks current-user me --profile <PROFILE>
```

## Development dependencies and build

From the repository root:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r src/app/requirements.txt pytest httpx python-docx
npm ci --prefix src/app/client
npm run build --prefix src/app/client
python src/bootstrap/create_genie_guidance_docs.py
```

The frontend build writes `src/app/static/`. The guidance generator writes the reviewed DOCX inputs under `src/bootstrap/genie_guidance_docs/`. These generated outputs are excluded from Git and explicitly included in bundle synchronization.

## Bind workspace resources

Review these files before deployment; their checked-in defaults describe an existing installation:

| File | Settings to align |
| --- | --- |
| [`databricks.yml`](../databricks.yml) | Target, app name, catalog/schema, reference schema, warehouse, Genie ID, Postgres branch/database resource paths, tracing experiment, bootstrap compute. |
| [`resources/app.yml`](../resources/app.yml) | Current `postgres` resource binding, guidance Volume, model endpoints, secret scope/key, and resource permissions. |
| [`src/app/app.yaml`](../src/app/app.yaml) | Runtime selection, models, Genie binding, feature flags, Manager/VP allowlists, and Lakebase credential configuration. |
| [`src/app/agent.toml`](../src/app/agent.toml) | OpenAI framework, Agent Bricks server, managed Session Store, and tracing experiment name. |
| [`src/app/.agentbricks/project.toml`](../src/app/.agentbricks/project.toml) | Portable project metadata required by `agentbricks doctor`. |

Bundle variables can be overridden for your target, including through `BUNDLE_VAR_<variable_name>` environment variables. Distinguish the Postgres database **resource path** from its physical database name; do not derive one by changing punctuation in the other. Keep the experiment ID bound to the app aligned with the experiment name in `agent.toml`.

### Runtime secret binding

| Setting | Required name |
| --- | --- |
| `plan_confirmation_secret_scope` | Your existing Databricks secret scope; required DAB variable. |
| `plan_confirmation_secret_key` | Key in that scope; defaults to `agentic-cpq-plan-confirmation-secret`. |
| App resource | `plan-confirmation-secret`, with `READ` permission. |
| Injected environment variable | `AGENTIC_CPQ_PLAN_CONFIRMATION_SECRET`. |

Provision a cryptographically random signing value in the chosen scope through Databricks secret management. Store only scope/key names in configuration. Databricks Apps resolves the resource into the environment at runtime; `server/config.py` reads it, and a deployed app with quote planning enabled refuses to start without it. Keep the existing scope, key and signing value for upgrades. An intentional rotation invalidates outstanding confirmation tokens and requires a controlled app restart.

Databricks/model access uses the authenticated app service principal; Lakebase passwords are short-lived OAuth credentials minted by the SDK. Unit tests generate disposable random signing keys in memory and do not access any deployed secret scope. The Gateway's original signing-key findings were fixed synthetic test inputs, not live credentials; no credential rotation or history rewrite was needed for those findings.

Set `AGENTIC_CPQ_MANAGER_EMAILS` and `AGENTIC_CPQ_VP_EMAILS` to comma-separated authorized identities. A UI role selection grants no permissions. Quotes above the workspace approval threshold route to a VP; other line-level pricing exceptions route to a Manager. An entitled user may hold more than one role, and decisions record the actual user and decision role.

When adopting existing infrastructure, bind its resource IDs into the bundle deployment state before applying it. Changing names or deploying from an unrelated state directory can create replacement resources. Confirm the app service principal has access to every bound resource, and retain the same signing-secret value across ordinary deployments.

### Fresh data versus an existing installation

The full bundle expects its Unity Catalog source tables to exist before synced-table resources are deployed. It does not initialize an empty workspace in one pass.

For a **fresh, isolated demo namespace**, establish resources in this order:

1. Create the catalog/schema and guidance Volume; generate the reviewed DOCX files.
2. Run `src/bootstrap/seed_demo_data.py` on Databricks Spark compute with the intended catalog, schema, and guidance Volume. Its adjacent bootstrap helpers, shared package, and generated documents must also be available to the task.
3. Create or configure the curated Genie Agent with those tables, the indexed guidance Volume, and the warehouse; record its ID in the bundle variables.
4. Deploy the reference sync and app resources, complete the snapshot syncs, grant the app identity access, and run the stack smoke checks.

By default, the seed script creates missing synthetic source tables and guidance documents while preserving existing ones. It does not reset operational quotes or conversations. Use `--reset-demo-data` only for an intentional fixture reset in the selected demo namespace; that option overwrites the reference tables and reviewed guidance documents. A fixture reset is not a configuration repair or schema migration. Existing installations should retain their data and resource IDs, review schema/data changes separately, and refresh only the intended snapshots. The bundle exposes `grant_app_access` and `smoke_test_stack` jobs for permission and integration checks.

Validate the selected target after configuring its bindings:

```bash
databricks bundle validate --strict --profile <PROFILE> -t <TARGET>
```

## Quote analytics in Genie

`src/bootstrap/quote_lakehouse_sync.py` connects operational quotes to the existing Genie Agent through native Lakebase Change Data Feed. It maintains six typed, seller-safe projections in a dedicated Postgres schema, replicates them to a separate Unity Catalog history schema, and exposes current-state views. It preserves the Agent's existing tables, guidance Volume and configuration.

Run `python src/bootstrap/quote_lakehouse_sync.py --help` for the required resource bindings. Supply the endpoint and database resource paths, physical database name, source/reference/projection schemas, destination catalog and separate history/view schemas, warehouse, existing Genie ID, app principal, and a local artifacts directory. The default writes reviewable SQL and configuration without remote changes; repeat with `--apply` to install it. Use the same targets for subsequent runs. Source shape or conflicting feed/trigger configurations fail rather than replacing a different integration.

The setup requires the Lakebase Change Data Feed preview, a destination catalog with supported managed cloud storage, a serverless SQL warehouse, and permission to install source triggers, create destination objects and edit the Genie Agent. The installing Postgres role must retain access because the restricted projection functions execute as that role. Only the curated views receive app `SELECT` grants; conversations, confirmation records, raw payloads and supplier economics are excluded from this feed.

CDF is asynchronous. Current-state views retain updates and deletions by the native sequence key; their `lakehouse_synced_at` field dates each retained row event, rather than measuring feed health. Use native CDF status for replication health. The active quote remains authoritative in the application. Reference account fields in the projected account dimension refresh during setup and affected account/workspace writes.

These are shared demo analytics views accessed by the app principal. They do not apply the draft API's owner filtering. A deployment with private seller portfolios needs user-scoped analytics authorization before exposing this shared view contract.

## Local development

Local runs use your Databricks profile. Set `PGHOST`, `PGPORT`, `PGUSER`, and `PGDATABASE` for an authorized development database, and set `AGENTIC_CPQ_POSTGRES_ENDPOINT` to its `projects/.../branches/.../endpoints/...` resource path. The SDK mints and refreshes short-lived credentials for that endpoint. The isolated lifecycle configures this automatically. Existing deployments that omit the endpoint continue using their `AGENTIC_CPQ_LAKEBASE_INSTANCE` binding. The role must have the required reference and writable-schema permissions. `app.yaml` is consumed by Databricks Apps; launching Python directly does not load it automatically.

```bash
export DATABRICKS_CONFIG_PROFILE=<PROFILE>
export AGENTIC_CPQ_GENIE_SPACE_ID=<GENIE_SPACE_ID>
export AGENTIC_CPQ_PLANS_ENABLED=true
python src/app/app.py
```

The server defaults to port 8000 and serves the built interface. For frontend hot reload, run `npm run dev --prefix src/app/client` in another terminal; Vite proxies API requests to that backend.

Without Postgres configuration, draft persistence can fall back to memory. This is **not a complete offline mode**: `/api/bootstrap-state`, accounts, product search, and pricing still read Lakebase reference data. The interface may fail to initialize without those resources. Live Genie and model calls also require workspace authentication.

For local Agent Bricks transport testing, set `AGENTIC_CPQ_AGENT_RUNTIME=agentbricks` and `DATABRICKS_AGENTBRICKS_RUNTIME_STORE_LOCAL=true`. This selects an in-memory invocation store and does not demonstrate durable recovery. Deployed apps require both the persistent CPQ database and a managed Runtime Store. A local process-private confirmation key is temporary; deployed plans require the stable secret resource.

## Deploy into an existing app

First establish the existing app and its resource bindings through the reviewed bundle configuration. The helper below updates that app in place, preserving its URL and service principal. It requires a built frontend and a new workspace source path distinct from the previous deployment.

Inspect the read-only plan:

```bash
python src/bootstrap/deploy_agentbricks_app.py \
  --profile <PROFILE> \
  --app <APP_NAME> \
  --workspace-path /Workspace/Shared/<APP_NAME>/releases/<RELEASE>
```

After reviewing the plan, use the same arguments with `--deploy`:

```bash
python src/bootstrap/deploy_agentbricks_app.py \
  --profile <PROFILE> \
  --app <APP_NAME> \
  --workspace-path /Workspace/Shared/<APP_NAME>/releases/<RELEASE> \
  --deploy
```

Deployment provisions or reconciles the app-owned Runtime Store, Session Store access, and tracing bindings before uploading the staged source. The helper records rollback metadata locally. A bundle source upload alone does not establish these managed runtime bindings.

## Verify

Quote discussions are shared threads within a quote revision. Sellers use their own quotes; authorized Managers and VPs can review accessible quotes and their discussions. Server-derived identity and role permissions control access. The demo role picker selects among the signed-in user's authorized views and does not grant a role.

Thread creation preserves products, quote version, approval and document state. New messages retain their author and authorized role, while old retained dialogue appears as an earlier conversation without invented authors. Complete new transcripts are retained and paginated; model input uses a separate bounded history. The managed SDK session also includes the thread, actor and view, and Genie context is separated by thread and view. Old messages already trimmed from the visible conversation table are outside this migration.

The thread migration is additive and runs through the app's schema initializer. Deploy it as the existing app/database owner; a DML-only user cannot perform the required table alterations. Conversation tables remain outside the quote-only CDF source schema.

Complete the install/build section first: backend tests inspect the built UI and all five generated guidance DOCX files.

```bash
python -m pytest tests/ -q
npm test --prefix src/app/client
npm run typecheck --prefix src/app/client
npm run build --prefix src/app/client
```

From `src/app`, `agentbricks doctor .` checks the pinned project configuration. Then verify the deployed app: account creation/editing, catalog loading, grounded options and preview, confirmation, Undo, quote details, role-based approval, immutable PDF generation, revisions, customer outcomes and accepted-quote handoff. Confirm saved state after reload. Check `/health` for both the CPQ store and runtime durability, plus a persisted invocation, SDK session, and trace. Local tests or a successful configuration check alone do not establish deployed persistence or resource access.
