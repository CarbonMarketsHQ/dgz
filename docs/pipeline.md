# Pipeline

dgz works on a package: one directory per methodology that holds the source documents and every
artefact derived from them. It processes a package through a sequence of stages, where each stage
reads what earlier stages wrote, writes its own outputs and ends with a gate. A gate is a fixed,
deterministic check of that stage's output. When a gate fails, `dgz run` stops, because a later
stage built on an unchecked stage produces output that looks finished and is not.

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
into `source/`. Repeat `--tool` for each tool PDF and `--artifact` for the standard's
calculation workbook, if one is published.

On the command line, `<package>` can be either a directory path or a bare name. A path to an
existing directory is used as given. A bare name resolves under the packages root, checked in
order from `--packages`, then `DGZ_PACKAGES`, and finally `./packages`. If a name does not
resolve, dgz exits with an error saying where it looked. Only `dgz init` creates a package.

If `source/` holds more than one PDF that could be the methodology, the ingest stage refuses to
choose between them. Name the methodology with `--methodology-file <file>`, or move the other
files to `source-archive/`, which no stage reads.

## Stages and gates

### S0 ingest

`dgz ingest <package>` converts every PDF in `source/` to Markdown with page anchors. It also
records an index of sections and pages in `parsed/index.json`, and lists the tools and modules
the methodology cites in `parsed/tools.json`, marking which ones were supplied. Ingest parses
PDFs with marker when `marker_single` is on `PATH` and falls back to the pypdfium2 text layer
otherwise (docs/configuration.md, `DGZ_PARSER`). If a parse is already on disk, dgz reuses it
unless `--force` is given, and a record beside each parse says which parser produced it.

Gate G0-PARSE: each supplied document produced text with page references retained.

### S1 extract

`dgz extract <package>` is the only stage that calls a model. It splits the methodology into
slices, asks the model to extract the equations, parameters, applicability conditions and switches
from each slice, merges the results and runs a self-check for symbols used in an equation that
nothing defines. It writes `registry/parameters.yaml`, `registry/equations.yaml`,
`registry/applicability.yaml`, `registry/switches.yaml` and `registry/extraction-log.json`.

Every registry record must quote the text it came from and cite its page. Any record that cannot
be anchored to a page is dropped from the registry and counted in the extraction log. Gaps found
during extraction (unanchored records, equation labels with no body, undefined symbols and
parameters with no unit) go into the gap register, `reports/gaps.json`, which the coverage stage
also writes to.

Model responses are cached (docs/configuration.md, `DGZ_CACHE_DIR`), so a second run on the same
input replays the cache and produces the same registry. Pass `--refresh` to bypass the cache. If
any slice fails, or if you limit the run with `--limit`, dgz leaves an existing registry untouched
unless `--allow-partial` is given, so a partial extraction never replaces a complete one.

Gate G1-PROVENANCE: each registry record cites the page it was taken from. Records that cannot
be referenced to a page are excluded from the registry. The stage fails when no equation was
extracted.

### S2 coverage

`dgz coverage <package>` reads the parsed methodology again without a model, finds every
numbered equation, parameter definition and applicability clause, and checks whether each one
reached the registry. Matching uses token overlap with a threshold of 0.45, and the score for
every decision is written to `reports/coverage.json` so a reader can recompute it. Every miss
becomes a typed entry in the gap register, `reports/gaps.json`. The stage checks coverage against
these thresholds:

| Measure | Threshold | Below the threshold |
|---|---|---|
| Equation coverage | 90% | fail |
| Parameter coverage | 90% | fail |
| Condition coverage | 80% | warn |

The gap register is where a person takes over. Each gap carries a `status` of `open`, `resolved`
or `accepted`, along with `resolved_by`, `resolved_at` and `resolution` fields recording who
decided and why. Later runs merge new gaps into the register while keeping every human resolution
intact.

Gate G2-COVERAGE: each numbered equation, parameter block and applicability clause in the
source document is either mapped to a registry entry or recorded as an unresolved item.

### S3 calc

`dgz calc <package>` imports `calc/engine.py` and calls its `calculate(document)` function on
every fixture in `fixtures/`. The engine is the reference implementation of the methodology's
calculation, written in Python so any engineer can read it. dgz does not generate it: a person or
a coding agent writes it from the registry and the methodology text.

Each fixture is a JSON document in the shape the policy's calculation block receives. Keys that
start with `_` are instructions to dgz rather than calculation inputs:

| Key | Meaning |
|---|---|
| `_label` | The name reports use for the fixture. |
| `_expected` | The standard's own results for this case, where the standard publishes them. |
| `_compare` | Extra output field names to compare in the parity stage. |
| `_sources`, `_artifacts` | Values passed to the policy block as `sources` and `artifacts`. |

Gate G3-CALC: the reference implementation executes each test fixture without raising an
exception. The stage fails when the engine is missing or any fixture raises an exception, and
warns when there are no fixtures.

### S4 parity

`dgz parity <package>` runs every fixture through each implementation present in the package and
compares the results field by field:

| Implementation | Source |
|---|---|
| expected | the fixture's `_expected` block, when present |
| python | `calc/engine.py` |
| guardian | `policy/blocks/<block>.js`, run under Node.js |

Before this stage, run `dgz sync <package> --bundle <candidate.policy>` to copy the calculation
blocks out of the bundle you intend to ship into `policy/blocks/`. That ensures the gate scores
that bundle rather than a hand-kept copy that may have drifted. For CI, pass `--check` to report
drift and exit 1 without writing.

By default, parity runs `pp_er_calcs`, and `--block` chooses another block. Because Guardian
calls a customLogicBlock and a mathBlock differently, the harness runs the block under both
conventions and uses whichever produces a result. If neither does, the report gives both errors.

Parity compares the common result names dgz knows (`be_y`, `er_y`, `ER_y`, `total_VCU` and
others), the fixture's `_compare` list and every field in `_expected`. Values agree when their
relative difference is at most 1e-6. A fixture with no `_expected` block is reported explicitly
as a two-way comparison.

Gate G4-PARITY: the reference implementation, the policy calculation block and the standard's
published values agree within tolerance on each fixture. The stage passes only when every
fixture agrees, fails when any fixture disagrees or errors, and warns when a fixture has nothing
to compare.

### S5 schemas

`dgz schemas <package>` builds three Guardian schema import workbooks from the registry:

- `project-design.xlsx`: project identification, methodology options and applicability attestations
- `monitoring-report.xlsx`: monitored parameters
- `emission-reduction.xlsx`: calculated results

It also writes `schemas/manifest.json` listing the workbooks and their field counts. `--label`
sets the methodology name written into the workbooks, defaulting to the package name in upper
case.

The workbooks are a draft for human review, not a finished design. Sign-off on them is the second
human decision in the pipeline, and docs/getting-started.md describes what to check.

Gate G5-SCHEMA: generated workbooks conform to the ten-column Guardian import contract and each
applicability condition is bound to a schema field.

### S6 guardian

`dgz guardian <package>` checks that a Guardian instance exposes the REST endpoints the
procedure needs. It sends read-only requests through gdn and writes the results to
`reports/guardian.json`, together with the gdn command for each step of the procedure. To also
import the generated workbooks, pass `--import-schemas` with either `--policy <id>` or
`--topic <id>`. Because schemas belong to a policy topic, you must name the target, and importing
requires a gdn login.

This stage requires the optional `guardian` extra. Without gdn or a Guardian URL, it fails with a
message saying what is missing. Pass `--skip guardian` to `dgz run` to leave it out.

Gate G6-GUARDIAN: each step of the procedure has a corresponding REST endpoint available on
the target instance.

### S9 lint

The lint stage scans a policy bundle for the defect classes listed in docs/lint-rules.md. Inside
`dgz run`, it checks the candidate bundle passed with `--bundle <candidate.policy>`, or the
package's `policy/` directory when that directory is a complete bundle. You can also pass
`--reference` (repeatable) and `--corpus <dir>` to include other bundles for context. Findings on
those bundles are reported, but they never decide the gate.

To lint without a package, run `dgz lint <bundle>...` directly on `.policy` archives or unzipped
bundle directories. Pass `--fail-on <severity>` to make the command exit 1 when any finding at
that severity or above fires.

Gate G9-LINT: no defect class of critical severity is recorded against the candidate policy
bundle. The stage warns when the candidate has findings below critical.

### S10 handoff

`dgz handoff <package>` writes `reports/handoff.json`, the summary a project developer receives.
It lists the workbooks to submit against, the fixtures as worked examples, the number of open gaps
and the coverage thresholds. This stage has no gate.

## Running the pipeline

`dgz run <package>` runs ingest, extract, coverage, calc, parity, schemas, guardian, lint and
handoff in order, stopping at the first failed gate. Pass `--only` or `--skip` with
comma-separated stage names to select a subset, or `--continue-on-fail` to run the remaining
stages after a failure for inspection. Every stage except lint can also run alone as
`dgz <stage> <package>`. To run only lint on a package, use
`dgz run <package> --only lint --bundle <candidate.policy>`.

Every stage records its result in `reports/stages.json`. `reports/run.json` combines those
results with the gate definitions and the run's totals, and dgz rebuilds it after every stage
command and at the end of every run. To rebuild `reports/run.json` from the stage outputs alone,
run `dgz report <package>`.

Commands report outcomes through their exit codes:

| Command | Exit 0 | Exit 1 |
|---|---|---|
| `dgz <stage> <package>` | the stage passed or warned | the stage failed |
| `dgz run <package>` | no stage failed | a stage failed |
| `dgz lint <bundle>...` | no `--fail-on` given, or nothing at that severity or above | a finding at the `--fail-on` severity or above |
| `dgz sync --check` | the copies match the bundle | the copies have drifted |
| `dgz fetch <package>` | every source is present and verified | a download failed or a hash differs |

Errors in how a command was called, such as a missing package or a path that is not a bundle,
exit with a message instead of a stage result.

## Other commands

| Command | Purpose |
|---|---|
| `dgz fetch <package>` | Download the files listed in `sources.yaml` and check each SHA-256. |
| `dgz sync <package> --bundle <file>` | Copy calculation blocks from a bundle into `policy/blocks/`. |
| `dgz render <package> --equation N` | Render the page holding an equation as an image (also `--section`, `--page`). Needs `pdftoppm`. |
| `dgz tree <bundle> <root>` | Print a policy's form as a schema tree. `--diff` compares two bundles. |
| `dgz hub <bundle> --template ...` | Compare what a policy sends to a registry against the registry's own template. |
| `dgz practices <bundle> --baseline <bundle>` | Score bundles against Guardian's published best practices. |
| `dgz rules` | List the lint rules. `--markdown` renders docs/lint-rules.md. |

`dgz render` exists because every text extractor flattens mathematics: the scope of a fraction
bar or a summation is lost in extracted text but plain on the page. When an equation reads as
ambiguous, render it before raising the question with anyone.

For details on `dgz hub` and the registry checks, see skills/methodology-registry-parity/SKILL.md.
