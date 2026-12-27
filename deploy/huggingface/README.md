---
title: COSMO DataMind
emoji: 🏭
colorFrom: indigo
colorTo: blue
sdk: docker
app_port: 8092
pinned: false
license: apache-2.0
short_description: Ontology-grounded data Q&A on a demo factory DB
tags:
  - ontology
  - text-to-sql
  - semantic-layer
  - knowledge-graph
  - mcp
---

# COSMO DataMind online demo

Ask questions in Chinese about a synthetic manufacturing database (108 tables: sales, purchasing, production, quality, energy). When a question does not say which metric definition to use, DataMind asks first. Every answer shows the SQL that ran and the tables it read.

Try: `2025 年各产品线的销售额和毛利率是多少？`

This is a public sandbox. No model key is configured, data resets when the Space restarts, and anything you upload is visible to other visitors. Do not upload real data.

- Source: https://github.com/cosmoplat-opensource/cosmo-datamind
- Run it yourself: `docker run --rm --pull always -p 127.0.0.1:8092:8092 ghcr.io/cosmoplat-opensource/cosmo-datamind:latest`
- MCP server for AI agents: https://glama.ai/mcp/servers/cosmoplat-opensource/cosmo-datamind
