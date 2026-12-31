<div align="center">

# COSMO DataMind

**Register metric definitions once, ask before guessing, and show the SQL behind every answer.**

[中文](README.md) · **English**

[![CI](https://github.com/cosmoplat-opensource/cosmo-datamind/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/cosmoplat-opensource/cosmo-datamind/actions/workflows/ci.yml?query=branch%3Amaster)
[![Latest release](https://img.shields.io/github/v/release/cosmoplat-opensource/cosmo-datamind?label=release)](docs/releases/README.en.md)
[![PyPI](https://img.shields.io/pypi/v/cosmo-datamind-mcp)](https://pypi.org/project/cosmo-datamind-mcp/)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Glama MCP server](https://glama.ai/mcp/servers/cosmoplat-opensource/cosmo-datamind/badges/score.svg)](https://glama.ai/mcp/servers/cosmoplat-opensource/cosmo-datamind)

[**Docs**](https://cosmoplat-opensource.github.io/cosmo-datamind/en/) · [**Quick Start**](QUICKSTART.en.md) · [**Your Own Database**](docs/guides/own-database.en.md) · [**Excel Files**](docs/guides/excel-csv.en.md) · [**MCP Server**](docs/guides/mcp-clients.en.md) · [**Published Versions**](docs/releases/README.en.md) · [**FAQ**](docs/guides/faq.en.md)

</div>

![Asked for 2025 sales and gross margin by product line, DataMind first asks which margin definition and which orders to count, then shows one row per product line and the SQL it ran](docs/img/clarify-demo-en.gif)

**Try it without a model key**: [open the sample workbench in your browser](https://codespaces.new/cosmoplat-opensource/cosmo-datamind?quickstart=1&devcontainer_path=.devcontainer%2Fen%2Fdevcontainer.json) (needs a GitHub account) · [start it with one Docker command](#docker) · [try it in Claude Code or Cursor](#in-your-ai-agent-mcp)

COSMO DataMind is an open-source workbench for modelling industrial data as an ontology and asking questions about it. You map business objects such as orders, products and production lines to source tables and columns, and record how they relate and how each metric is calculated. When someone asks a question, the answer shows the result, the SQL that ran and the tables it read, so the numbers can be rechecked.

It comes as a web app, a Docker image, and an MCP server for agents such as Claude Code, Cursor and VS Code. The repository ships a synthetic manufacturing database with 108 tables, so you can try it without a model key.

## Compared with asking a model for SQL

| Situation | Model writes SQL on its own | DataMind |
|---|---|---|
| "Gross margin", and the company has several definitions | The model picks one | **Asks which one, then uses the registered definition** |
| Summing after a one-to-many join | Numbers can be counted twice | **Stopped before it runs, with a hint to aggregate first** |
| You want to check the answer | You get a number | **SQL, tables used and why they were chosen** |
| An agent wants to mark a relationship as verified | Depends on the permissions you gave it | **It can only propose; a person verifies and approves** |
| No model key | Does not work | **Registered metrics and template questions still answer** |

## Features

**Model**

- Browse the data catalog and infer relationships between objects from the schema and the values in it; each relationship carries the evidence that verified it, and people review candidates, names and definitions
- Connect SQLite, MySQL, Doris or PostgreSQL, or upload [CSV and Excel files](docs/guides/excel-csv.en.md) (Excel needs 1.2.8 or later). External databases are sampled to a local copy in a read-only session; the source is never written to
- Business documents, past SQL and industry standards can inform the model, and Apache Ossie semantic models can be imported; export RDF, OWL and JSON-LD, and query the graph with SPARQL

**Ask**

- Register a metric's aggregation, filters and time column once; questions about it compile to SQL with that definition
- When a question is ambiguous, it asks first (which margin, which orders) instead of picking one silently
- Before SQL runs, it is checked against the ontology for scope, join conditions and double counting; summing after a one-to-many join is stopped with a hint to aggregate first
- PostgreSQL tables that were only partly sampled can be queried in full on the source, read-only (off by default; see the [walkthrough](docs/guides/postgres.en.md))

**Check and govern**

- Every answer expands to the SQL that ran, the tables it chose, why it chose them and how they were joined; results download as CSV
- The Answer quality page lists unanswered questions by day with the reasons. Words people use that the ontology lacks can be registered as aliases once a person confirms them
- Before changing a column or a definition, see which metrics and data products depend on it; compare results for the same questions before and after
- Select rows of an answer to [start an action](docs/guides/result-actions.en.md); high-risk actions need a person's approval. Human decisions, ontology versions and approvals are recorded

**Connect agents**

- Two MCP servers: agents can look up concepts and metrics, check SQL before it runs, search documents with citations, start ontology builds and follow their progress
- Agent studio: choose an ontology, pick the tools to expose, attach documents and set guardrails, then export the agent to Claude Code, Cursor or VS Code; the MCP server enforces the limits (see the [guide](docs/guides/agent-studio.en.md))
- Agents can propose and read, but not approve: verified relationships, certified metrics and approved actions come only from replayable data evidence or a person in the UI

Optional modelling skills cover manufacturing, energy and carbon, and robotics.

The menu, overview, data catalog, ontology graph, question page with its run log, metric center, answer quality, agent studio and action center are in English, and so are the quick start and most user guides. Building, reviewing, connections and settings pages are still in Chinese. Help with English is welcome.

![In the agent studio: choose an ontology, tools and documents, set guardrails, save to get the Claude Code command, then search the knowledge base and see cited passages](docs/img/agent-studio-demo.gif)

## Use it

| You want to | Use |
|---|---|
| See what it looks like | [Your browser](#try-it-in-your-browser), nothing to install |
| Run it on your machine or a server | [Docker](#docker) |
| Use the newest code on the main branch, or contribute | [From source](#from-source) |
| Let Claude Code, Cursor or another agent query data | [MCP](#in-your-ai-agent-mcp) |

Once the workbench is running it has two entrances, which share the same backend, ontologies and data:

- **Simple version**, http://127.0.0.1:8092/simple?lang=en: best for a first visit. Choose the sample data or upload a spreadsheet, build the ontology with one click, then ask by typing or choosing from lists. It needs 1.2.8 or later; earlier images do not have this page
- **Full workbench**, http://127.0.0.1:8092/?lang=en: everything. On the Ontology graph page, select an object to see its tables, or click an edge to see the join keys and evidence; then ask a question on the question page

### Try it in your browser

[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/cosmoplat-opensource/cosmo-datamind?quickstart=1&devcontainer_path=.devcontainer%2Fen%2Fdevcontainer.json)

Nothing to install: sign in to GitHub and create the environment with the button above. The first start installs the dependencies, then opens the sample workbench. If your browser blocks the pop-up, open the address for port 8092 in the Ports tab. It uses your own free Codespaces quota, so delete it at [github.com/codespaces](https://github.com/codespaces) when you are done.

### Docker

No clone needed:

```bash
docker run --rm --pull always -p 127.0.0.1:8092:8092 -e DATAMIND_SAMPLE_LANG=en ghcr.io/cosmoplat-opensource/cosmo-datamind:latest
```

To keep what you build when the container is recreated, use the repository's [docker-compose.yml](docker-compose.yml): `docker compose up -d`.

`DATAMIND_SAMPLE_LANG=en` loads the English version of the sample database, with the same rows and figures (from 1.2.1; earlier versions ignore it and show the Chinese sample). It does not affect your own database.

To build the image from source, run `docker build -t cosmo-datamind .` in a clean clone.

### From source

Python 3.10+ on macOS or Linux:

```bash
git clone https://github.com/cosmoplat-opensource/cosmo-datamind.git
cd cosmo-datamind
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
DATAMIND_SAMPLE_LANG=en python server.py
```

Use `./start.sh` to run it in the background, `./status.sh` to check it and `./stop.sh` to stop it.

### In your AI agent (MCP)

MCP (Model Context Protocol) is how AI agents call outside tools. Add this to your client's MCP configuration. You can try it without starting the workbench: if none is running, `datamind` answers from the bundled sample data and says so in every answer. To use your own data, start the workbench with either method above first.

```json
{
  "mcpServers": {
    "datamind": {
      "command": "uvx",
      "args": ["cosmo-datamind-mcp"],
      "env": { "DATAMIND_MCP_LANG": "en" }
    }
  }
}
```

In VS Code or Cursor, one click adds it: [![Install in VS Code](https://img.shields.io/badge/VS_Code-Install_Server-0098FF?style=flat-square)](https://insiders.vscode.dev/redirect?url=vscode%3Amcp%2Finstall%3F%257B%2522name%2522%253A%2522datamind%2522%252C%2522command%2522%253A%2522uvx%2522%252C%2522args%2522%253A%255B%2522cosmo-datamind-mcp%2522%255D%252C%2522env%2522%253A%257B%2522DATAMIND_MCP_LANG%2522%253A%2522en%2522%257D%257D) [![Add to Cursor](https://img.shields.io/badge/Cursor-Add_Server-000000?style=flat-square)](https://cursor.com/en/install-mcp?name=datamind&config=eyJjb21tYW5kIjoidXZ4IiwiYXJncyI6WyJjb3Ntby1kYXRhbWluZC1tY3AiXSwiZW52Ijp7IkRBVEFNSU5EX01DUF9MQU5HIjoiZW4ifX0%3D)

For Claude Code (`--scope user` makes it available in every project):

```bash
claude mcp add --scope user datamind -e DATAMIND_MCP_LANG=en -- uvx cosmo-datamind-mcp
claude mcp add --scope user datamind-build -- uvx --from cosmo-datamind-mcp cosmo-datamind-build-mcp
```

`DATAMIND_MCP_LANG=en` switches tool descriptions and messages to English (from 1.2.1; earlier versions ignore it and answer in Chinese). The bundled sample data is in English too. Business names in your own data, SQL and error text from the server are left as they are. Set `DATAMIND_URL` if the workbench is not on `http://localhost:8092`. The tools:

- `datamind`: `check_readiness` reports whether the service, data source, ontology and metrics are ready, `search_concept` finds business concepts, `describe_metric` and `query_metric` read and compute registered metrics, `check_sql` checks SQL before it runs, `search_docs` searches uploaded documents and ontology concepts, and `list_actions`, `invoke_action` and `get_action_status` submit and track actions; high-risk actions wait for human approval
- `datamind-build`: `list_build_sources` and `list_build_skills` show data sources and build skills, `start_build`, `wait_build` and `get_build` start and follow ontology builds, `get_quality` and `review_queue` show quality and items to review, and `list_built_graphs` lists built graphs

Setup for Claude Desktop, Codex and other clients is in [Connect DataMind to your MCP client](docs/guides/mcp-clients.en.md); for a walkthrough with real tool output, see [Using DataMind from Claude Code over MCP](docs/guides/mcp-claude-code.en.md).

Instructions written for agents are in [skills/](skills/README.md) (in Chinese): three skills for setup, querying with validation, and ontology building and review. They give the call order, which statuses can back an answer, and when to refuse.

To give a business role its own agent with a subset of tools and its own knowledge base, use the agent studio in the workbench; see [Build business agents in the agent studio](docs/guides/agent-studio.en.md).

## Examples

These screenshots use the English UI and the English sample database. The agent studio recording above uses the Chinese sample.

<div align="center">
<table width="100%">
  <tr>
    <td width="50%" valign="top">
      <strong>Overview</strong><br />
      <p>What is in the sample: 108 tables, 114 metrics and an ontology of 108 objects and 60 relationships, with two registered metrics charted by month.</p>
      <img src="docs/img/en-overview.png" alt="Overview page with counts of tables, rows, metrics, objects and relationships, and monthly charts of sales, gross profit and production volume" width="400" />
    </td>
    <td width="50%" valign="top">
      <strong>"Gross profit by month in 2025"</strong><br />
      <p>Answered without a model: the question matches a registered metric. The SQL, the row count and the metric definition come with the chart.</p>
      <img src="docs/img/en-qa-result.png" alt="Bar chart of monthly gross profit in 2025 with the metric source and a data summary" width="400" />
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>Which tables the answer used</strong><br />
      <p>From the question to the ontology scope, the candidate tables and the final SQL: which tables were read, why each was considered, and how they were joined.</p>
      <img src="docs/img/en-qa-tables.png" alt="Data sources of an answer in four steps: question, ontology scope, candidates and result SQL" width="400" />
    </td>
    <td width="50%" valign="top">
      <strong>Actions with approval</strong><br />
      <p>Typed actions on business objects. Low-risk ones are recorded at once; high-risk ones wait for a person to approve them.</p>
      <img src="docs/img/en-action-center.png" alt="Action center with seven action types, their risk level and target object" width="400" />
    </td>
  </tr>
</table>
</div>

<details>
<summary>The simple version: upload a spreadsheet, build the ontology, then type or choose a question</summary>

<img src="docs/img/en-simple-mode.png" alt="The simple version: after choosing data and an ontology, the answer shows how it was calculated, the dates covered and the tables used" width="640" />

</details>

The six-table sample is in [examples/sample_db.sql](examples/sample_db.sql); the build and question steps are in the [quick start](QUICKSTART.en.md).

## Published versions

The workbench and the MCP servers are released together under the same version number.

| What | Latest | Where |
|---|---|---|
| Workbench | [![GitHub release](https://img.shields.io/github/v/release/cosmoplat-opensource/cosmo-datamind?label=)](https://github.com/cosmoplat-opensource/cosmo-datamind/releases) | Docker image [`ghcr.io/cosmoplat-opensource/cosmo-datamind`](https://github.com/cosmoplat-opensource/cosmo-datamind/pkgs/container/cosmo-datamind) |
| MCP servers | [![PyPI version](https://img.shields.io/pypi/v/cosmo-datamind-mcp?label=)](https://pypi.org/project/cosmo-datamind-mcp/) | PyPI package [`cosmo-datamind-mcp`](https://pypi.org/project/cosmo-datamind-mcp/), listed in the official MCP Registry as `io.github.cosmoplat-opensource/cosmo-datamind` |

For the changes in each version, upgrade commands, known issues, and which version introduced each MCP capability, see **[Published versions](docs/releases/README.en.md)**.

## With or without a model

Without a model, you can build ontologies, browse graphs, run read-only SQL, and get answers to questions that match a built-in template or a registered metric. For other questions, add an OpenAI-compatible endpoint under 引擎设置 (engine settings) and the model writes the SQL; that SQL goes through the same checks. See [INSTALL.md](INSTALL.md).

## Self-host

| Option | Notes |
|---|---|
| Docker | The `docker run` above; tags `latest`, major.minor (such as `1.2`) and each version, for amd64 and arm64 |
| Docker Compose | `docker compose up -d`; the work directory lives in a volume, and `docker compose pull && docker compose up -d` upgrades |
| Source | The steps above; `./start.sh` runs it in the background |
| Open to other users | There is no built-in login. Put it behind a reverse proxy with authentication and TLS; see [INSTALL.md](INSTALL.md) and [SECURITY.md](SECURITY.md) |

## Documentation

| Topic | Guides |
|---|---|
| Start | [Quick start](QUICKSTART.en.md) · [FAQ](docs/guides/faq.en.md) |
| Your data | [Your own database](docs/guides/own-database.en.md) · [PostgreSQL](docs/guides/postgres.en.md) · [Excel and CSV](docs/guides/excel-csv.en.md) |
| Agents | [MCP clients](docs/guides/mcp-clients.en.md) · [Claude Code walkthrough](docs/guides/mcp-claude-code.en.md) · [Agent studio](docs/guides/agent-studio.en.md) |
| Definitions and governance | [Ontology terms and metrics](docs/guides/ontology-contracts.en.md) · [Field standards and quality checks](docs/guides/field-governance.en.md) · [Governance and change impact](docs/guides/governance-review.en.md) |
| Deploy and develop | [Installation](INSTALL.md) (in Chinese) · [Architecture](ARCHITECTURE.md) (in Chinese) · [Contributing](CONTRIBUTING.md) |

## Recognition

Selected for the 2026 OSCAR "AI + Software" peak practice list, in the AI-native software category. See [docs/awards](docs/awards/README.md).

## Contributing and support

- Stuck connecting your own database, or got it working and have feedback? [Use this form](https://github.com/cosmoplat-opensource/cosmo-datamind/issues/new?template=own_database.yml). It does not have to be a bug
- Common problems: [FAQ](docs/guides/faq.en.md). Questions and ideas: open a [GitHub issue](https://github.com/cosmoplat-opensource/cosmo-datamind/issues). To start contributing, pick one labelled [good first issue](https://github.com/cosmoplat-opensource/cosmo-datamind/issues?q=is%3Aissue%20state%3Aopen%20label%3A%22good%20first%20issue%22); see [CONTRIBUTING.md](CONTRIBUTING.md)
- The backend uses Python and Flask; the frontend is plain JavaScript. Run `python scripts/check.py --suite unit` before opening a pull request. It runs lint, type checks, unit tests, frontend behaviour tests and an isolated HTTP regression, and combined statement and branch coverage of production Python code must stay at or above 99%. Design decisions are recorded under [specs/decisions](specs/map.md); see also [ARCHITECTURE.md](ARCHITECTURE.md)
- If the project is useful to you, a star helps others find it

Apache License 2.0. Third-party components and standard resources shipped with the repository keep their own licenses. See [LICENSE](LICENSE), [NOTICE](NOTICE) and [ontology/standards](ontology/standards/README.md).

<div align="center">

[![Star History Chart](https://api.star-history.com/svg?repos=cosmoplat-opensource/cosmo-datamind&type=date&legend=top-left)](https://www.star-history.com/#cosmoplat-opensource/cosmo-datamind&type=date&legend=top-left)

</div>
