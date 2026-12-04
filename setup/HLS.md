# Deploy into the Gateway's HLS resources

`prepare_hls.py` only writes local files. It prepares the existing app and assigned
Unity Catalog schema for an explicit DAB deployment; it creates no ownership
ledger and makes no API calls. **Never run bundle destroy or the isolated
lifecycle teardown against the Gateway app or schema.**

Use the Gateway-provided app and schema, an authenticated HLS deployment profile,
a SQL warehouse, and a dedicated Lakebase project with a ready read/write
endpoint. Use the default `databricks_postgres` database for native Lakebase CDF.
Create the signing key directly in a Databricks secret scope and the trace
experiment in your workspace home. Configuration contains their names/IDs only;
the app receives the signing value through its secret resource at runtime.

Build the frontend and reviewed guidance documents as described in
[setup](README.md). Copy `hls.config.example.json` to an ignored local file such
as `.databricks/hls-config.json`. Replace all example bindings, including the
deployment username, actual database resource ID, and authorized reviewer
emails. `genie_space_id` and `trace_experiment_id` may be blank for bootstrap.
The optional `trace_experiment_name` defaults to the authenticated user's
`agentic-cpq-hls/traces` folder; supply the actual experiment path if different.
The generated sync includes all staged `src/**` files explicitly because its
parent `.databricks` folder is gitignored; Python jobs and runtime sources must
be uploaded along with the generated frontend and DOCX files.

## Bootstrap source data and Genie

From the demo folder:

```sh
python setup/prepare_hls.py --config .databricks/hls-config.json --phase bootstrap
cd .databricks/hls/bundle
databricks bundle validate --strict -t hls --profile HLS
databricks bundle deploy -t hls --profile HLS
databricks bundle run seed_demo_data -t hls --profile HLS
databricks bundle run bootstrap_agent_bricks -t hls --profile HLS
```

Bootstrap contains only the seed/Genie jobs and guidance volume. It never
manages the existing UC schema. Seeding preserves existing data; do not add
`--reset-demo-data` to an ordinary migration. All jobs use serverless Python
environment version 2, pinned dependencies, STANDARD performance, and the
existing HLS contributor group. No classic cluster is requested.

## Bind and deploy the existing app

Record the resulting Genie ID and trace experiment ID in the local config, then
run the full preparation from the demo folder:

```sh
python setup/prepare_hls.py --config .databricks/hls-config.json --phase full
cd .databricks/hls/bundle
databricks bundle validate --strict -t hls --profile HLS
databricks bundle deployment bind seller_demo_app agentic-cpq -t hls --profile HLS
databricks bundle deploy -t hls --profile HLS
```

Bind the existing app **before** the first full deployment. The full bundle sets
`prevent_destroy` on it, retains its service principal/URL, and includes no schema
resources or legacy document volume. The app retains the `source_code_path`
required by DAB validation. DAB manages resource bindings and source
synchronization; the Agent Bricks adapter prepares the managed runtime/session
stores and performs the runtime deployment. Retain the generated bundle's local
`.databricks` state; preparation preserves it when refreshing sources.

The prepared source has the endpoint credential binding and TLS enabled,
authorized Manager/VP allowlists, and app-specific Session Store/tracing names.
After syncing references and granting access, use the Agent Bricks deployment
adapter on the **staged** `src/app` directory to establish managed runtime
bindings and start the app. After the bundle deployment, inspect the actual app
response with `databricks apps get agentic-cpq --profile HLS`. Use the explicit
`--initial-deployment` flag only if the app is still truly undeployed, with no
prior source path or active/pending deployment; otherwise use update mode.
Do not infer the mode from the app's state before the bundle deployment. Check `/health`
and exercise a real quote before opening the Gateway's requested PR.

## Reference and analytics boundaries

Canonical source tables remain in the assigned UC schema. Synced registrations
use distinct `ref_` names there, for example source `products` becomes
registration `ref_products`. The synced Postgres destination uses that same
schema/table pair. Create read-only **Postgres-only** compatibility views such
as `agentic_cpq_ref.products` over `agentic_cpq.ref_products`; grant the app SP
USAGE on the compatibility schema and SELECT on the exact views. This preserves
the app's reference discovery without creating another UC schema. Never modify
the synced backing tables directly.

Keep CDF source projections in a dedicated Postgres analytics schema. To publish
their sanitized `lb_*_history` tables and `cpq_*_current` views in the one assigned
UC schema, explicitly opt into `quote_lakehouse_sync.py`'s
`--allow-shared-uc-schema` mode. Only the six reviewed projections are replicated;
do not grant access to operational conversations, signing keys, supplier costs
or other source tables.

## Refresh safely

The canonical bundle state is under the deployment user's
`.bundle/agentic-cpq/hls` workspace folder. Once a full bundle is prepared,
preparing bootstrap into that output is refused to avoid deleting full-phase
resources on a later deploy. Continue preparing **full** for updates. An
explicit alternate `--output` inside `.databricks` is for review and has a
separate state path; do not use an unbound review output to update a live app.
This helper does not deploy, enable previews, migrate existing quotes, or
authorize an installation teardown.
