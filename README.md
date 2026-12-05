# dgz

dgz is a methodology digitisation engine for [Hedera Guardian](https://github.com/hashgraph/guardian).
It takes a methodology PDF and produces tested Guardian policy artefacts:

- a registry of the methodology's equations, parameters and applicability conditions, each tied to
  the page it came from
- a coverage report and a gap register listing what still needs a human decision
- a reference calculation checked against the policy's own calculation block
- Guardian schema import workbooks
- a defect scan of the policy bundle

dgz runs as a staged pipeline. Every stage except the final handoff ends with a gate, and a run
stops at the first gate that fails so no stage builds on unchecked output.

dgz does not publish anything to Guardian itself. It works alongside
[gdn](https://github.com/gautamp8/guardian/tree/feat/gdn-cli/docs/gdn), a command-line client
for Guardian's REST API, and the
[Guardian agent skills](https://github.com/gautamp8/guardian/tree/feat/guardian-agent-skills/skills),
which guide a coding agent through schema and policy design. dgz checks the artefacts at each step,
and gdn sends them to a Guardian instance.

## Pipeline

`dgz run <package>` runs the stages below in order. Each stage also has its own command. See
[docs/pipeline.md](docs/pipeline.md) for full details on every stage, its gate and its outputs.

| Stage | Command | Output or action | Gate | Needs |
|---|---|---|---|---|
| S0 ingest | `dgz ingest` | `parsed/`: page-anchored text and the tools the methodology cites | G0-PARSE | Nothing beyond dgz (marker is an optional PDF parser) |
| S1 extract | `dgz extract` | `registry/`: equations, parameters, conditions and switches, each with its page | G1-PROVENANCE | A model API key |
| S2 coverage | `dgz coverage` | `reports/coverage.json` and `reports/gaps.json`: coverage report and gap register | G2-COVERAGE | The registry |
| S3 calc | `dgz calc` | Runs `calc/engine.py` on every fixture | G3-CALC | A reference engine and fixtures |
| S4 parity | `dgz parity` | `reports/parity.json`: comparison of the reference calculation and the policy's calculation block | G4-PARITY | Node.js and the policy's calculation block |
| S5 schemas | `dgz schemas` | `schemas/`: three Guardian import workbooks | G5-SCHEMA | The registry |
| S6 guardian | `dgz guardian` | `reports/guardian.json` | G6-GUARDIAN | gdn and a Guardian URL |
| S9 lint | `dgz lint` | `reports/lint.json`: defect scan of the policy bundle | G9-LINT | A policy bundle |
| S10 handoff | `dgz handoff` | `reports/handoff.json` | None | The schemas |

Two points in the pipeline require human decisions, which dgz records rather than making itself.
First, after the coverage stage, someone who knows the methodology resolves or accepts each gap in
the gap register. Second, the schemas need sign-off before they go into Guardian.

## Install

dgz needs Python 3.8 or later and [uv](https://docs.astral.sh/uv/). Install the `dgz` command
with every optional feature, then run `dgz setup`:

```bash
uv tool install "dgz[all] @ git+https://github.com/CarbonMarketsHQ/dgz"
dgz setup
```

`dgz setup` installs the `gdn` command, logs you in to Guardian with `gdn login`, installs the
Guardian agent skills and dgz's own skills, and finishes by running `dgz doctor`. `dgz doctor`
checks gdn, the Guardian login, the model API key and the external tools, and names the fix for
anything missing. Only the Guardian stage needs gdn. Every other stage runs without it. See
[docs/getting-started.md](docs/getting-started.md) for each setup step and the flags for running
setup without prompts.

With pipx, `pipx install --include-deps "dgz[all] @ git+https://github.com/CarbonMarketsHQ/dgz"`
installs `dgz` and also puts the `gdn` command on your `PATH`.

To run the example below, or to work on dgz, clone the repository instead:

```bash
git clone https://github.com/CarbonMarketsHQ/dgz
cd dgz
uv sync --extra dev
uv run dgz --version
```

In a cloned repository, add `--extra all` to the `uv sync` command to include gdn.

Some commands call tools outside Python:

| Tool | Used by | Required |
|---|---|---|
| [Node.js](https://nodejs.org/) | `dgz parity`, `dgz hub` | Yes, for those commands. CI runs Node 22. |
| `pdftoppm`, from [poppler](https://poppler.freedesktop.org/) | `dgz render` | Yes, for that command. |
| `marker_single`, from [marker](https://github.com/datalab-to/marker) | `dgz ingest` | No. Without it, `dgz ingest` reads the PDF's text layer with pypdfium2. |

marker is licensed under GPL-3.0 and downloads model weights with their own terms, so dgz does
not bundle or install it. [docs/getting-started.md](docs/getting-started.md) explains when marker
is worth installing.

## Configure

Only the extract stage (`dgz extract`) calls a model. It uses Gemini by default and also supports
Azure AI Foundry. For Gemini, dgz reads `GEMINI_API_KEY` from the environment or from a `.dgz.env`
file in the working directory. Copy `.dgz.env.example` to `.dgz.env` to get started, and see
[docs/configuration.md](docs/configuration.md) for every setting.

## Quickstart

The example package uses Gold Standard's Metered & Measured Energy Cooking Devices (MECD)
methodology, version 2.0. The repository does not include the methodology PDF or the published
policy, so `dgz fetch` downloads both and checks each against a pinned SHA-256 hash. These commands
run from a cloned repository and do not need a model API key or a Guardian account:

```bash
uv run dgz fetch examples/mecd-v2.0
uv run dgz ingest examples/mecd-v2.0
uv run dgz sync examples/mecd-v2.0 --bundle examples/mecd-v2.0/bundle/MECD-v2.0.policy
uv run dgz calc examples/mecd-v2.0
uv run dgz parity examples/mecd-v2.0
uv run dgz lint examples/mecd-v2.0/bundle/MECD-v2.0.policy
```

If marker is installed, `ingest` uses it and takes much longer on this 83-page PDF. For a quicker
run, prefix the `ingest` command with `DGZ_PARSER=pypdfium2`.

`parity` runs two synthetic fixtures through both the Python reference engine and the calculation
block of the published MECD v2.0 policy, and their outputs agree. `lint` reports findings against
the published policy for a reviewer to work through. [examples/README.md](examples/README.md)
describes the example and the stages that need a model API key.

## Documentation

- [Getting started](docs/getting-started.md): installing dgz, setting up gdn and the agent skills,
  and taking a new methodology from PDF to final review.
- [Pipeline](docs/pipeline.md): stages, gates, package layout, outputs and exit codes.
- [Configuration](docs/configuration.md): every setting and where dgz reads it.
- [Lint rules](docs/lint-rules.md): the 50 rules, generated from `dgz/rules.yaml`.

Two agent skills ship inside the dgz package, and `dgz skills install` copies them to where your
coding agent reads skills:

- [skills/dgz](skills/dgz/SKILL.md): running dgz.
- [skills/methodology-registry-parity](skills/methodology-registry-parity/SKILL.md): checking a
  policy against a registry's template.

## Related work

Hashgraph's [Hedera Guardian AI Toolkit](https://github.com/hashgraph/guardian/tree/main/hedera-guardian-ai-toolkit)
(MIT) ingests methodology PDF and DOCX files into a Qdrant vector database and exposes semantic
search and Guardian schema building to AI clients through an MCP server. The two tools complement
each other. Where the toolkit helps an expert search methodology documents and draft Guardian
schemas, dgz adds page-anchored extraction with a provenance gate, stage gates that stop a run on
unchecked output, parity checks between a reference calculation and the policy's calculation block,
and a linter for policy bundles.

## Licence

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
