# COSMO DataMind

[![CI](https://github.com/cosmoplat-opensource/cosmo-datamind/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/cosmoplat-opensource/cosmo-datamind/actions/workflows/ci.yml?query=branch%3Amaster)
[![PyPI](https://img.shields.io/pypi/v/cosmo-datamind-mcp)](https://pypi.org/project/cosmo-datamind-mcp/)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Glama MCP server](https://glama.ai/mcp/servers/cosmoplat-opensource/cosmo-datamind/badges/score.svg)](https://glama.ai/mcp/servers/cosmoplat-opensource/cosmo-datamind)

[中文](README.md) · **English** · [Documentation site](https://cosmoplat-opensource.github.io/cosmo-datamind/en/)

![Asked for 2025 sales and gross margin by product line, DataMind first asks which margin definition and which orders to count, then shows one row per product line and the SQL it ran](docs/img/clarify-demo.gif)

COSMO DataMind is a workbench for modelling industrial data as an ontology and asking questions about it. You map business objects (orders, products, production lines) to source tables and columns, and record how they relate and how each metric is calculated. When someone asks a question, the answer shows the result, the SQL that ran and the tables it read, so the numbers can be rechecked.

The UI opens in English when your browser prefers English. You can also switch with the 中文 / EN button in the top bar, or open the page with `?lang=en`. The top bar, menu, overview and question pages are translated so far; other pages and most docs are still in Chinese. Help with English is welcome; see [CONTRIBUTING.md](CONTRIBUTING.md).

## Try it locally

Python 3.10+ on macOS or Linux. The repository includes a synthetic manufacturing database, so you don't need a model key to try it.

```bash
git clone https://github.com/cosmoplat-opensource/cosmo-datamind.git
cd cosmo-datamind
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python server.py
```

Open http://127.0.0.1:8092/?lang=en. On the Ontology graph page, select an object to see the tables bound to it, or click an edge to see the join keys and the evidence that verified it. The sample database has 108 synthetic tables covering sales, purchasing, production, quality and energy use.

With Docker, no clone needed:

```bash
docker run --rm -p 127.0.0.1:8092:8092 ghcr.io/cosmoplat-opensource/cosmo-datamind:latest
```

To build the image from source, run `docker build -t cosmo-datamind .` in a clean clone.

The service has no built-in login. Before exposing it to other users, put it behind a reverse proxy with authentication and TLS. See [INSTALL.md](INSTALL.md) and [SECURITY.md](SECURITY.md).

## What it does

- **Data catalog and ontology building.** Browse tables and columns, and infer object relationships from the database schema and the values in it. Business documents and industry standards can inform the model; people review the candidate relationships, names and definitions.
- **Metrics and question answering.** Define a metric's aggregation, filters and time column once, then compile and check the SQL. Each question is checked against the chosen ontology for scope, join conditions and double-counting risk, and the answer shows how it was calculated.
- **Review and maintenance.** Detect changes in data sources, inspect relationship evidence, record human decisions and version the ontology. A fixed set of questions can compare results before and after a change.
- **Standards and integration.** Export RDF and JSON-LD, query the graph with SPARQL, and let external agents start builds, follow progress or check a SQL statement before it runs, through MCP servers and an HTTP API.
- **Domain applications.** Optional skills for manufacturing and energy/carbon modelling. A robotics example builds OWL from behaviour-tree XML and node models.

## With or without a model

Without a model, you can build ontologies, browse graphs, run read-only SQL, and get answers to questions that match a built-in template or a registered metric. For other questions, add an OpenAI-compatible endpoint under 引擎设置 (engine settings) and the model will write the SQL. The generated SQL goes through the same checks. See [INSTALL.md](INSTALL.md).

## Use it from an agent (MCP)

Two stdio MCP servers ship with the repository:

- `mcp_build_server.py` lists data sources, starts ontology builds, follows their progress and reads the review queue.
- `mcp_action_server.py` looks up concepts and metric definitions, checks SQL before it runs, and records proposed decisions; high-risk proposals go to a human approval queue.

Agents can propose and read, but not approve. No tool marks a relationship as verified, certifies a metric or approves an action: those come only from replayable data evidence or from a person in the UI.

```bash
claude mcp add datamind -- python3 /absolute/path/to/mcp_action_server.py
claude mcp add datamind-build -- python3 /absolute/path/to/mcp_build_server.py
```

Set `DATAMIND_URL` if the service is not on `http://localhost:8092`. For a walkthrough with real tool output, see [Using DataMind from Claude Code over MCP](docs/guides/mcp-claude-code.en.md). The servers are listed on [Glama](https://glama.ai/mcp/servers/cosmoplat-opensource/cosmo-datamind), where you can browse the tools and their quality score.

## Development

The backend uses Python and Flask; the frontend is plain JavaScript. Run `python scripts/check.py --suite unit` before opening a pull request. It runs lint, type checks, unit tests, frontend behaviour tests and an isolated HTTP regression. Combined statement and branch coverage of production Python code must stay at or above 99%. Design decisions are recorded under [specs/decisions](specs/map.md). See [CONTRIBUTING.md](CONTRIBUTING.md) and [ARCHITECTURE.md](ARCHITECTURE.md).

## Recognition

Selected for the 2026 OSCAR "AI + Software" peak practice list, in the AI-native software category. See [docs/awards](docs/awards/README.md).

## License

Apache License 2.0. Third-party components and standard resources shipped with the repository keep their own licenses. See [LICENSE](LICENSE), [NOTICE](NOTICE) and [ontology/standards](ontology/standards/README.md).
