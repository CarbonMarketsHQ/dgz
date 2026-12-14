# Changelog

All notable changes to dgz are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## Unreleased

Found digitizing Verra VM0032 v1.0 and the CLEAR methodology (Aug 2025) without a model key.

### Fixed

- The equation harvest reads the printed `(N)` labels Verra and most PDFs set beside a
  formula, and `Equation (N)` / `Equations (2), (3) and (27)` citations, besides `Eq. N`.
  With marker and no LLM pass, VM0032 went from 6 to 40 of its 54 equations (the other 14
  labels are not in marker's output) and CLEAR from 4 to all 30. Journal volume(issue)
  pairs such as `15(12)` and prose enumerations are not taken for labels.
- The parameter harvest reads `Data / Parameter` boxes, the layout Verra and CLEAR use,
  not only Gold Standard's `Parameter ID` tables, as the module said it did. VM0032 went
  from 0 to 33 parameters and CLEAR from 0 to 30. Symbols printed in mathematical italic
  (𝐵𝐸𝑦) are normalised to plain letters.
- `dgz doctor` reports an unreachable Guardian (gdn's exit code 3) as unreachable, with a
  hint to start it, instead of "not logged in" and a hint to log in.
- Lint rule Z001 reads a call's own arguments with brackets balanced, so the initial 0 of
  an enclosing `reduce(..., 0)` is no longer taken for a lookup chain's last resort.

### Added

- The coverage gate names the equations the parse lost. A number missing between two printed
  labels is listed with the pages it sits between and the `dgz render` command that shows
  them, so the agent can read it off the image; it counts as mapped once the registry holds
  it. VM0032 now reads 54 of 54 instead of 40.
- With `--bundle`, the parity gate holds the block's output to the schema Guardian
  validates it against, level by level, and fails a fixture whose block writes a field the
  schema does not declare there (Guardian refuses such a document at run time).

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
