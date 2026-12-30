# Connect DataMind to your MCP client

[中文](mcp-clients.md)

DataMind ships two MCP servers in the PyPI package [`cosmo-datamind-mcp`](https://pypi.org/project/cosmo-datamind-mcp/). They run with `uvx` from [uv](https://docs.astral.sh/uv/), so there is nothing to clone:

| Server | Command | What it does |
|---|---|---|
| `datamind` | `uvx cosmo-datamind-mcp` | Look up business concepts and metrics, check SQL before it runs, submit and track actions |
| `datamind-build` | `uvx --from cosmo-datamind-mcp cosmo-datamind-build-mcp` | Start ontology builds, follow their progress, read quality results and the review queue |

Both servers call a running DataMind workbench over HTTP, so start the workbench first with [Docker or from source](../../README.en.md#use-it). If it is not on `http://localhost:8092`, give the server the environment variable `DATAMIND_URL` in your client's configuration.

**Try it before deploying**: from 1.2.0, when no address is configured and no workbench is running locally, `datamind` answers from a bundled 108-table synthetic manufacturing database. Docker and a model key are not needed. Every answer is labelled as sample data, and anything written goes to a temporary directory that is removed on exit. If `DATAMIND_URL` is set but cannot be reached, you get the error, never sample data. `datamind-build` needs a running workbench.

**English output**: `DATAMIND_MCP_LANG=en` switches tool descriptions and messages to English (from 1.2.1; earlier versions ignore it and answer in Chinese). The bundled sample data is in English too. Business names in your own data, SQL and error text from the server are left as they are. From 1.2.6 the setting also applies to the build server `datamind-build`; earlier versions of it answer in Chinese.

Check the install:

```bash
uvx cosmo-datamind-mcp --version
uvx cosmo-datamind-mcp --help
```

## Claude Code

```bash
claude mcp add --scope user datamind -e DATAMIND_MCP_LANG=en -- uvx cosmo-datamind-mcp
claude mcp add --scope user datamind-build -- uvx --from cosmo-datamind-mcp cosmo-datamind-build-mcp
```

`--scope user` makes the servers available in every project; leave it out to add them to the current project only. To point at another workbench: `claude mcp add --scope user -e DATAMIND_URL=http://10.0.0.5:8092 datamind -- uvx cosmo-datamind-mcp`. For a walkthrough with real tool output, see [Using DataMind from Claude Code over MCP](mcp-claude-code.en.md).

## Claude Desktop

Edit the configuration file (`~/Library/Application Support/Claude/claude_desktop_config.json` on macOS, `%APPDATA%\Claude\claude_desktop_config.json` on Windows) and restart Claude Desktop:

```json
{
  "mcpServers": {
    "datamind": {
      "command": "uvx",
      "args": ["cosmo-datamind-mcp"],
      "env": { "DATAMIND_MCP_LANG": "en" }
    },
    "datamind-build": {
      "command": "uvx",
      "args": ["--from", "cosmo-datamind-mcp", "cosmo-datamind-build-mcp"]
    }
  }
}
```

## Cursor

Click [![Add to Cursor](https://img.shields.io/badge/Cursor-Add_Server-000000?style=flat-square)](https://cursor.com/en/install-mcp?name=datamind&config=eyJjb21tYW5kIjoidXZ4IiwiYXJncyI6WyJjb3Ntby1kYXRhbWluZC1tY3AiXSwiZW52Ijp7IkRBVEFNSU5EX01DUF9MQU5HIjoiZW4ifX0%3D) to add `datamind`, or write the same JSON as for Claude Desktop to `~/.cursor/mcp.json` (all projects) or `.cursor/mcp.json` in a project.

## VS Code

Click [![Install in VS Code](https://img.shields.io/badge/VS_Code-Install_Server-0098FF?style=flat-square)](https://insiders.vscode.dev/redirect?url=vscode%3Amcp%2Finstall%3F%257B%2522name%2522%253A%2522datamind%2522%252C%2522command%2522%253A%2522uvx%2522%252C%2522args%2522%253A%255B%2522cosmo-datamind-mcp%2522%255D%252C%2522env%2522%253A%257B%2522DATAMIND_MCP_LANG%2522%253A%2522en%2522%257D%257D) to add `datamind`. To configure it by hand, write `.vscode/mcp.json` in a project; note that the top-level key is `servers`:

```json
{
  "servers": {
    "datamind": {
      "type": "stdio",
      "command": "uvx",
      "args": ["cosmo-datamind-mcp"],
      "env": { "DATAMIND_MCP_LANG": "en" }
    },
    "datamind-build": {
      "type": "stdio",
      "command": "uvx",
      "args": ["--from", "cosmo-datamind-mcp", "cosmo-datamind-build-mcp"]
    }
  }
}
```

## Codex CLI

Add to `~/.codex/config.toml`:

```toml
[mcp_servers.datamind]
command = "uvx"
args = ["cosmo-datamind-mcp"]
env = { DATAMIND_MCP_LANG = "en" }

[mcp_servers.datamind-build]
command = "uvx"
args = ["--from", "cosmo-datamind-mcp", "cosmo-datamind-build-mcp"]
```

To point at another workbench, add `DATAMIND_URL = "http://10.0.0.5:8092"` to `env`.

## Other clients

Any client that supports the stdio transport works: the command is `uvx` and the argument is `cosmo-datamind-mcp`; for the build server the arguments are `--from cosmo-datamind-mcp cosmo-datamind-build-mcp`.

## Common problems

- **The client cannot find `uvx`**: desktop apps may not see your shell's `PATH`. Run `which uvx` in a terminal and use the full path it prints as the command.
- **Tools answer `DataMind 服务不可达` (service unreachable)**: the workbench is not running, or `DATAMIND_URL` is wrong. Opening that address in a browser should show the workbench.
- **Pin a version**: replace `cosmo-datamind-mcp` with `cosmo-datamind-mcp==1.2.7`.
- **Can an agent approve an action or certify a metric?** No. The tools can propose and read; approval and certification happen only in the UI, by a person, and high-risk actions wait in a human approval queue.

- **Expose only some tools to an agent**: build an agent in the workbench's agent studio and add the `DATAMIND_AGENT` environment variable when registering; the server then exposes only the tools that agent selected. See [Build business agents in the agent studio](agent-studio.en.md).

More in the [FAQ](faq.en.md).
