# Configuration

dgz reads settings from two places, in this order:

1. the process environment
2. an env file: the path in `DGZ_ENV_FILE` if set, or `.dgz.env` in the current working directory
   otherwise

The first non-empty value wins, so a non-empty variable in the process environment overrides the
env file. dgz reads no other location, so a run depends only on the shell and the directory it
was started in. Four variables are read from the process environment only, never from an env
file: `DGZ_ENV_FILE` itself, `DGZ_TEST_LIBRARY`, `NO_COLOR` and `FORCE_COLOR`.

To get started, copy `.dgz.env.example` in the repository to `.dgz.env` and fill in the settings
you need. `.dgz.env.example` lists the settings with empty values, and the repository's
`.gitignore` excludes `.dgz.env`.

An env file holds `KEY=value` lines. Blank lines and `#` comments are ignored, an `export `
prefix is accepted, and one pair of surrounding quotes is stripped. dgz never prints a value
it reads.

## Model

Only the extract stage calls the configured model, although ingest can also use the same Gemini
key for marker's LLM pass (see PDF parsing below). Gemini is the default provider, and Azure AI
Foundry is the alternative.

| Setting | Default | Meaning |
|---|---|---|
| `DGZ_PROVIDER` | `gemini` | Model provider: `gemini` or `azure`. `--provider` overrides it for one run. |
| `DGZ_MODEL` | none | Model checked before the provider's own setting (`GEMINI_MODEL` or `AZURE_AI_DEPLOYMENT`). `--model` overrides it. |
| `GEMINI_API_KEY` | none | Gemini API key. If unset, `GOOGLE_API_KEY` and `GOOGLE_GENERATIVE_AI_API_KEY` are read instead. |
| `GEMINI_MODEL` | `gemini-3.1-pro-preview` | Gemini model used when `DGZ_MODEL` is unset. |
| `GEMINI_ENDPOINT` | `https://generativelanguage.googleapis.com/v1beta` | Base URL for the Generative Language API. |
| `GEMINI_THINKING_LEVEL` | `low` | Thinking level requested from Gemini 3 models. |
| `AZURE_AI_ENDPOINT` | none | Azure AI Foundry resource URL. |
| `AZURE_AI_KEY` | none | Azure AI Foundry key. |
| `AZURE_AI_DEPLOYMENT` | none | Deployment name used when `DGZ_MODEL` is unset. |
| `AZURE_AI_API_VERSION` | `2025-01-01-preview` | API version sent to Azure. |
| `DGZ_SLICE_TOKENS` | `32000` | Output token budget for each extraction slice. Gemini 3 draws reasoning from the same budget, and a slice that exhausts it fails rather than returning a short answer. |
| `DGZ_CACHE_DIR` | `~/.cache/dgz/llm` | Directory where model responses are cached. |

The provider key travels in a request header, never in the URL, and is never written to an
artefact.

The cache in `DGZ_CACHE_DIR` is what makes extraction reproducible. Temperature 0 and a fixed
seed remove most of the variation between two runs, but not all of it, so a repeated run replays
cached responses instead of calling the model again. Run `dgz extract --refresh` to bypass the
cache and fetch fresh responses, or delete the cache directory to start with an empty cache.

## PDF parsing

| Setting | Default | Meaning |
|---|---|---|
| `DGZ_PARSER` | `auto` | PDF parser to use. `auto` uses marker when `marker_single` is on `PATH`, and pypdfium2 otherwise. `pypdfium2` always uses the text layer. `marker` requires marker and fails without it. |
| `DGZ_MARKER_LLM` | on when a Gemini key is set | Set to `0` to turn off marker's `--use_llm` pass. |
| `DGZ_MARKER_MODEL` | `gemini-3.1-flash-lite` | Model used by marker's LLM pass. |

marker's LLM pass re-reads inline equations and any blocks its layout model is unsure about,
which is where text extraction most often goes wrong in a methodology. To check which parser ran
and whether the LLM pass was on, inspect the parse record beside each document at
`parsed/<doc>/<doc>_parser.json`.

## Packages and bundles

| Setting | Default | Meaning |
|---|---|---|
| `DGZ_PACKAGES` | `./packages` | Root directory under which package names resolve. `--packages` overrides it. |
| `DGZ_CORPUS` | none | Directory of reference policy bundles that the lint stage reports alongside the candidate. `--corpus` overrides it. |
| `DGZ_HUB_BASE` | `https://projecthub-uat.verra.org/dpm-api` | Registry API base URL that `dgz hub` fetches templates from. `--base` overrides it. |
| `DGZ_TEST_LIBRARY` | unset | Set to `1` to run the tests that download bundles from the Guardian Methodology Library. Read from the process environment only. |

## Guardian

The Guardian stage uses gdn's configuration rather than its own. gdn stores profiles in
`~/.guardian/config.json` and tokens in `~/.guardian/credentials.json`, which `gdn login`
creates. `--guardian-url` points the Guardian stage at another instance for one run. For gdn's
own settings, including `GUARDIAN_URL` and `GUARDIAN_TOKEN`, see its documentation:
https://github.com/gautamp8/guardian/tree/feat/gdn-cli/docs/gdn.

## Output

Both settings are read from the process environment only.

| Setting | Meaning |
|---|---|
| `NO_COLOR` | Turns off coloured output. |
| `FORCE_COLOR` | Turns coloured output on when output is not a terminal. |
