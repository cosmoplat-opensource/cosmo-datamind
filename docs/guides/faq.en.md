# FAQ

[中文](faq.md)

## Trying it

**Do I need a large language model?**
No. Without a model you can build ontologies, browse graphs, run read-only SQL, and get answers to questions that match a built-in template or a registered metric; the gross margin question on the sample database is answered that way. To generate SQL for other questions, add an OpenAI-compatible endpoint under 引擎设置 (engine settings).

**What is the quickest way to try it?**
With Docker: `docker run --rm --pull always -p 127.0.0.1:8092:8092 -e DATAMIND_SAMPLE_LANG=en ghcr.io/cosmoplat-opensource/cosmo-datamind:latest`, then open http://127.0.0.1:8092/?lang=en. The image includes a synthetic manufacturing database with 108 tables. Without Docker, you can [open it in GitHub Codespaces](https://codespaces.new/cosmoplat-opensource/cosmo-datamind?quickstart=1&devcontainer_path=.devcontainer%2Fen%2Fdevcontainer.json) with nothing to install, or try it from an AI agent: add the MCP server `uvx cosmo-datamind-mcp`, and if no workbench is running it answers from the same sample data; see [Connect DataMind to your MCP client](mcp-clients.en.md). To keep what you build when the container is recreated, use the repository's `docker-compose.yml`: `docker compose up -d`.

**Does it run on Windows?**
Running from source has not been tested on Windows. Use Docker Desktop to run the image.

## Data

**Which databases can it connect to?**
SQLite (the default; the sample database is SQLite), MySQL and Doris, and PostgreSQL. With a JDK and the Hive JDBC driver it can also connect to Hive and Spark Thrift Server; see [INSTALL.md](../../INSTALL.md). CSV, TSV and Excel files can be uploaded in the UI and used as tables (Excel from 1.2.8); see [Ask questions about Excel or CSV files](excel-csv.en.md).

**Do answers on an external database cover all of its data?**
Not always. MySQL, Doris and PostgreSQL are first sampled read-only into a local copy, and both building and question answering run on that copy: tables of up to 50,000 rows are copied in full, larger ones keep only the latest 20,000 rows. When an answer uses a table that was not copied in full, it opens with 「基于部分数据」 (based on partial data) and the approximate row counts on both sides; totals, counts and rankings then do not represent the whole. Relations between tables are verified on the same local copy: when a table was not copied in full, relations without a foreign key declared in the source stay candidates until someone checks them against the source and confirms them. Resample databases sampled by an earlier version, and rebuild their ontologies.

When a source was sampled from a single PostgreSQL connection, you can click 开启全表查询 (query full tables) on the sampled source on the Build ontology page. From then on, a query that uses an incomplete table is checked locally first and then run on the full table in PostgreSQL, and the answer uses that result. When you build an ontology, relations that held on the sample are also checked on the full tables. These queries are read-only and limited to 15 seconds each. They add load to the source, so the option is off by default. Queries that may not mean the same in both databases, metric queries and monthly summaries still use the local data and are marked as based on partial data.

**Will it change my data?**
No. Data sources are opened read-only and questions run read-only SQL. Ontologies, uploaded tables and audit records are written to the work directory (`workdir/` by default).

**How do I use my own SQLite file in Docker?**
Mount it and set `DATAMIND_DB`: `-v /path/to/data.db:/data/data.db:ro -e DATAMIND_DB=/data/data.db`. With `docker-compose.yml`, uncomment the mount line as the comments in the file describe. [Connect your own database](own-database.en.md) has the full walkthrough.

**Where are built ontologies stored, and do upgrades keep them?**
In the work directory. When running from source, back up `workdir/` before upgrading (see INSTALL.md). With `docker-compose.yml` the work directory is the `datamind-workdir` volume, so `docker compose pull && docker compose up -d` keeps it. A container started with `docker run --rm` loses its data when it is removed.

## Deployment

**Can I open it to my team as is?**
There is no built-in login. Put it behind a reverse proxy with authentication and TLS first; see [INSTALL.md](../../INSTALL.md) and [SECURITY.md](../../SECURITY.md).

**Requests are rejected when I use an IP address or a domain name**
By default only `localhost` and `127.0.0.1` are accepted as the Host. Set `DATAMIND_TRUSTED_HOSTS` for other host names, and `DATAMIND_PUBLIC_ORIGIN` when it is served through a reverse proxy.

**Port 8092 is in use**
Find the process with `lsof -i :8092`, or choose another port with `DATAMIND_PORT`; with Docker, change the left side of `-p`.

**I configured a model but `current_ready` is still false**
Read the `hint` in the response. An OpenAI-compatible endpoint needs both `DATAMIND_LLM_BASE` and `DATAMIND_LLM_KEY`; the base URL follows the provider's documentation and does not include `/chat/completions`.

**The page does not show a change I just made**
The page checks for a new version every 60 seconds and offers to reload. Reload long-open tabs by hand.

## Agents (MCP)

**How do I connect Claude Code, Cursor, VS Code or another client?**
See [Connect DataMind to your MCP client](mcp-clients.en.md).

**Tools answer `DataMind 服务不可达` (service unreachable)**
The workbench is not running, or `DATAMIND_URL` is wrong.

**Can an agent approve actions or certify metrics?**
No. MCP tools can propose and read. Verified relationships, certified metrics and approved actions come only from replayable data evidence or a person in the UI, and high-risk actions wait in a human approval queue.

## Contributing

**Where do I start?**
Pick an issue labelled [good first issue](https://github.com/cosmoplat-opensource/cosmo-datamind/issues?q=is%3Aissue%20state%3Aopen%20label%3A%22good%20first%20issue%22); the workflow is in [CONTRIBUTING.md](../../CONTRIBUTING.md). Questions and ideas go to [GitHub issues](https://github.com/cosmoplat-opensource/cosmo-datamind/issues).
