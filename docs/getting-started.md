# Getting started

Digitising a methodology uses dgz, gdn and a set of agent skills. dgz drives the pipeline and
checks the outputs, gdn (a command-line client for Guardian's REST API) performs the writes to
Guardian, and the Guardian agent skills guide a coding agent through the design work.

This guide covers installation, the manual equivalents of what `dgz setup` does, and the sequence
of stages for taking a new methodology to a reviewed policy, including the two points where a
person has to make a decision: reviewing coverage gaps and signing off the generated schemas.

## Install

You need Python 3.8 or later and [uv](https://docs.astral.sh/uv/). Install the `dgz` command with
every optional feature, then run `dgz setup`:

```bash
uv tool install "dgz[all] @ git+https://github.com/CarbonMarketsHQ/dgz"
dgz setup
```

If you use pipx instead of uv, run
`pipx install --include-deps "dgz[all] @ git+https://github.com/CarbonMarketsHQ/dgz"`. That also
puts the `gdn` command from the `all` extra on your `PATH`. `uv tool install` does not, which is
why `dgz setup` installs gdn as its own tool.

`dgz setup` walks through five steps:

1. If `gdn` is not on your `PATH`, it installs gdn with `uv tool install gdn`, or with
   `pipx install gdn` when uv is missing. Until gdn is published on PyPI, it installs gdn from
   git instead. That first install clones the Guardian repository and can take several minutes.
2. It runs `gdn login`, which logs in to Managed Guardian Service (MGS) and prompts for your email
   and password. Pass `--url` to log in to a self-hosted Guardian instead. If `gdn whoami`
   already succeeds, this step is skipped.
3. It installs the Guardian agent skills with `gdn skills install` and dgz's own skills with
   `dgz skills install`.
4. If you ask for it, it runs `gdn source fetch` to give agents Guardian's documentation and
   source.
5. It finishes by running `dgz doctor`.

An agent or a script can run `dgz setup` without prompts. Pass `--yes` to accept the default
answer to every question, and `--skip-gdn`, `--skip-login`, `--skip-skills` or `--skip-source`
to leave a step out. Pass `--source` or `--source-full` to request the source fetch. `--agent`,
`--global`, `--dest` and `--force` are passed to both skills installs. Logging in always needs a
person at a terminal, because setup never takes a password as a flag value.

### Additional tools and model key

Install these tools as well:

| Tool | Why | How |
|---|---|---|
| Node.js | `dgz parity` runs the policy's calculation block under Node, and `dgz hub` runs the policy's transformation. | Install from https://nodejs.org/ or your package manager. CI uses Node 22. |
| poppler | `dgz render` renders methodology pages with `pdftoppm`. | Run `brew install poppler` or `apt-get install poppler-utils`. |
| marker (optional) | `dgz ingest` uses it to rebuild PDF layout, section structure and equations. | Install into its own environment, for example with `uv tool install marker-pdf`, so that `marker_single` is on your `PATH`. |

Use marker for real digitisation work, and keep the pypdfium2 fallback for quick checks and CI.
dgz does not install marker automatically because marker is GPL-3.0 and its model weights carry
their own licence terms. Without marker, `dgz ingest` reads only the PDF's text layer with
pypdfium2, which is fast and needs no model weights but flattens mathematics and drops headings,
leaving page anchors with no section structure. With marker installed, `dgz ingest` rebuilds the
layout and, given a Gemini key, re-reads the equations with a model. On the 83-page MECD v2.0 PDF
in the example, marker with its LLM pass took about 18 minutes on an Apple silicon laptop and
found 157 sections, whereas the text layer took seconds and found none.

The extract stage needs a model key. Set `GEMINI_API_KEY` in your shell, or in a `.dgz.env` file
in the directory you run dgz from. `.dgz.env.example` in the repository lists every setting, and
`docs/configuration.md` explains each one, including Azure AI Foundry as an alternative provider.

### Check your setup

Run `dgz doctor` at any time to check your machine. It prints a JSON report on stdout and a
summary on stderr, names the fix for anything missing, and installs nothing.

| Check | Required | Why |
|---|---|---|
| gdn command | Yes | `gdn` 0.3.0 or later must be on your `PATH`. |
| gdn library | Yes | The Guardian stage imports gdn from dgz's own environment. |
| Guardian session | Yes | Checks that `gdn whoami` succeeds. |
| model key | Yes | The extract stage calls a model. dgz reports which setting names are set, never their values. |
| node | Yes | The parity stage runs the policy's calculation block under Node.js. |
| marker | No | Improves PDF parsing in ingest, which otherwise falls back to the text layer. |
| pdftoppm | No | Needed only by `dgz render`. |
| git | No | Needed to install gdn from git and to run `gdn source fetch`. |

`dgz doctor` exits 0 when every required check passes and 1 otherwise.

### Running from a clone

To run the example in `examples/`, or to work on dgz itself, clone the repository and run each
command as `uv run dgz` from the clone. The rest of this guide assumes the tool install above.

```bash
git clone https://github.com/CarbonMarketsHQ/dgz
cd dgz
uv sync --extra dev --extra all
uv run dgz --version
```

## gdn and the agent skills

dgz never writes to Guardian. gdn does that work through Guardian's REST API, with a command for
each operation the policy editor performs. Its documentation is at
https://github.com/gautamp8/guardian/tree/feat/gdn-cli/docs/gdn. If you already ran `dgz setup`,
you can skip this section. Use the commands below when you need to run a step on its own.

### Install gdn

You need gdn 0.3.0 or later. Install it from PyPI:

```bash
uv tool install gdn        # or: pipx install gdn
```

Until gdn is published on PyPI, install it from git with
`uv tool install "git+https://github.com/gautamp8/guardian@feat/guardian-agent-skills#subdirectory=gdn"`.

gdn also has its own optional `gdn setup` command, which runs the login, the Guardian skills
install and the source fetch in one guided step.

### Log in to Guardian

`gdn login` logs in to MGS by default and prompts for your email and password. For a self-hosted
Guardian, pass its URL:

```bash
gdn login
gdn login --url https://guardian.example.org
```

The `dgz guardian` stage reuses the login that gdn stores. The gdn documentation covers the
other login options.

### Install the agent skills

The Guardian agent skills guide a coding agent through the design work that dgz checks:
`guardian-methodology-analysis`, `guardian-schema-builder`, `guardian-calculations`,
`guardian-policy-builder`, `guardian-debug` and `guardian-role-ux-verification`. dgz ships two
skills of its own: `dgz`, for driving the pipeline, and `methodology-registry-parity`, for
checking a policy against a registry's document template. Install both sets:

```bash
gdn skills install
dgz skills install
```

Both commands accept the same flags: `--agent claude-code|codex|agents`, `--global`, `--dest DIR`
and `--force`.

- By default, `dgz skills install` targets Claude Code at project scope, installing into
  `.claude/skills/` in the current directory (or `~/.claude/skills/` with `--global`).
- `--agent codex` and `--agent agents` both install into `.agents/skills/` (or
  `~/.agents/skills/` with `--global`), which is where Codex reads skills.
- For any other agent, pass its skills directory with `--dest`.

`dgz skills install` prints where each skill went and leaves any skill you have edited in place
unless you pass `--force`. Run `dgz skills list` to see dgz's skills.

### Guardian documentation and source for agents

An agent that needs Guardian's documentation or source code can fetch them through gdn:

- `gdn source fetch` downloads a sparse copy with the documentation, the block sources and the
  API specification.
- `gdn source fetch --full` downloads the whole repository.
- `gdn source path` prints where the copy is.

## Try the example first

Before starting on a new methodology, clone the repository (if you have not already) and follow
`examples/README.md` to run the offline stages on Gold Standard's MECD v2.0. It takes a few
minutes and shows what each stage reports.

## Digitising a new methodology

Follow the pipeline stages below in order. `docs/pipeline.md` is the reference for each stage
and gate.

### 1. Create the package and ingest the documents

```bash
dgz init my-method --pdf ~/Downloads/methodology.pdf \
    --tool ~/Downloads/tool-01.pdf --artifact ~/Downloads/calculation-workbook.xlsx
dgz ingest my-method
```

`dgz init` creates a package at `packages/my-method/` and copies the supplied documents into its
`source/` directory. `dgz ingest` parses them and writes the tools and modules cited by the
methodology to `parsed/tools.json`, marking any you have not supplied as outstanding. Fetch each
outstanding tool, copy it into `source/` and run `dgz ingest my-method` again. Documents already
parsed are reused.

If the standard publishes a calculation workbook, supply it with `--artifact`. Its worked cases
become the test fixtures with `_expected` values, making the parity gate a three-way check that
compares your Python calculation, the policy's JavaScript block and the standard's expected
values.

### 2. Extract the registry

```bash
dgz extract my-method --limit 2      # a quick look at two slices
dgz extract my-method
```

Extraction writes the methodology's equations, parameters, applicability conditions and
switches into the package's `registry/` directory, each with a quoted snippet and a page.
Review `registry/` against the PDF. When an equation looks ambiguous in the extracted text,
render that page and inspect it before making a decision:

```bash
dgz render my-method --equation 4
```

Model responses are cached, so running `dgz extract` again costs nothing and produces the same
`registry/`. Pass `--refresh` to ask the model again.

### 3. Check coverage and review the gaps

```bash
dgz coverage my-method
```

Without calling a model, the coverage stage finds every numbered equation, parameter and
condition in the methodology and checks whether each appears in `registry/`. Each miss becomes an
entry in `reports/gaps.json`, alongside the gaps raised during extraction.

Reviewing these gaps is the first human decision. Someone who knows the methodology inspects
each open gap and either fixes its cause (a better parse, a re-run or a correction) or decides
it does not matter for the policy. Record each decision on the gap entry in `reports/gaps.json`:

```json
{
  "id": "GAP-007",
  "status": "accepted",
  "resolved_by": "your name",
  "resolved_at": "2026-12-04",
  "resolution": "Informative example in an annex. No calculation depends on it."
}
```

Set `status` to `resolved` when you fix the cause, `accepted` when the gap does not matter for
the policy, or leave it `open`. Later runs preserve these fields. Resolving a gap does not
change the coverage percentages, which measure `registry/` itself, but the number of open gaps
appears in the run summary and in the handoff.

### 4. Write the reference calculation

The calc stage runs `calc/engine.py`, a Python module you write to serve as the reference
calculation. Implement a `calculate(document)` function that takes a document in the shape the
policy's calculation block receives and returns it with the results filled in. Base the code on
`registry/` and the methodology text, with equation numbers in the comments. The
`guardian-methodology-analysis` skill helps lay out the calculation, and
`examples/mecd-v2.0/calc/engine.py` is a complete example.

Put test cases in `fixtures/`, using one JSON file per case. For cases taken from the
standard's calculation workbook, place the standard's results under `_expected`. For synthetic
cases, mark them as synthetic in `_label`. Then run the calculation against the fixtures:

```bash
dgz calc my-method
```

### 5. Check parity with the policy's calculation block

Write the policy's calculation block in `policy/blocks/pp_er_calcs.js` (the
`guardian-calculations` skill covers Guardian's customLogicBlock conventions), then run:

```bash
dgz parity my-method
```

The parity stage runs every fixture through both the Python engine and the JavaScript block,
then compares their result fields against each other and against the standard's expected values.
It passes only when all three agree on every fixture. If any fixture disagrees, the output names
the differing fields and both values.

Once the policy exists in Guardian, the calculation block that matters is the one inside the
exported policy bundle, not your local draft. Step 7 replaces the local copy with the exported
one.

### 6. Generate the schemas and sign them off

```bash
dgz schemas my-method
```

The schemas stage writes three draft Guardian import workbooks to `schemas/`: project design,
monitoring report and emission reduction. Signing them off is the second human decision. Review
field names, types, units, required fields and conditional visibility. Where the methodology
submits to a registry, also compare the drafts against that registry's document template. The
`methodology-registry-parity` skill in this repository describes that comparison, and the
`guardian-schema-builder` skill covers schema design.

### 7. Hand off to Guardian through gdn

Create the policy with gdn, run `dgz guardian` to probe the Guardian instance, and then pass
`--import-schemas` to import the signed-off workbooks into the policy's topic:

```bash
gdn policy create --name "My Method" --description "..."
dgz guardian my-method                                  # read-only probe
dgz guardian my-method --import-schemas --policy <policy-id>
```

Build the policy workflow using the `guardian-policy-builder` skill and the gdn commands listed
for each step in `reports/guardian.json`. You can test the workflow in a dry run from the shell
with `gdn policy dry-run`, `gdn user create`, `gdn block send` and `gdn policy artifacts`. Once
the policy works, export it as a bundle, sync that bundle into the package (which replaces your
local calculation block) and re-run parity against the exported bundle:

```bash
gdn policy export <policy-id> --out my-method.policy
dgz sync my-method --bundle my-method.policy
dgz parity my-method
```

### 8. Lint the bundle

```bash
dgz run my-method --only lint --bundle my-method.policy
```

The lint stage fails on any critical finding. `docs/lint-rules.md` explains each rule and how
to fix what it reports. Pass `--reference` with published bundles of related methodologies to
see their findings alongside yours.

Run `gdn policy visibility <policy-id>` to inspect every documents grid as every role. For a
policy that submits to a registry, also run `dgz hub` as the `methodology-registry-parity` skill
describes.

### 9. Final review

```bash
dgz run my-method --skip guardian --bundle my-method.policy
dgz report my-method
```

`reports/run.json` holds every gate's result and the run's totals, and `reports/handoff.json`
holds what a project developer receives. Before publishing the policy, check that:

- every gate passes,
- no gap is open, and each accepted gap gives a reason,
- parity includes fixtures with the standard's own `_expected` values,
- the schema sign-off is recorded,
- the live policy matches the bundle you reviewed (`gdn policy fingerprint <policy-id> --bundle my-method.policy` exits 0).
