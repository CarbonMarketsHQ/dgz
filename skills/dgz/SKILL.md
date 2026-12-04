---
name: dgz
description: Drive dgz, the methodology digitisation engine for Hedera Guardian, from a methodology PDF to tested policy artefacts. Use when digitising a carbon methodology into a Guardian policy, when running or debugging a dgz stage or gate (ingest, extract, coverage, calc, parity, schemas, guardian, lint, handoff), when checking a policy's calculation block against a reference engine, or when linting a Guardian .policy bundle. Triggers: dgz, digitise methodology, digitize methodology, gap register, parity gate, policy lint, lint rules, registry extraction.
allowed-tools: Bash, Read, Write, Edit, Glob, Grep
---

# dgz

dgz turns a methodology PDF into checked Guardian policy artefacts, one stage at a time, with a
gate after each stage. When driving it, run the stages in order, read each gate's result before
continuing, and stop at the two points where the user decides. Never present a stage's output as
checked when its gate did not pass.

Run every command from the repository root with `uv run dgz ...` unless `dgz` is already on
`PATH`. See `docs/pipeline.md` for stages and gates, `docs/configuration.md` for settings, and
`docs/lint-rules.md` for lint rules.

## Commands

Commands that take `<pkg>` accept either a package name (resolved under `--packages`,
`DGZ_PACKAGES` or `./packages`) or a path. Pipeline stages are labelled `S0` to `S10`.

| Command | What it does | Requires |
|---|---|---|
| `dgz init <pkg> --pdf <file> [--tool <file>]... [--artifact <xlsx>]` | Creates the package and copies inputs into `source/`. | The PDFs |
| `dgz fetch <pkg>` | Downloads the files in `sources.yaml` and checks each SHA-256. | Network |
| `dgz ingest <pkg>` | S0: parses `source/` into `parsed/` and lists cited tools. | marker (optional) |
| `dgz extract <pkg>` | S1: writes `registry/*.yaml` with a page for every record. | A model key |
| `dgz coverage <pkg>` | S2: checks the registry against the text and writes `reports/gaps.json`. | The registry |
| `dgz calc <pkg>` | S3: runs `calc/engine.py` on every fixture. | Engine and fixtures |
| `dgz sync <pkg> --bundle <file>` | Copies the bundle's calculation blocks into `policy/blocks/`. | A bundle |
| `dgz parity <pkg>` | S4: compares expected values, the reference engine and the policy block. | Node.js |
| `dgz schemas <pkg>` | S5: writes three import workbooks to `schemas/`. | The registry |
| `dgz guardian <pkg>` | S6: probes a Guardian instance through gdn (read-only unless `--import-schemas` is passed). | `dgz[guardian]`, a Guardian URL |
| `dgz run <pkg> --only lint --bundle <file>` | S9: lints the candidate bundle as a gate. | A bundle |
| `dgz handoff <pkg>` | S10: writes `reports/handoff.json`. | The schemas |
| `dgz run <pkg>` | Runs all stages in order, stopping at the first failed gate. | |
| `dgz lint <bundle>... [--fail-on <severity>]` | Lints bundles outside any package. | |
| `dgz rules` | Lists the lint rules. | |
| `dgz render <pkg> --equation N` | Renders the page holding an equation as an image. | `pdftoppm` |
| `dgz tree <bundle> <root>` | Prints a policy's form as a schema tree. Pass `--diff` to compare two bundles. | |
| `dgz hub <bundle> --template ...` | Compares a policy's registry payload with the registry's template. | Node.js |
| `dgz practices <bundle> --baseline <bundle>` | Scores bundles against Guardian's published best practices. | |
| `dgz report <pkg>` | Rebuilds `reports/run.json`. | |

`dgz run` accepts `--only` and `--skip` with comma-separated stage names, as well as
`--continue-on-fail`. Pass `--skip guardian` whenever there is no Guardian instance to probe.

## Reading results

Each stage prints one status line: pass, warn or fail, with a headline. The full result is in
`reports/stages.json`, and `reports/run.json` combines all stages with the gate rules.

| Exit code | Meaning |
|---|---|
| 0 | The stage passed or warned, or `dgz run` had no failed stage. |
| 1 | A stage failed its gate, `dgz lint --fail-on` reported a finding at that severity, `dgz sync --check` found drift, or `dgz fetch` could not verify a file. |

A warn is not a pass. Read its headline and report it to the user. A fail stops `dgz run`. Fix
the cause rather than rerunning with `--continue-on-fail`. Use `--continue-on-fail` only to
inspect later stages, and tell the user that you did.

## Human decisions

Two points require a human decision. Do not make these decisions yourself, and do not edit the
records that hold them on the user's behalf unless they tell you what to write.

1. Gap register (after coverage): each gap in `reports/gaps.json` needs `status` set to
   `resolved` or `accepted`, along with `resolved_by`, `resolved_at` and `resolution`. You may
   propose a resolution for each gap, with the page and reason, for the user to accept.
2. Schema sign-off (after the schemas stage): present the workbooks in `schemas/` for review.
   Where the methodology submits to a registry, include the registry template comparison from
   the `methodology-registry-parity` skill.

## Order of work for a new methodology

1. Run `dgz init`, then `dgz ingest`. Read `parsed/tools.json` and ask the user for every
   outstanding tool. Copy each into `source/` and rerun ingest.
2. Run `dgz extract`, then compare the extracted registry against the PDF. When an equation is
   ambiguous in the text, run `dgz render <pkg> --equation N` and read the page before asking
   anyone about it.
3. Run `dgz coverage`, then present the open gaps for the first human decision (the gap
   register).
4. Write `calc/engine.py` with a `calculate(document)` function and create fixtures in
   `fixtures/`. Where the standard has a calculation workbook, use it for fixtures with
   `_expected` values. Mark synthetic fixtures as synthetic in `_label`. Run `dgz calc`.
5. Write or sync the policy block into `policy/blocks/`, then run `dgz parity`.
6. Run `dgz schemas`, then present the workbooks for the second human decision (schema
   sign-off).
7. Hand off to Guardian with gdn: run `dgz guardian <pkg>` to probe, then run
   `dgz guardian <pkg> --import-schemas --policy <id>` once the user has a policy and has
   asked for the import. After the policy works in dry run, export it with
   `gdn policy export <id> --out <file>`, run `dgz sync <pkg> --bundle <file>` and rerun
   `dgz parity`.
8. Run `dgz run <pkg> --only lint --bundle <file>`, then work through critical and high findings
   with `docs/lint-rules.md`.
9. Run `dgz run <pkg> --skip guardian --bundle <file>` for the final review, then report each
   gate's status, the open gap count and the lint totals from `reports/run.json`.

Only write to a Guardian instance when the user asks, and name the instance and policy before
you do.

## Failure modes

| Symptom | Cause | What to do |
|---|---|---|
| Ingest: "more than one document in source/ could be the methodology" | Several candidate PDFs are in `source/`. | Pass `--methodology-file <file>`, or move the other PDFs to `source-archive/`. |
| Extract: "Model is not configured" | No model key is set in the environment or `.dgz.env`. | Ask the user to set `GEMINI_API_KEY`, or configure the Azure settings with `DGZ_PROVIDER=azure`. |
| Extract fails with "slices failed; registry left unchanged" | A slice errored, often by exhausting its token budget, and a registry already exists. | Read the reason in the headline. Raise `DGZ_SLICE_TOKENS` for a token limit, or rerun for a network error. Use `--allow-partial` only when the user accepts a partial registry. |
| Extract returns the same registry after a prompt change | Responses are cached. | Rerun with `--refresh`. |
| Coverage fails | Equation or parameter coverage is below 90%. | Read the gaps in `reports/gaps.json`. Improve the parse (marker) or the extraction, or present the gaps to the user. |
| Calc: "No reference implementation at calc/engine.py" | The reference engine has not been written. | Write it. dgz never generates it. |
| Parity reports both a customLogicBlock and a mathBlock error | The block failed under both of Guardian's calling conventions. | Read both errors. The error for the block's actual type is the cause. |
| Parity disagrees after a policy change | `policy/blocks/` holds a stale copy. | Run `dgz sync <pkg> --bundle <file>`, then rerun parity. |
| Guardian stage mentions the `guardian` extra | gdn is not installed. | Run `uv sync --extra guardian`, or skip the stage. |
| Guardian stage: "no Guardian URL" | gdn has no profile and no URL was given. | Run `gdn login`, or pass `--guardian-url`. |
| "dgz: no package '<name>'" with the path it looked in | Package names resolve under `--packages`, `DGZ_PACKAGES` or `./packages`. | Pass the package's path instead, or create it with `dgz init`. |
