# Published versions

[中文](README.md) · **English** · [Back to the project page](../../README.en.md)

The COSMO DataMind workbench and its MCP servers are released together under the same version number. This page lists where each release is published, what changed, and known issues.

Current version: **1.2.7** (2026-12-30).

## Where to get it

| What | Channel | Name | How to get it |
|---|---|---|---|
| Workbench (web app and API) | [GitHub Container Registry](https://github.com/cosmoplat-opensource/cosmo-datamind/pkgs/container/cosmo-datamind) | `ghcr.io/cosmoplat-opensource/cosmo-datamind` | `docker pull ghcr.io/cosmoplat-opensource/cosmo-datamind:1.2.7` |
| Workbench source | [GitHub Releases](https://github.com/cosmoplat-opensource/cosmo-datamind/releases) | tag `v1.2.7` | `git clone --branch v1.2.7 https://github.com/cosmoplat-opensource/cosmo-datamind.git` |
| MCP servers | [PyPI](https://pypi.org/project/cosmo-datamind-mcp/) | `cosmo-datamind-mcp` | `uvx cosmo-datamind-mcp@1.2.7 --version` |
| MCP registry entry | [Official MCP Registry](https://registry.modelcontextprotocol.io/v0/servers?search=cosmo-datamind) | `io.github.cosmoplat-opensource/cosmo-datamind` | Read by clients that support the registry; points to the PyPI package above |

Images are built for amd64 and arm64. There are three kinds of tag: an exact version (`1.2.7`), major.minor (`1.2`, the newest release in that series) and `latest`. Pin an exact version in production.

## MCP servers

One PyPI package contains two MCP servers. They need Python 3.10 or later, talk to the client over stdio and call the workbench over HTTP.

| Command | Purpose | Tools |
|---|---|---|
| `cosmo-datamind-mcp` | Look up concepts and metrics, check SQL, search documents, submit actions | `check_readiness`, `search_concept`, `describe_metric`, `query_metric`, `check_sql`, `search_docs`, `list_actions`, `invoke_action`, `get_action_status` |
| `cosmo-datamind-build-mcp` | Start and follow ontology builds, see quality results and items to review | `list_build_sources`, `list_build_skills`, `list_built_graphs`, `start_build`, `get_build`, `wait_build`, `get_quality`, `review_queue` |

When each capability arrived:

| Capability | Since |
|---|---|
| Install from PyPI; listed in the official MCP Registry | 1.1.2 |
| `--version` and `--help` | 1.1.4 |
| `search_docs`; expose only one agent's tools with `DATAMIND_AGENT` | 1.1.5 |
| `check_readiness`; answers from bundled sample data when no workbench is running | 1.2.0 |
| English for the action and query tools (`DATAMIND_MCP_LANG=en`) | 1.2.1 |
| English for the build tools | 1.2.6 |

For client setup, see [Connect DataMind to your MCP client](../guides/mcp-clients.en.md).

## Check your version and upgrade

```bash
# MCP servers: show the version, or force the newest one
uvx cosmo-datamind-mcp --version
uvx --refresh cosmo-datamind-mcp@latest --version

# Workbench with docker run
docker run --rm --pull always -p 127.0.0.1:8092:8092 -e DATAMIND_SAMPLE_LANG=en ghcr.io/cosmoplat-opensource/cosmo-datamind:latest

# Workbench with Docker Compose; the work directory is in a volume and is kept
docker compose pull && docker compose up -d
```

Use the same version for the workbench and the MCP servers. To pin the MCP version in a client, write `cosmo-datamind-mcp==1.2.7` instead of `cosmo-datamind-mcp`. Back up the work directory before upgrading.

## Version list

Dates are GitHub release times (UTC). Each version links to its full release notes.

| Version | Date | Image | MCP package | Main changes |
|---|---|:---:|:---:|---|
| [1.2.7](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.2.7) | 2026-12-30 | ✓ | ✓ | English quick start and Ontology graph page; `IN` and `IS NULL` conditions in past SQL are read into metrics |
| [1.2.6](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.2.6) | 2026-12-29 | ✓ | ✓ | Answer quality page; start actions from the rows of an answer; query full tables in PostgreSQL; import Apache Ossie semantic models; download answers as CSV |
| [1.2.5](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.2.5) | 2026-12-28 | ✓ | ✓ | The English sample starts in the image again; Data catalog page in English |
| [1.2.4](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.2.4) | 2026-12-28 | ✓ | ✓ | Try it in GitHub Codespaces; stopped queries are revised using the actual data; duplicate agents in the agent studio |
| [1.2.3](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.2.3) | 2026-12-27 | ✓ | ✓ | No switching to another name or number when nothing matches; faster on databases with many tables |
| [1.2.2](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.2.2) | 2026-12-26 | ✓ | ✓ | Answers state the default scope they used; full PostgreSQL walkthrough |
| [1.2.1](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.2.1) | 2026-12-24 | ✓ | ✓ | PostgreSQL sources; English sample data; answers say when a table was only partly sampled |
| [1.2.0](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.2.0) | 2026-12-23 | ✓ | ✓ | MCP servers bundle sample data, so they can be tried without a deployment; guide to connecting your own database; metric drift detection |
| [1.1.5](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.1.5) | 2026-12-20 | ✓ | ✓ | Agent studio; document search tool |
| [1.1.4](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.1.4) | 2026-12-18 | ✓ | ✓ | More accurate double-counting checks; Docker Compose; documentation site |
| [1.1.3](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.1.3) | 2026-12-18 | ✓ | ✓ | Chinese and English UI toggle; MCP servers report their real version |
| [1.1.2](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.1.2) | 2026-12-18 | ✓ | ✓ | MCP servers first published to PyPI and the official MCP Registry |
| [1.1.1](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.1.1) | 2026-12-18 | ✓ | — | Clarifying questions are no longer shown as failures; cleaner sample data |
| [1.1.0](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.1.0) | 2026-12-17 | ✓ | — | First published image; metric contracts and clarifying questions; field standards, quality checks and lineage |

The earlier `V1.0` (2026-09-28) is a source tag only, with no image or MCP package.

## Known issues

| Versions | Problem | What to do |
|---|---|---|
| 1.2.7 and earlier | Uploaded Excel files are kept as reference documents and do not become tables you can query | Save each sheet as CSV and upload that. The main branch already supports Excel; it ships in 1.2.8 |
| 1.2.7 and earlier | The MCP tool `wait_build` keeps sending requests while it waits, and long builds may end with a "not reachable" error | Call `get_build` from time to time instead. Fixed on the main branch; ships in 1.2.8 |
| 1.2.2 to 1.2.4 | The image does not start with `-e DATAMIND_SAMPLE_LANG=en` | Upgrade to 1.2.5 or later |

## Not released yet

These are on the main branch and will ship in 1.2.8. To use them now, [run from source](../../README.en.md#from-source):

- Without a model, amounts can be asked in units of 10,000 or 100 million, and "which month was highest" returns one result
- The evaluation has a "Local rules" option that needs no model and costs nothing. Scope is now checked against the data, so queries written differently that read the same rows are no longer flagged
- Comparisons with the previous period, the same period last year, or another period are answered without a model
- Without a model, more everyday questions are answered directly: half years, quarters, rankings, and questions about one value of a related object, such as the sales of customers in one province
- The evaluation page says when its results come from an earlier question set, and the alert page offers examples to start from
- Details and graph views of robotics ontologies are now in English
- In the English interface, error messages, answer feedback, exported reports and object details in the graph are now in English
- Metric alerts: set a condition on a metric. It is checked against the latest complete month, and a triggered alert can be split by dimension to show where the change is
- Answers let you switch the chart type, save the chart to a dashboard, and explore the same metric by other dimensions
- Ontologies with unconfirmed relationships open in the simple version. Requests with a wrong field type get a 400 reply that names the field
- Pages explain what is missing and what to do next when there is no ontology, no table, or a read fails. Example questions come from the metrics of the current ontology
- The SQL workbench lists the tables of the data source, previews a table on click and exports results to CSV. The SPARQL page lets you pick an ontology. Metrics can be searched and filtered by status. Connections, the SQL workbench and SPARQL are available in English
- Page files are compressed and are not downloaded again unless they change
- The bundled evaluation set has 32 questions, and results are broken down by question type
- The Build ontology page is available in English, keeps optional inputs under More settings, and shows the result with a button to ask questions when a build finishes. Skills can carry an English summary
- Review, Ontology library, Metadata coverage, Glossary, Data quality, Charts and Engine settings are available in English. Metadata coverage lists the relationships without a standard mapping, and the library shows how many objects and relationships each ontology has
- View SQL has a button that copies the query
- Question evaluation tests the real answers, takes your own questions, compares answers with several rows and keeps a history
- The SQL workbench, Charts and SPARQL pages start with a query for the current data, Ontology chat lists each edit in words, and the catalog filters by the table prefixes that exist
- The home page lists pending work, recent questions and the last 7 days of answers, and takes a question directly. The side menu has five groups
- The simple version at `/simple`: upload a spreadsheet, build the ontology with one click, and ask by typing or choosing from lists. It shares its backend with the full workbench
- Each sheet of an uploaded Excel file becomes a table you can query
- An upload by someone else no longer interrupts questions that do not read uploaded data
- Ontology chat and root-cause diagnosis can query the actual data, and the page lists each query with its result
- Ontology chat and root-cause diagnosis receive all the objects a question mentions, and answers are explained in the language of the question
