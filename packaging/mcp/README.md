# cosmo-datamind-mcp

[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-cosmoplat-opensource-cosmo-datamind-601aa102/badge.svg)](https://www.tensorblock.co/mcp/servers/github-cosmoplat-opensource-cosmo-datamind-601aa102)

MCP servers for [COSMO DataMind](https://github.com/cosmoplat-opensource/cosmo-datamind), an open-source ontology modelling and data Q&A workbench for industrial databases.

<!-- mcp-name: io.github.cosmoplat-opensource/cosmo-datamind -->

The servers speak MCP over stdio, use only the Python standard library, and call a running DataMind instance over HTTP.

| Command | Tools |
| --- | --- |
| `cosmo-datamind-mcp` | `check_readiness`, `search_concept`, `describe_metric`, `query_metric`, `check_sql`, `search_docs`, `list_actions`, `invoke_action`, `get_action_status` |
| `cosmo-datamind-build-mcp` | `list_build_sources`, `list_build_skills`, `list_built_graphs`, `start_build`, `get_build`, `wait_build`, `get_quality`, `review_queue` |

What the agent gets:

- Check first whether the deployment can answer anything: the service, the data source, the ontology and the certified metrics (`check_readiness`).
- Look up which tables and columns hold a business concept, and how objects are related.
- Read a metric's registered definition. `query_metric` only returns numbers for metrics a person has certified.
- Check its own SQL before running it: unverified joins, fan-out double counting and tables that do not exist are reported.
- Record proposed actions. Risky ones wait for human approval in DataMind.

## 1. Start DataMind

No model key is needed. The image ships a 108-table synthetic manufacturing database.

```bash
docker run --rm -p 127.0.0.1:8092:8092 ghcr.io/cosmoplat-opensource/cosmo-datamind:latest
```

## 2. Add the server to your MCP client

Claude Code:

```bash
claude mcp add datamind -- uvx cosmo-datamind-mcp
```

Other clients (Cursor, Claude Desktop, VS Code and so on):

```json
{
  "mcpServers": {
    "datamind": {
      "command": "uvx",
      "args": ["cosmo-datamind-mcp"],
      "env": { "DATAMIND_URL": "http://localhost:8092" }
    }
  }
}
```

`DATAMIND_URL` defaults to `http://localhost:8092`. For the build tools, run `uvx --from cosmo-datamind-mcp cosmo-datamind-build-mcp`. `pipx run cosmo-datamind-mcp` or `pip install cosmo-datamind-mcp` also work.

A walkthrough with real tool output is in the [MCP guide](https://github.com/cosmoplat-opensource/cosmo-datamind/blob/master/docs/guides/mcp-claude-code.en.md). Tool output is in Chinese for now.

License: Apache-2.0.
