# Architecture

A single Databricks App hosts the workspace, quote APIs, and CPQ agents. Agent Bricks manages durable execution. The OpenAI Agents SDK defines agent behavior, tools, and delegation.

## System overview

```mermaid
flowchart TB
    subgraph App["Databricks App"]
        UI["Quote workspace"] --> API["FastAPI<br/>Identity and quote APIs"]
        subgraph Bricks["Agent Bricks"]
            Runtime["Durable runs and recovery"]
            subgraph SDK["OpenAI Agents SDK"]
                Agents["CPQ agents"]
            end
            Runtime --> Agents
        end
        API --> Runtime
    end

    subgraph Platform["Databricks services"]
        Genie["Genie Agent"]
        Models["Model inference"]
        Managed["Runtime store · SDK sessions · MLflow"]
        Lakebase[("Lakebase<br/>Quotes and catalog")]
        Lakehouse[("Unity Catalog<br/>Reference tables, quote views and guidance")]
    end

    Agents --> Genie
    Agents --> Models
    Runtime -.-> Managed
    API --> Lakebase
    Genie --> Lakehouse
    Lakebase -->|"Native quote CDF"| Lakehouse
```

Lakebase owns accounts, drafts, approvals, and generated quotes. Catalog and pricing references sync from Unity Catalog into Lakebase for application lookups. In the other direction, restricted quote projections flow through native CDF into Delta history and current-state views that Genie can query.

## Agent workflow

The server supplies the verified user, selected account, current quote, and recent dialogue. It fetches governed Genie evidence once for the turn, then selects the conversation or planning workflow.

```mermaid
flowchart TB
    subgraph App["Databricks App"]
        Context["Verified account and quote context"]
        subgraph Bricks["Agent Bricks · durable invocation"]
            subgraph SDK["OpenAI Agents SDK"]
                Chat["Conversation agent<br/>Answer and review"]
                Manager["Quote manager<br/>Own the plan"]
                Specialist["Option specialist<br/>Build alternatives"]
                Manager -->|"analyze_quote_options · as_tool"| Specialist
            end
        end
        Context --> Chat
        Context --> Manager

        subgraph Tools["Read-only application tools"]
            Evidence["Genie evidence<br/>Tables and cited guidance"]
            Search["Catalog search<br/>Account-priced products"]
            Preview["Quote preview<br/>Prices, care and approvals"]
        end

        Chat --> Evidence
        Chat --> Search
        Specialist --> Evidence
        Specialist --> Search
        Specialist --> Preview
        Manager -->|"Server validates scenarios"| Review["Quote options in workspace<br/>Seller reviews the impact"]
        Manager -->|"Scope incomplete"| Clarify["Clarification card<br/>Seller supplies a missing detail"]
        Review -->|"Confirm selected option"| Commit["Quote API<br/>Recheck version, policy and token"]
    end

    Commit --> State[("Saved Lakebase quote")]
```

| Agent | Responsibility |
| --- | --- |
| Conversation agent | Answer questions and review the selected quote using governed evidence and catalog search. Public research is available for external context. |
| Quote manager | Delegate option building, retain the final plan, and return a clarification or proposal. |
| Option specialist | Build up to three alternatives using typed product and quantity actions. Preview each complete candidate to calculate prices, Equipment Care, and approval requirements. |

The server validates each proposal and permits one repair attempt. Valid options appear beside the current quote with their changes and totals. Confirmation applies the selected option atomically after role, version, policy, and one-use token checks, then refreshes the quote pane.

## State and execution

**Grounding** uses current application context for the selected quote. Genie supplies governed tables, cited guidance, and asynchronously replicated quote analytics. Recorded approval state in analytics remains subject to the app's current policy and version checks.

**Quote lifecycle** supports saved drafts, revisions, and eligible Undo. Manager or VP approval applies when required. PDF generation freezes document inputs, and subsequent edits use a new revision.

**Recovery** uses durable invocation state, separate planning and conversation sessions, and a committed-result ledger. A browser disconnect leaves execution running. Models run on Databricks, and MLflow records traces. Two supporting SDK helpers rank search results and generate contextual prompts.

See [agent definitions](../src/app/server/openai_agent.py), [runtime integration](../src/app/server/agent_runtime.py), and [setup](setup.md) for implementation details.
