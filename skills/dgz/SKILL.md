---
name: dgz
description: "Drive dgz, the methodology digitisation engine for Hedera Guardian, from a methodology PDF to tested policy artefacts. Use when digitising a carbon methodology into a Guardian policy, when running or debugging a dgz stage or gate (ingest, extract, coverage, calc, parity, schemas, guardian, lint, handoff), when checking a policy's calculation block against a reference engine, or when linting a Guardian .policy bundle. Triggers: dgz, digitise methodology, digitize methodology, gap register, parity gate, policy lint, lint rules, registry extraction."
allowed-tools: Bash, Read, Write, Edit, Glob, Grep
---

# dgz

dgz turns a methodology PDF into checked Guardian policy artefacts, running one stage at a time
with a gate after each stage. Run the stages in order, read each gate's result before continuing,
and stop at the two human-decision points (the gap register and schema sign-off). Never present a
stage's output as checked when its gate did not pass.

Run every command from the repository root with `uv run dgz ...` unless `dgz` is already on
`PATH`. Full details are in `docs/pipeline.md` (stages and gates), `docs/configuration.md`
(settings) and `docs/lint-rules.md` (lint rules).

## Before starting

Run `dgz doctor` before starting, and read its `failed_required` list. For each failed check,
apply the `fix` it gives or ask the user to apply it. Do not run `gdn login` or pass a password
yourself: logging in requires the user at a terminal. When gdn is missing, run
`dgz setup --yes --skip-login` and then ask the user to run `gdn login`.

## Commands

Commands that take `<pkg>` accept either a package name (resolved under `--packages`,
`DGZ_PACKAGES` or `./packages`) or a path. Commands that take `<bundle>` accept a Guardian
`.policy` archive or an unzipped bundle directory. Pipeline stages are labelled `S0` to `S10`.

### Pipeline commands

| Command | What it does | Requires |
|---|---|---|
| `dgz init <pkg> --pdf <file> [--tool <file>]... [--artifact <xlsx>]` | Creates the package and copies the input files into `source/`. | The PDFs |
| `dgz fetch <pkg>` | Downloads the files listed in `sources.yaml` and checks each file's SHA-256. | Network |
| `dgz ingest <pkg>` | S0: parses files in `source/` into `parsed/` and lists cited tools. | marker (optional) |
| `dgz extract <pkg>` | S1: writes the extracted registry to `registry/*.yaml`, recording a page for every record. | A model key |
| `dgz coverage <pkg>` | S2: checks `registry/*.yaml` against the text and writes `reports/gaps.json`. | `registry/*.yaml` |
| `dgz calc <pkg>` | S3: runs `calc/engine.py` on every fixture. | Engine and fixtures |
| `dgz sync <pkg> --bundle <file>` | Copies the bundle's calculation blocks into `policy/blocks/`. | A bundle |
| `dgz parity <pkg>` | S4: compares expected values, the reference engine and the policy block. | Node.js |
| `dgz schemas <pkg>` | S5: writes three import workbooks to `schemas/`. | `registry/*.yaml` |
| `dgz guardian <pkg>` | S6: probes a Guardian instance through gdn (read-only unless `--import-schemas` is passed). | gdn (the `all` extra), a Guardian URL |
| `dgz run <pkg> --only lint --bundle <file>` | S9: lints the candidate bundle as a gate. | A bundle |
| `dgz handoff <pkg>` | S10: writes `reports/handoff.json`. | The schemas |
| `dgz run <pkg>` | Runs all stages in order, stopping at the first failed gate. | |

`dgz run` accepts `--only` and `--skip` with comma-separated stage names, as well as
`--continue-on-fail`. Pass `--skip guardian` whenever there is no Guardian instance to probe.

### Standalone and utility commands

| Command | What it does | Requires |
|---|---|---|
| `dgz lint <bundle>... [--fail-on <severity>]` | Lints bundles outside any package. | |
| `dgz rules` | Lists the lint rules. | |
| `dgz render <pkg> --equation N` | Renders the page holding an equation as an image. | `pdftoppm` |
| `dgz tree <bundle> <root>` | Prints a policy's form as a schema tree. Pass `--diff` to compare two bundles. | |
| `dgz hub <bundle> --template ...` | Compares a policy's registry payload against the registry's template. | Node.js |
| `dgz practices <bundle> --baseline <bundle>` | Scores bundles against Guardian's published best practices. | |
| `dgz report <pkg>` | Rebuilds `reports/run.json`. | |
| `dgz skills list` / `dgz skills install` | Lists the skills shipped with dgz, or copies them to where an agent reads them. | |
| `dgz doctor` | Checks gdn, the Guardian login, the model key and external tools without installing anything. Writes JSON to stdout and a summary to stderr. | |
| `dgz setup --yes --skip-login` | Installs gdn if it is missing, installs both skill sets, then runs the doctor checks. | uv or pipx |

`dgz hub` fetches templates from Verra's test Project Hub (UAT) by default. Pass `--base` or set
`DGZ_HUB_BASE` to use another registry API. Production templates require a registry account.
Whenever the target API is a test environment, `dgz hub` prints a notice on stderr (without
changing the exit code) and sets `registry_environment` to `test` in its `--out` report. When
reporting `dgz hub` results from a test environment, tell the user that the templates came from
the test environment.

## Reading results

Each stage prints one status line (pass, warn or fail) along with a headline. Full per-stage
results are written to `reports/stages.json`, and `reports/run.json` combines all stages with the
gate rules.

| Exit code | Meaning |
|---|---|
| 0 | The stage passed or warned, or `dgz run` finished with no failed stage. |
| 1 | Any of these occurred: a stage failed its gate; `dgz lint --fail-on` reported a finding at that severity; `dgz sync --check` found drift; `dgz fetch` could not verify a file; `dgz skills install` kept a skill that was edited after it was installed; or `dgz doctor` or `dgz setup` found a required check failing. |

A warn status is not a pass: read its headline and report it to the user. A fail status stops
`dgz run`. Fix the underlying cause rather than rerunning with `--continue-on-fail`. Use
`--continue-on-fail` only to inspect later stages, and tell the user when you do.

## Human decisions

Two points in the pipeline require a human decision. Do not make these decisions yourself, and do
not edit the records that hold them on the user's behalf unless the user tells you what to write.

1. Gap register (after the coverage stage): each gap in `reports/gaps.json` must have `status`
   set to `resolved` or `accepted`, along with `resolved_by`, `resolved_at` and `resolution`. You
   may propose a resolution for each gap, citing the page and reason, for the user to accept.
2. Schema sign-off (after the schemas stage): present the workbooks in `schemas/` for review.
   Where the methodology submits to a registry, include the registry template comparison from the
   `methodology-registry-parity` skill.

## Order of work for a new methodology

1. Run `dgz init`, then `dgz ingest`. Read `parsed/tools.json` and ask the user for every
   outstanding tool. Once you have the tools, copy each tool into `source/` and rerun `dgz ingest`.
2. Run `dgz extract`, then compare the extracted registry in `registry/*.yaml` against the PDF.
   When an equation is ambiguous in the text, run `dgz render <pkg> --equation N` and read the
   rendered page before asking anyone about it.
3. Run `dgz coverage`, then present the open gaps from `reports/gaps.json` for the first human
   decision (the gap register).
4. Write the reference engine in `calc/engine.py` with a `calculate(document)` function and create
   fixtures in `fixtures/`. Where the standard has a calculation workbook, use it to build
   fixtures with `_expected` values. Mark synthetic fixtures as synthetic in `_label`. Then run
   `dgz calc`.
5. Write the policy calculation block into `policy/blocks/`, or sync it from a bundle with
   `dgz sync`, then run `dgz parity`.
6. Run `dgz schemas`, then present the workbooks in `schemas/` for the second human decision
   (schema sign-off).
7. Probe Guardian through gdn by running `dgz guardian <pkg>`. Once the user has a policy and has
   asked for the import, run `dgz guardian <pkg> --import-schemas --policy <id>`. After the policy
   works in dry run, export it with `gdn policy export <id> --out <file>`, run
   `dgz sync <pkg> --bundle <file>` and rerun `dgz parity`.
8. Run `dgz run <pkg> --only lint --bundle <file>`, then work through the critical and high
   findings using `docs/lint-rules.md`.
9. Run `dgz run <pkg> --skip guardian --bundle <file>` for the final review, then report each
   gate's status, the open gap count and the lint totals from `reports/run.json`.

Only write to a Guardian instance when the user asks, and name the instance and policy before
you do.

## Failure modes

| Symptom | Cause | What to do |
|---|---|---|
| Ingest: "more than one document in source/ could be the methodology" | More than one candidate PDF is in `source/`. | Pass `--methodology-file <file>`, or move the other PDFs to `source-archive/`. |
| Extract: "Model is not configured" | No model key is set in the environment or in `.dgz.env`. | Ask the user to set `GEMINI_API_KEY`, or configure the Azure settings with `DGZ_PROVIDER=azure`. |
| Extract: "slices failed; registry left unchanged" | A slice failed (often by exhausting its token budget) while a registry already exists. | Read the reason in the stage headline. Raise `DGZ_SLICE_TOKENS` for a token limit, or rerun for a network error. Pass `--allow-partial` only when the user accepts a partial registry. |
| Extract: same registry returned after a prompt change | Responses are cached. | Rerun with `--refresh`. |
| Coverage: stage fails | Equation or parameter coverage is below 90%. | Read the gaps in `reports/gaps.json`. Improve the parse (with marker) or the extraction, or present the gaps to the user. |
| Calc: "No reference implementation at calc/engine.py" | The reference engine has not been written yet. | Write `calc/engine.py`. dgz never generates it. |
| Parity: both a customLogicBlock and a mathBlock error reported | The block failed under both of Guardian's calling conventions. | Read both errors. The error for the block's actual type is the cause. |
| Parity: results disagree after a policy change | `policy/blocks/` holds a stale copy. | Run `dgz sync <pkg> --bundle <file>`, then rerun `dgz parity`. |
| Guardian: output mentions `dgz setup` and the `all` extra | gdn is not installed where dgz can import it. | Run `dgz doctor` and apply the fix it gives for `gdn library`, or skip the stage with `--skip guardian`. |
| Guardian: "no Guardian URL" | gdn has no profile and no URL was passed. | Ask the user to run `gdn login`, or pass `--guardian-url`. |
| "dgz: no package '<name>'" with the path it looked in | Package names resolve under `--packages`, `DGZ_PACKAGES` or `./packages`, and no package exists there. | Pass the package's path instead, or create it with `dgz init`. |
