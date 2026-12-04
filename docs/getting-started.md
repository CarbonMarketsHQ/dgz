# Getting started

This guide walks you from cloning the repository to a digitised methodology. It covers what to
install, how dgz works alongside gdn and the Guardian agent skills, and the sequence of stages
for a new methodology, including the two points where a person has to make a decision instead
of dgz.

## Install

You need Python 3.8 or later and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/CarbonMarketsHQ/dgz
cd dgz
uv sync --extra dev
uv run dgz --version
```

Install these tools as well:

| Tool | Why | How |
|---|---|---|
| Node.js | `dgz parity` runs the policy's calculation block under Node, and `dgz hub` runs the policy's transformation. | Install from https://nodejs.org/ or your package manager. CI uses Node 22. |
| poppler | `dgz render` renders methodology pages with `pdftoppm`. | Run `brew install poppler` or `apt-get install poppler-utils`. |
| marker (optional) | `dgz ingest` uses it to rebuild PDF layout, section structure and equations. | Install into its own environment, for example with `uv tool install marker-pdf`, so that `marker_single` is on your `PATH`. |

Without marker, `dgz ingest` reads the PDF's text layer with pypdfium2. That fallback is fast
and needs no model weights, but a text layer flattens mathematics and drops headings, leaving
page anchors with no section structure. With marker installed, ingest rebuilds the layout and,
given a Gemini key, re-reads the equations with a model. On the 83-page MECD v2.0 PDF in the
example, marker with its LLM pass took about 18 minutes on an Apple silicon laptop and found 157
sections, while the text layer took seconds and found none. Use marker for real digitisation
work and keep the pypdfium2 fallback for quick checks and CI. Because marker is GPL-3.0 and its model
weights carry their own licence terms, dgz does not install it automatically.

The extract stage needs a model key. Copy `.dgz.env.example` to `.dgz.env` and set
`GEMINI_API_KEY`, or set it in your shell. `docs/configuration.md` lists every setting, including
Azure AI Foundry as an alternative provider.

## gdn and the Guardian agent skills

dgz never writes to Guardian. Two companion projects handle the Guardian side of the work: gdn
and the Guardian agent skills.

gdn is a command line client for Guardian's REST API, with a command for each operation the
policy editor performs. Its documentation is at
https://github.com/gautamp8/guardian/tree/feat/gdn-cli/docs/gdn. You can install it on its own:

```bash
uv tool install "git+https://github.com/gautamp8/guardian@feat/gdn-cli#subdirectory=gdn"
```

Alternatively, install it as dgz's optional extra, which the `dgz guardian` stage needs:

```bash
uv sync --extra dev --extra guardian
```

Then log in to the Guardian instance you will work on:

- Self-hosted Guardian instances take a username: `gdn login --url https://guardian.example.org --username <user> --password -`
- Managed Guardian Service (MGS) and other hosted instances take an email, plus `--user-id` when that email belongs to more than one account.

gdn's authentication page covers both.

The Guardian agent skills, at
https://github.com/gautamp8/guardian/tree/feat/guardian-agent-skills/skills, guide a coding
agent through the design work that dgz checks: `guardian-methodology-analysis`,
`guardian-schema-builder`, `guardian-calculations`, `guardian-policy-builder`, `guardian-debug`
and `guardian-role-ux-verification`. Copy those skill directories into your agent's skills
directory. For Claude Code that is `~/.claude/skills/`, or `.claude/skills/` inside a project.

This repository adds two skills of its own in `skills/`: `dgz`, for driving the pipeline, and
`methodology-registry-parity`, for checking a policy against a registry's document template.

## Try the example first

Before starting on a new methodology, follow `examples/README.md` to run the offline stages on
Gold Standard's MECD v2.0. It takes a few minutes and shows what each stage reports.

## Digitising a new methodology

Follow the pipeline stages below in order. `docs/pipeline.md` is the reference for each stage
and gate.

### 1. Create the package and ingest the documents

```bash
uv run dgz init my-method --pdf ~/Downloads/methodology.pdf \
    --tool ~/Downloads/tool-01.pdf --artifact ~/Downloads/calculation-workbook.xlsx
uv run dgz ingest my-method
```

`init` creates `packages/my-method/` and copies the documents into `source/`. `ingest` parses
them and writes the tools and modules cited by the methodology to `parsed/tools.json`, marking
any you have not supplied as outstanding. Fetch each outstanding tool, copy it into `source/`
and run `dgz ingest my-method` again. Documents already parsed are reused.

If the standard publishes a calculation workbook, supply it. Its worked cases become the
fixtures with `_expected` values that make the parity gate a three-way check.

### 2. Extract the registry

```bash
uv run dgz extract my-method --limit 2      # a quick look at two slices
uv run dgz extract my-method
```

Extraction writes the methodology's equations, parameters, applicability conditions and
switches to `registry/`, each with a quoted snippet and a page. Review the extracted `registry/`
against the PDF. When an equation looks ambiguous in the extracted text, render that page and
inspect it before deciding anything:

```bash
uv run dgz render my-method --equation 4
```

Model responses are cached, so running extract again costs nothing and produces the same
`registry/`. Pass `--refresh` to ask the model again.

### 3. Check coverage and review the gaps

```bash
uv run dgz coverage my-method
```

Without calling a model, the coverage stage finds every numbered equation, parameter and
condition in the methodology and checks whether each reached `registry/`. Each miss becomes an
entry in `reports/gaps.json`, alongside the gaps raised during extraction.

This is the first human decision. Someone who knows the methodology reviews each open gap and
either fixes its cause (a better parse, a re-run or a correction) or decides it does not matter
for the policy. Record each decision on the gap entry in `reports/gaps.json`:

```json
{
  "id": "GAP-007",
  "status": "accepted",
  "resolved_by": "your name",
  "resolved_at": "2026-12-04",
  "resolution": "Informative example in an annex. No calculation depends on it."
}
```

Set `status` to `open`, `resolved` or `accepted`. Later runs preserve these fields. Resolving a
gap does not change the coverage percentages, which measure `registry/` itself, but the number
of open gaps appears in the run summary and in the handoff.

### 4. Write the reference calculation

The calc stage runs `calc/engine.py`, a Python module that you write. Implement a
`calculate(document)` function that takes a document in the shape the policy's calculation
block receives and returns it with the results filled in. Base the code on `registry/` and the
methodology text, with equation numbers in the comments. The `guardian-methodology-analysis`
skill helps lay out the calculation, and `examples/mecd-v2.0/calc/engine.py` is a complete
example.

Put test cases in `fixtures/`, using one JSON file per case. For cases taken from the
standard's calculation workbook, place the standard's results under `_expected`. For synthetic
cases, state that in `_label`.

```bash
uv run dgz calc my-method
```

### 5. Check parity with the policy's calculation block

Write the policy's calculation block in `policy/blocks/pp_er_calcs.js` (the
`guardian-calculations` skill covers Guardian's customLogicBlock conventions), then run:

```bash
uv run dgz parity my-method
```

The parity stage runs every fixture through the Python engine and the JavaScript block, then
compares their result fields against each other and the standard's expected values. It passes
only when all three agree on every fixture. Any disagreement names the fields and both values.

Once the policy exists in Guardian, the calculation block that matters is the one inside the
exported bundle, not your local draft. Step 7 replaces the local copy with it.

### 6. Generate the schemas and sign them off

```bash
uv run dgz schemas my-method
```

The schemas stage writes three draft Guardian import workbooks to `schemas/`: project design,
monitoring report and emission reduction. Signing them off is the second human decision. Review
field names, types, units, required fields and conditional visibility, and compare them against
the registry's own document template where the methodology submits to one. The
`methodology-registry-parity` skill in this repository describes that check, and the
`guardian-schema-builder` skill covers schema design.

### 7. Hand off to Guardian through gdn

Create the policy with gdn, then use `dgz guardian` to probe the instance and, when passed
`--import-schemas`, import the signed-off workbooks into the policy's topic:

```bash
gdn policy create --name "My Method" --description "..."
uv run dgz guardian my-method                                  # read-only probe
uv run dgz guardian my-method --import-schemas --policy <policy-id>
```

Build the workflow using the `guardian-policy-builder` skill and the gdn commands listed for
each step in `reports/guardian.json`. You can run a dry run from the shell with
`gdn policy dry-run`, `gdn user create`, `gdn block send` and `gdn policy artifacts`. Once the
policy works, export it as a bundle, sync that bundle into the package (replacing your local
calculation block) and re-run parity against the exported bundle:

```bash
gdn policy export <policy-id> --out my-method.policy
uv run dgz sync my-method --bundle my-method.policy
uv run dgz parity my-method
```

### 8. Lint the bundle

```bash
uv run dgz run my-method --only lint --bundle my-method.policy
```

The lint stage fails on any critical finding. `docs/lint-rules.md` explains each rule and how
to fix what it reports. Pass `--reference` with published bundles of related methodologies to
see their findings alongside yours. For a policy that submits to a registry, also run `dgz hub`
as the `methodology-registry-parity` skill describes, and run
`gdn policy visibility <policy-id>` to inspect every documents grid as every role.

### 9. Final review

```bash
uv run dgz run my-method --skip guardian --bundle my-method.policy
uv run dgz report my-method
```

`reports/run.json` holds every gate's result and the run's totals, and `reports/handoff.json`
holds what a project developer receives. Before publishing the policy, check that:

- every gate passes,
- no gap is open, and each accepted gap gives a reason,
- parity includes fixtures with the standard's own `_expected` values,
- the schema sign-off is recorded,
- the live policy matches the bundle you reviewed (`gdn policy fingerprint <policy-id> --bundle my-method.policy` exits 0).
