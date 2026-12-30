# cosmo-datamind-mcp

[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-cosmoplat-opensource-cosmo-datamind-601aa102/badge.svg)](https://www.tensorblock.co/mcp/servers/github-cosmoplat-opensource-cosmo-datamind-601aa102)

MCP servers for [COSMO DataMind](https://github.com/cosmoplat-opensource/cosmo-datamind), an open-source ontology modelling and data Q&A workbench for industrial databases.

<!-- mcp-name: io.github.cosmoplat-opensource/cosmo-datamind -->

The servers speak MCP over stdio and call a running DataMind instance over HTTP. If none is running, `cosmo-datamind-mcp` answers from a bundled sample database, so you can try the tools first.

| Command | Tools |
| --- | --- |
| `cosmo-datamind-mcp` | `check_readiness`, `search_concept`, `describe_metric`, `query_metric`, `check_sql`, `search_docs`, `list_actions`, `invoke_action`, `get_action_status` |
| `cosmo-datamind-build-mcp` | `list_build_sources`, `list_build_skills`, `list_built_graphs`, `start_build`, `get_build`, `wait_build`, `get_quality`, `review_queue` |

Published versions, what changed in each, and known issues: [Published versions](https://github.com/cosmoplat-opensource/cosmo-datamind/blob/master/docs/releases/README.en.md).

What the agent gets:

- Check first whether the deployment can answer anything: the service, the data source, the ontology and the certified metrics (`check_readiness`).
- Look up which tables and columns hold a business concept, and how objects are related.
- Read a metric's registered definition. `query_metric` only returns numbers for metrics a person has certified.
- Check its own SQL before running it: unverified joins, fan-out double counting and tables that do not exist are reported.
- Record proposed actions. Risky ones wait for human approval in DataMind.

## Try it without a deployment

From version 1.2.0:

```bash
claude mcp add datamind -e DATAMIND_MCP_LANG=en -- uvx cosmo-datamind-mcp
```

Then ask your agent: "Is DataMind ready? Query the sales amount for me." The package runs the real DataMind service in-process on a 108-table synthetic manufacturing database. No Docker and no model key are needed.

Every sample answer is labelled as sample data. Sample mode is used only when no connection is configured and nothing answers on `http://localhost:8092`. If you set `DATAMIND_URL` and it cannot be reached, you get the error, never sample data. Everything is written to a temporary directory and removed when the server exits.

To use your own data, follow the two steps below.

## 1. Start DataMind

No model key is needed. The image ships a 108-table synthetic manufacturing database.

```bash
docker run --rm --pull always -p 127.0.0.1:8092:8092 ghcr.io/cosmoplat-opensource/cosmo-datamind:latest
```

## 2. Add the server to your MCP client

Claude Code:

```bash
claude mcp add datamind -e DATAMIND_MCP_LANG=en -- uvx cosmo-datamind-mcp
```

Other clients (Cursor, Claude Desktop, VS Code and so on):

```json
{
  "mcpServers": {
    "datamind": {
      "command": "uvx",
      "args": ["cosmo-datamind-mcp"],
      "env": { "DATAMIND_URL": "http://localhost:8092", "DATAMIND_MCP_LANG": "en" }
    }
  }
}
```

`DATAMIND_MCP_LANG=en` switches tool descriptions and messages to English (from 1.2.1; earlier versions ignore it and answer in Chinese). The bundled sample data is in English too. Business names in your own data, SQL and error text from the server are left as they are.

`DATAMIND_URL` defaults to `http://localhost:8092`. For the build tools, run `uvx --from cosmo-datamind-mcp cosmo-datamind-build-mcp`. `pipx run cosmo-datamind-mcp` or `pip install cosmo-datamind-mcp` also work.

A walkthrough with real tool output is in the [MCP guide](https://github.com/cosmoplat-opensource/cosmo-datamind/blob/master/docs/guides/mcp-claude-code.en.md). The build tools still answer in Chinese.

License: Apache-2.0.
