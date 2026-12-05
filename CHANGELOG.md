# Changelog

All notable changes to dgz are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## 0.1.0

The first public release.

- A nine-stage pipeline turns a methodology PDF into Guardian policy artefacts: ingest,
  extract, coverage, calc, parity, schemas, guardian, lint and handoff. Every stage except
  handoff ends with a gate.
- dgz tracks page provenance for every registry record, and a gap register retains human
  resolutions across runs.
- A parity harness runs a policy's calculation block under both of Guardian's calling
  conventions and compares the results against a Python reference engine and the standard's
  own values.
- A policy linter with 50 rules checks `.policy` archives and unzipped bundles. The rules
  are documented in `docs/lint-rules.md`, which is generated from `dgz/rules.yaml`.
- `dgz hub` compares a policy's registry payload against the registry's published template.
  By default, templates come from a registry test environment, and when they do, `dgz hub`
  says so on stderr and in its report.
- `dgz fetch` retrieves public inputs pinned by SHA-256. The release includes an example
  package for Gold Standard's MECD v2.0.
- dgz also provides the `dgz tree`, `dgz practices`, `dgz render` and `dgz sync` commands.
- dgz loads configuration from the environment or a `.dgz.env` file. Gemini is the default
  model provider, with Azure AI Foundry as an alternative.
- gdn is available as the optional extra `dgz[guardian]`. Every stage except
  the Guardian stage runs without it. The `dgz[all]` extra installs every optional feature.
- The `dgz` and `methodology-registry-parity` agent skills ship inside the package.
  `dgz skills list` lists them, and `dgz skills install` copies them to where a coding agent
  reads skills.
- `dgz setup` installs `gdn`, logs in to Guardian, installs the Guardian and dgz agent
  skills, and runs `dgz doctor`. `dgz doctor` checks `gdn`, the Guardian login, the model key
  and external tools without installing anything.
