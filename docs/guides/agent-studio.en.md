# Build business agents in the agent studio

[中文](agent-studio.md)

![Choose an ontology, tools and documents, set guardrails, save to get the Claude Code command, then search the knowledge base for cited passages](../img/agent-studio-demo.gif)

The agent studio turns an ontology you have already built into a business agent you can use right away. You make four choices:

| Choice | What it covers | What enforces it |
|---|---|---|
| Ontology | The agent looks up concepts and metrics and checks SQL against this ontology only | The service pins the graph argument on every tool call, so another graph passed by the agent is replaced |
| Tools | The subset of DataMind MCP tools the agent may use | The MCP server lists and accepts only the selected tools |
| Knowledge | Uploaded documents you tick, plus optional ontology concepts (objects, attributes, relations, metrics) | Search runs only over the selected sources, and every hit carries its source |
| Guardrails | Whether the agent may propose business actions; whether SQL must pass the pre-execution check first | The action switch decides whether action tools are exposed; high-risk actions always go to human approval |

Numbers reported to users come only from certified metrics. This rule cannot be turned off.

## Build an agent

1. Start the workbench and open "Applications → Agent studio" in the left menu.
2. Click "New", enter a name and choose an ontology.
3. Tick the tools to expose. Read-only tools are on by default. `list_actions`, `invoke_action` and `get_action_status` are exposed only when "may propose actions" is selected.
4. Tick documents for the knowledge base. Upload them on the "Build ontology" page first; text files (Markdown, TXT, Excel and similar) are searchable.
5. Use "Extra instructions" for audience and answer style. They are appended to the system prompt.
6. Save. The page then shows the system prompt, `.mcp.json` and a Claude Code command.

## Try it

- **Search the knowledge base**: type a phrase and see which chunks it hits. Search is lexical (BM25 over Chinese character bigrams and identifiers), needs no embedding model, and returns the same result every time.
- **Trial chat**: needs a model configured under "Engine settings". The agent decides which tools to call based on the system prompt, and the page lists every call with its arguments and result. Trial chat never proposes real actions: `invoke_action` only echoes the parameters it would submit.

## Use it from an MCP client

After saving, the page shows a command like:

```bash
claude mcp add datamind-xxxxxxxx -e DATAMIND_URL=http://localhost:8092 -e DATAMIND_AGENT=agent_xxxxxxxxxxxx -- uvx --from 'cosmo-datamind-mcp>=1.2.1' cosmo-datamind-mcp
```

With `DATAMIND_AGENT` set, the MCP server reads the agent's configuration from the workbench at startup, exposes only the selected tools, and pins the graph and knowledge base to that agent. If it cannot read the configuration (the workbench is down or the agent was deleted), it exposes no tools at all. After editing an agent, restart the MCP client or server to pick up the change.

"Export" downloads a zip meant for a project folder:

| File | Purpose |
|---|---|
| `AGENTS.md` | System prompt, read by Codex, Cursor and others |
| `CLAUDE.md` | Imports `AGENTS.md`, read by Claude Code |
| `.mcp.json` | Project MCP configuration, picked up by Claude Code in that folder |
| `.cursor/mcp.json` | Cursor's project MCP configuration, same content as `.mcp.json` |
| `.vscode/mcp.json` | VS Code's project MCP configuration, with a top-level `servers` key |
| `agent.json` | Agent configuration |
| `README.md` | Setup for Codex CLI and other clients |

## Knowledge search tool

The `datamind` server adds a `search_docs` tool. Without `DATAMIND_AGENT` it searches all uploaded documents and the concepts of the given ontology; with it, only the agent's selected sources.

## API

| Method and path | Purpose |
|---|---|
| `GET /api/studio/agents` | List agents and the available options |
| `POST /api/studio/agents` | Create (no `id`) or update (with `id`) |
| `GET /api/studio/agents/<id>/profile` | Tool allowlist and graph read by the MCP server |
| `GET /api/studio/agents/<id>/harness` | System prompt, MCP configuration, registration command |
| `GET /api/studio/agents/<id>/export` | Export bundle |
| `POST /api/studio/agents/<id>/run` | Trial chat |
| `POST /api/studio/agents/<id>/delete` | Delete |
| `GET /api/knowledge/search?q=&agent=` | Knowledge search |

Design notes are in [DR-210](../../specs/decisions/DR-210-agent-studio.md) (Chinese).
