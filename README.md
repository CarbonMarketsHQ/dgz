# dgz

dgz is a methodology digitisation engine for [Hedera Guardian](https://github.com/hashgraph/guardian).
It takes a methodology PDF and produces tested Guardian policy artefacts:

- a registry of the methodology's equations, parameters and applicability conditions, each tied to
  the page it came from
- a coverage report and a gap register listing what still needs a human decision
- a reference calculation checked against the policy's own calculation block
- Guardian schema import workbooks
- a defect scan of the policy bundle

Every stage except handoff ends with a gate. A run stops at the first gate that fails, so no
stage builds on output that has not been checked.

dgz does not publish anything to Guardian. It works alongside
[gdn](https://github.com/gautamp8/guardian/tree/feat/gdn-cli/docs/gdn), a command-line client
for Guardian's REST API, and the
[Guardian agent skills](https://github.com/gautamp8/guardian/tree/feat/guardian-agent-skills/skills),
which guide a coding agent through schema and policy work. dgz checks the work at each step,
gdn sends it to a Guardian instance, and the skills help with the design in between.

## Pipeline

`dgz run <package>` runs the stages below in order. [docs/pipeline.md](docs/pipeline.md)
describes each stage, its gate and its outputs.

| Stage | Command | Output or action | Gate | Needs |
|---|---|---|---|---|
| S0 ingest | `dgz ingest` | `parsed/`: page-anchored text and the tools the methodology cites | G0-PARSE | nothing beyond dgz (marker is optional) |
| S1 extract | `dgz extract` | `registry/`: equations, parameters, conditions and switches, each with its page | G1-PROVENANCE | a model API key |
| S2 coverage | `dgz coverage` | `reports/coverage.json` and the gap register `reports/gaps.json` | G2-COVERAGE | the registry |
| S3 calc | `dgz calc` | runs `calc/engine.py` on every fixture | G3-CALC | a reference engine and fixtures |
| S4 parity | `dgz parity` | `reports/parity.json` | G4-PARITY | Node.js and the policy's calculation block |
| S5 schemas | `dgz schemas` | `schemas/`: three Guardian import workbooks | G5-SCHEMA | the registry |
| S6 guardian | `dgz guardian` | `reports/guardian.json` | G6-GUARDIAN | gdn and a Guardian URL |
| S9 lint | `dgz lint` | `reports/lint.json` | G9-LINT | a policy bundle |
| S10 handoff | `dgz handoff` | `reports/handoff.json` | none | the schemas |

Two points in the pipeline require human decisions, which dgz records rather than making itself.
First, after coverage, someone who knows the methodology resolves or accepts each gap in the gap
register. Second, the schemas need sign-off before they go into Guardian.

## Install

dgz needs Python 3.8 or later. To install from a local clone with
[uv](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/CarbonMarketsHQ/dgz
cd dgz
uv sync --extra dev
uv run dgz --version
```

To install the command without cloning the repository:

```bash
uv tool install git+https://github.com/CarbonMarketsHQ/dgz
```

Only the Guardian stage needs gdn, and every other stage runs without it. Install gdn as an
optional extra with `uv sync --extra guardian` in a clone, or with
`pip install 'dgz[guardian] @ git+https://github.com/CarbonMarketsHQ/dgz'`.

Some stages call tools outside Python:

| Tool | Used by | Required |
|---|---|---|
| [Node.js](https://nodejs.org/) | `dgz parity`, `dgz hub` | Yes, for those commands. CI runs Node 22. |
| `pdftoppm`, from [poppler](https://poppler.freedesktop.org/) | `dgz render` | Yes, for that command. |
| `marker_single`, from [marker](https://github.com/datalab-to/marker) | `dgz ingest` | No. Without it, `dgz ingest` reads the PDF's text layer with pypdfium2. |

marker is licensed under GPL-3.0 and downloads model weights with their own terms, so dgz does
not bundle or install it. [docs/getting-started.md](docs/getting-started.md) explains when it is
worth installing.

## Configure

Only the extract stage (`dgz extract`) calls a model. It uses Gemini by default and reads the API
key from `GEMINI_API_KEY`, either in the environment or in a `.dgz.env` file in the working
directory. Azure AI Foundry is the other supported provider. Copy `.dgz.env.example` to `.dgz.env`
to start. [docs/configuration.md](docs/configuration.md) lists every setting.

## Quickstart

The example package uses Gold Standard's Metered & Measured Energy Cooking Devices (MECD)
methodology, version 2.0. The repository does not include the methodology PDF or the published
policy. Instead, `dgz fetch` downloads both and checks each against a pinned SHA-256. These
commands do not need a model API key or a Guardian account:

```bash
uv run dgz fetch examples/mecd-v2.0
uv run dgz ingest examples/mecd-v2.0
uv run dgz sync examples/mecd-v2.0 --bundle examples/mecd-v2.0/bundle/MECD-v2.0.policy
uv run dgz calc examples/mecd-v2.0
uv run dgz parity examples/mecd-v2.0
uv run dgz lint examples/mecd-v2.0/bundle/MECD-v2.0.policy
```

`parity` runs two synthetic fixtures through both the Python reference engine and the calculation
block of the published MECD v2.0 policy, and the two agree. `lint` reports findings against the
published policy for a reviewer to work through next. If marker is installed, `ingest` uses it
and takes much longer on this 83-page PDF. Prefix the command with `DGZ_PARSER=pypdfium2` for a
quick run. [examples/README.md](examples/README.md) describes the example and the stages that
need a model API key.

## Documentation

- [Getting started](docs/getting-started.md): installation, gdn and the agent skills, and walking
  through a new methodology from PDF to final review.
- [Pipeline](docs/pipeline.md): stages, gates, package layout, outputs and exit codes.
- [Configuration](docs/configuration.md): every setting and where dgz reads it.
- [Lint rules](docs/lint-rules.md): the 50 rules, generated from `dgz/rules.yaml`.
- [skills/dgz](skills/dgz/SKILL.md): agent skill for driving dgz.
- [skills/methodology-registry-parity](skills/methodology-registry-parity/SKILL.md): agent skill
  for checking a policy against a registry's template.

## Related work

Hashgraph's [Hedera Guardian AI Toolkit](https://github.com/hashgraph/guardian/tree/main/hedera-guardian-ai-toolkit)
(MIT) ingests methodology PDF and DOCX files into a Qdrant vector database and exposes semantic
search and Guardian schema building to AI clients through an MCP server. The two tools complement
each other. The toolkit helps an expert search methodology documents and draft Guardian schemas.
dgz adds page-anchored extraction with a provenance gate, stage gates that stop a run on unchecked
output, parity checks between a reference calculation and the policy's calculation block, and a
linter for policy bundles.

## Licence

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
