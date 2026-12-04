# Changelog

All notable changes to dgz are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## 0.1.0

The first public release.

- A pipeline of nine stages that turns a methodology PDF into Guardian policy artefacts:
  ingest, extract, coverage, calc, parity, schemas, guardian, lint and handoff. Every stage
  except handoff ends in a gate.
- Page provenance tracked for every registry record, and a gap register that keeps human
  resolutions across runs.
- A parity harness that runs a policy's calculation block under both of Guardian's calling
  conventions and compares the results with a Python reference engine and the standard's own
  values.
- A policy linter with 50 rules, documented in docs/lint-rules.md, which is generated from
  `dgz/rules.yaml`. It accepts `.policy` archives and unzipped bundles.
- `dgz hub` to compare a policy's registry payload with the registry's published template,
  plus the `dgz tree`, `dgz practices`, `dgz render` and `dgz sync` commands.
- `dgz fetch` to retrieve public inputs pinned by SHA-256, and an example package for Gold
  Standard's MECD v2.0.
- Configuration loaded from the environment or a `.dgz.env` file, with Gemini as the default
  model provider and Azure AI Foundry as an alternative.
- gdn available as the optional extra `dgz[guardian]`. Every stage except the Guardian stage
  runs without it.
