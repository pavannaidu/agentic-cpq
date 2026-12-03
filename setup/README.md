# Isolated demo lifecycle

These entrypoints build a separate, scoped installation. They do not adopt the
existing demo or delete shared platform resources. The default command prints a
plan; `--apply` performs the remote work.

## Prerequisites

- Python 3.11–3.13, Node.js 22 LTS (22.12+) or 24 LTS, npm, and Databricks CLI 1.26+.
- A configured Databricks CLI profile with permission to create Apps, schemas,
  jobs, Genie spaces, MLflow experiments, secret scopes, and Postgres databases
  and synced tables.
- An existing Unity Catalog catalog, SQL warehouse, and Lakebase project/branch
  with a ready read/write Postgres endpoint. New isolated installs use the current
  Postgres endpoint credential API, including autoscaling projects.
  The deployment identity must have an existing Postgres role in that branch.
- The configured model endpoints must be queryable through Databricks AI Gateway.
- Agent Bricks Session Stores / Agent Memory Sessions must be enabled.
- Classic Jobs compute using the configured runtime/node type must be permitted.

From the repository root, create a dedicated environment and install tooling:

```sh
python3 -m venv .databricks/lifecycle-venv
.databricks/lifecycle-venv/bin/python -m pip install -r setup/requirements.txt
cp setup/config.example.json .databricks/lifecycle-config.json
```

Keep the configuration local. It contains resource names and bindings, never
credential values. Authenticate the profile with `databricks auth login` and
replace the example values. Pick a new 3–13 character lowercase `install_id`.
Set `workspace_user` to the authenticated deployment identity's username; sources
and DAB state live in that identity's workspace home, outside shared writable folders.
`postgres_role` is optional when exactly one branch role matches the authenticated
deployment identity. `postgres_endpoint` can select one existing read/write endpoint.
The resolved endpoint is injected into the staged app as
`AGENTIC_CPQ_POSTGRES_ENDPOINT`; authentication does not depend on a legacy
instance mapping. `lakebase_instance` remains an optional compatibility input for
older configurations. Existing deployments without the endpoint setting retain
their legacy authentication behavior.
Set `manager_emails` / `vp_emails` to authorized demo users as needed.

## Set up, repeat, remove, rebuild

```sh
# Review the exact owned names and external prerequisites.
.databricks/lifecycle-venv/bin/python setup/setup.py --config .databricks/lifecycle-config.json

# Build assets, provision sources/Genie, sync references, deploy, and smoke test.
.databricks/lifecycle-venv/bin/python setup/setup.py --config .databricks/lifecycle-config.json --apply

# Safe to repeat: preserves existing reference rows and operational quote data.
.databricks/lifecycle-venv/bin/python setup/setup.py --config .databricks/lifecycle-config.json --apply

# Review owned resources before cleanup.
.databricks/lifecycle-venv/bin/python setup/teardown.py --config .databricks/lifecycle-config.json

# Removes this installation's quote/conversation data and deployment resources.
.databricks/lifecycle-venv/bin/python setup/teardown.py --config .databricks/lifecycle-config.json \
  --apply --confirm-install-id demo-001

# Rebuild with the same configuration and retained local ownership ledger.
.databricks/lifecycle-venv/bin/python setup/setup.py --config .databricks/lifecycle-config.json --apply
```

The ownership ledger is `.databricks/lifecycle/<install_id>/ownership.json`.
Preserve it until cleanup finishes and retain it for rebuild. Each apply operation
locks this ledger locally. Do not run one installation from multiple machines or
copy a ledger into another workspace. A conflicting preexisting resource fails
closed; an empty ledger never authorizes deletion by a matching name.

Setup initially deploys only source schemas and bootstrap jobs, then deploys the
full bundle with the app and managed Postgres references. A retry after the full
phase always retains the full resource set. Jobs bootstrap synthetic reference
data only when tables are missing; `seed_demo_data.py --reset-demo-data` is the
separate, explicit fixture reset option.

By default setup creates an installation-owned secret scope and generates its
signing key at runtime. No secret values enter configuration, source, or the
ledger. To use an existing external scope, set `secret_scope` and `secret_key` to
its **names**; that scope is verified but never removed.

Teardown stops the app and active owned jobs, deletes its managed Runtime Store
before the app service principal, removes its Session Store and synced-table
pipelines, destroys the scoped DAB resources, and removes its Postgres database,
owned secret scope, and workspace source files. Genie spaces are moved to Trash;
MLflow experiments are soft-deleted according to platform retention. The ledger
retains the deleted experiment ID so rebuild restores only that recorded object.
These retained audit objects are not active deployment resources.

The external catalog, SQL warehouse, model endpoints, Lakebase project/branch,
Postgres role/endpoint, and any supplied secret scope are preserved. Existing
quote-to-lakehouse CDF integrations are not adopted or removed; this lifecycle
provisions the app's source/reference data and Genie configuration.

If a command fails, fix the reported prerequisite and repeat it using the same
configuration and state directory. Teardown can run without the external model or
warehouse still existing. It still needs access to the owned resources' APIs;
disabling the Session Store preview can prevent that API from completing cleanup.
An API crash between remote creation and the ownership receipt can require manual
reconciliation; the tool will not silently adopt an unrecorded shared resource.

## Verification status

Automated tests exercise setup → teardown → setup with mocked platform APIs,
including ownership failures, interrupted deployments, and retained experiment
restoration. Both generated bootstrap and full bundle configurations pass
`databricks bundle validate --strict` against FEVM. CLI plan modes are verified.
These checks do not establish that a live lifecycle cycle has completed; a live
isolated setup → teardown → setup run has not yet been performed.
