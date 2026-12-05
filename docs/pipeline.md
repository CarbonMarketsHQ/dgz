# Pipeline

dgz works on a package: one directory per methodology that holds the source documents and every
artefact derived from them. It processes a package through a sequence of stages, where each stage
reads what earlier stages wrote, writes its own outputs and ends with a gate. A gate is a fixed,
deterministic check of that stage's output. When a gate fails, `dgz run` stops, because a later
stage built on an unchecked stage produces output that looks finished and is not. Most stages run
automatically, while a person or coding agent writes the reference calculation (`calc/engine.py`)
and a person reviews the gap register and signs off on the generated schemas.

## The package

```
<package>/
  sources.yaml        optional: public inputs that `dgz fetch` downloads and verifies
  source/             the methodology PDF, the tool PDFs it cites, the calculation workbook
  parsed/             S0: page-anchored text and the tool inventory
  registry/           S1: equations, parameters, conditions and switches, with pages
  calc/engine.py      the reference calculation, written by a person or an agent
  fixtures/*.json     test cases the calc and parity stages run
  policy/blocks/      copies of the policy's calculation blocks, written by `dgz sync`
  schemas/            S5: Guardian import workbooks and manifest.json
  reports/            every stage's report, the gap register and run.json
```

`dgz init <package> --pdf <methodology.pdf>` creates these directories and copies the inputs
into `source/`. Repeat `--tool` for each tool PDF, and include `--artifact` for the standard's
calculation workbook if one is published.

On the command line, `<package>` can be either a directory path or a bare name. A path to an
existing directory is used as given. A bare name resolves inside the packages root, which dgz
finds by checking `--packages`, then `DGZ_PACKAGES`, then `./packages`. If the package does not
exist, dgz exits with an error showing where it looked, because only `dgz init` creates a package.

If `source/` holds more than one PDF that could be the methodology, the ingest stage refuses to
choose between them. Pass `--methodology-file <file>` to identify the methodology, or move the
other files to `source-archive/`, which no stage reads.

## Stages and gates

### S0 ingest

`dgz ingest <package>` converts every PDF in `source/` to Markdown with page anchors under
`parsed/`. It also writes an index of sections and pages to `parsed/index.json` and lists the
tools and modules the methodology cites in `parsed/tools.json`, marking which ones were supplied
in `source/`.

Ingest parses PDFs with marker when `marker_single` is on `PATH`, and falls back to the pypdfium2
text layer otherwise (see `DGZ_PARSER` in docs/configuration.md). A record beside each parsed
file notes which parser produced it. If parsed output is already on disk, dgz reuses it unless
you pass `--force`.

Gate G0-PARSE: each supplied document produced text with page references retained.

### S1 extract

`dgz extract <package>` is the only stage that calls a model. It splits the parsed methodology
into slices, asks the model to extract the equations, parameters, applicability conditions and
switches from each slice, and merges the results. It then checks for undefined symbols used in
equations and writes `registry/parameters.yaml`, `registry/equations.yaml`,
`registry/applicability.yaml`, `registry/switches.yaml` and `registry/extraction-log.json`.

Every registry record must quote its source text and cite its page. Any record that cannot be
anchored to a page is dropped from the registry and counted in `registry/extraction-log.json`.
Gaps found during extraction (unanchored records, equation labels with no body, undefined symbols
and parameters with no unit) are written to the gap register, `reports/gaps.json`, which the
coverage stage also updates.

Model responses are cached (see `DGZ_CACHE_DIR` in docs/configuration.md), so a second run on the
same input replays the cache and produces the same registry. Pass `--refresh` to bypass the cache.
If any slice fails, or if you restrict the run with `--limit`, dgz leaves any existing registry
untouched unless you pass `--allow-partial`. That prevents a partial extraction from replacing a
complete one.

Gate G1-PROVENANCE: each registry record cites the page it was taken from. Records that cannot
be referenced to a page are excluded from the registry. The stage fails when no equation is
extracted.

### S2 coverage

`dgz coverage <package>` reads the parsed methodology again without a model, finds every
numbered equation, parameter definition and applicability clause, and checks whether each one
reached the registry. Matching uses token overlap with a threshold of 0.45, and
`reports/coverage.json` records the score for every decision so a reader can recompute it. Each
unmatched item is written as a typed entry in `reports/gaps.json`. The stage checks coverage
against these thresholds:

| Measure | Threshold | Below threshold |
|---|---|---|
| Equation coverage | 90% | fail |
| Parameter coverage | 90% | fail |
| Condition coverage | 80% | warn |

Reviewing the gap register (`reports/gaps.json`) is where a person takes over. Each gap carries a
`status` of `open`, `resolved` or `accepted`, along with `resolved_by`, `resolved_at` and
`resolution` fields that record who decided and why. Later runs merge new gaps into
`reports/gaps.json` while keeping every human resolution intact.

Gate G2-COVERAGE: each numbered equation, parameter block and applicability clause in the
source document is either mapped to a registry entry or recorded as an unresolved item.

### S3 calc

`dgz calc <package>` imports `calc/engine.py` and calls its `calculate(document)` function on
every fixture in `fixtures/`. This engine is the Python reference implementation of the
methodology's calculation, written so any engineer can read it. Because dgz does not generate
`calc/engine.py`, a person or a coding agent writes it from the registry and the methodology text.

Each fixture is a JSON document shaped like the input the policy's calculation block receives.
Keys starting with `_` are instructions to dgz rather than calculation inputs:

| Key | Meaning |
|---|---|
| `_label` | The name reports use for the fixture. |
| `_expected` | The standard's own results for this case, where the standard publishes them. |
| `_compare` | Extra output field names to compare in the parity stage. |
| `_sources`, `_artifacts` | Values passed to the policy block as `sources` and `artifacts`. |

Gate G3-CALC: the reference implementation executes each test fixture without raising an
exception. The stage also fails when `calc/engine.py` is missing, and warns when there are no
fixtures.

### S4 parity

`dgz parity <package>` runs every fixture through each implementation present in the package and
compares their outputs field by field:

| Implementation | Source |
|---|---|
| expected | the fixture's `_expected` block, when present |
| python | `calc/engine.py` |
| guardian | `policy/blocks/<block>.js`, run under Node.js |

Before this stage, run `dgz sync <package> --bundle <candidate.policy>` to copy the calculation
blocks from the policy bundle you intend to ship into `policy/blocks/`. This ensures the gate
tests the bundle you intend to ship rather than a hand-kept copy that may have drifted. In CI,
pass `--check` to report drift and exit 1 without writing.

By default, parity runs the `pp_er_calcs` block. Pass `--block` to choose another. Because
Guardian calls a customLogicBlock and a mathBlock differently, parity runs the block under both
conventions and uses whichever produces a result. If neither does, the report includes both
errors.

Parity compares the common output fields dgz recognises (`be_y`, `er_y`, `ER_y`, `total_VCU` and
others), any fields in the fixture's `_compare` list and every field in `_expected`. Values agree
when their relative difference is at most 1e-6. A fixture with no `_expected` block is reported
explicitly as a two-way comparison between the `python` and `guardian` implementations.

Gate G4-PARITY: the reference implementation, the policy calculation block and the standard's
published values agree within tolerance on each fixture. The stage fails when any fixture disagrees
or fails with an error, and warns when a fixture has nothing to compare.

### S5 schemas

`dgz schemas <package>` builds three Guardian schema import workbooks in `schemas/` from the
registry:

- `project-design.xlsx`: project identification, methodology options and applicability attestations
- `monitoring-report.xlsx`: monitored parameters
- `emission-reduction.xlsx`: calculated results

It also writes `schemas/manifest.json` listing the workbooks and their field counts. Pass
`--label` to set the methodology name written into the workbooks (it defaults to the package name
in upper case).

The workbooks are a draft for human review, not a finished design. Sign-off on them is the second
human decision in the pipeline, after reviewing the gap register. See docs/getting-started.md for
what to check.

Gate G5-SCHEMA: generated workbooks conform to the ten-column Guardian import contract and each
applicability condition is bound to a schema field.

### S6 guardian

`dgz guardian <package>` checks that a Guardian instance exposes the REST endpoints the
procedure needs. It sends read-only requests through gdn and writes the results to
`reports/guardian.json`, along with the gdn command for each step of the procedure. To import the
generated workbooks as well, pass `--import-schemas` with either `--policy <id>` or
`--topic <id>`, since schemas belong to a policy topic. Importing also requires a gdn login.

This stage requires the optional `guardian` extra. Without gdn or a Guardian URL, it fails with a
message saying what is missing. Pass `--skip guardian` to `dgz run` to omit this stage.

Gate G6-GUARDIAN: each step of the procedure has a corresponding REST endpoint available on
the target instance.

### S9 lint

The lint stage scans a policy bundle for the defect classes listed in docs/lint-rules.md. Inside
`dgz run`, it checks the candidate bundle passed with `--bundle <candidate.policy>`, or the
package's `policy/` directory when that directory is a complete bundle. You can also repeat
`--reference` or pass `--corpus <dir>` to include other bundles for context. Findings on those
extra bundles are reported, but they do not affect the gate.

Unlike the other stages, `dgz lint <bundle>...` runs directly on `.policy` archives or unzipped
bundle directories without a package. Pass `--fail-on <severity>` to exit 1 when any finding at
or above that severity is reported.

Gate G9-LINT: no defect class of critical severity is recorded against the candidate policy
bundle. The stage warns when the candidate has findings below critical.

### S10 handoff

`dgz handoff <package>` writes `reports/handoff.json`, the summary a project developer receives.
It lists the workbooks to submit against, the fixtures as worked examples, the number of open gaps
and the coverage thresholds. This stage has no gate.

## Running the pipeline

`dgz run <package>` runs ingest, extract, coverage, calc, parity, schemas, guardian, lint and
handoff in order, stopping at the first failed gate. Pass `--only` or `--skip` with
comma-separated stage names to select a subset, or pass `--continue-on-fail` to keep running
remaining stages after a failure so you can inspect their results. Every stage except lint can
also run on its own as `dgz <stage> <package>`. To run only lint on a package, use
`dgz run <package> --only lint --bundle <candidate.policy>`.

Every stage records its result in `reports/stages.json`. After each stage command and at the end
of a run, dgz rebuilds `reports/run.json` by combining those results with the gate definitions
and the run's totals. To rebuild `reports/run.json` from the stage outputs alone, run
`dgz report <package>`.

Commands report outcomes through their exit codes:

| Command | Exit 0 | Exit 1 |
|---|---|---|
| `dgz <stage> <package>` | The stage passes or warns. | The stage fails. |
| `dgz run <package>` | No stage fails. | Any stage fails. |
| `dgz lint <bundle>...` | No `--fail-on` severity is given, or no finding reaches that severity. | Any finding is at or above the `--fail-on` severity. |
| `dgz sync --check` | The copies match the bundle. | The copies have drifted. |
| `dgz fetch <package>` | Every source is present and verified. | A download fails or a hash differs. |
| `dgz skills install` | Every skill is installed, updated or already current. | A skill edited since it was installed is kept. Pass `--force` to replace it. |
| `dgz doctor` | Every required check passes. | Any required check fails. |
| `dgz setup` | Every required check passes at the end. | A step cannot finish, or a required check fails at the end. |

For individual stage commands and `dgz run`, warnings still exit 0. When a command is called
incorrectly, such as with a missing package or a path that is not a bundle, dgz exits with a
message instead of a stage result.

## Other commands

| Command | Purpose |
|---|---|
| `dgz fetch <package>` | Download the files listed in `sources.yaml` and check each file's SHA-256. |
| `dgz sync <package> --bundle <file>` | Copy calculation blocks from a policy bundle into `policy/blocks/`. |
| `dgz render <package> --equation N` | Render the page holding an equation as an image (also accepts `--section` and `--page`). Requires `pdftoppm`. |
| `dgz tree <bundle> <root>` | Print a policy's form as a schema tree. Pass `--diff` to compare two bundles. |
| `dgz hub <bundle> --template ...` | Compare what a policy sends to a registry against the registry's own template. |
| `dgz practices <bundle> --baseline <bundle>` | Score bundles against Guardian's published best practices. |
| `dgz rules` | List the lint rules. Pass `--markdown` to render docs/lint-rules.md. |
| `dgz skills list` | List the agent skills that ship with dgz. |
| `dgz skills install` | Copy the agent skills that ship with dgz to where a coding agent reads them (`--agent`, `--global`, `--dest`, `--force`). |
| `dgz setup` | Install gdn, log in to Guardian, install both skill sets, then run `dgz doctor`. See docs/getting-started.md. |
| `dgz doctor` | Check gdn, the Guardian login, the model key and external tools. Prints JSON on stdout and a summary on stderr. |

`dgz render` exists because every text extractor flattens mathematics: the scope of a fraction
bar or a summation is lost in extracted text but plain on the page. When an equation reads as
ambiguous, render it before raising the question with anyone.

By default, `dgz hub` fetches templates from Verra's test Project Hub (UAT). While targeting a
test environment, each run prints a notice on stderr without changing the exit code, and the
`--out` report sets `registry_environment` to `test`. Production templates require a registry
account. Set a production base with `--base` or `DGZ_HUB_BASE`. For details on `dgz hub` and the
registry checks, see skills/methodology-registry-parity/SKILL.md.
