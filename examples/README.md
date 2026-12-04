# Examples

This directory contains two examples: `mecd-v2.0`, a package for running the `dgz` stages, and
`library`, a set of pinned bundles used for linting, baselines and integration tests.

## mecd-v2.0

`mecd-v2.0` is a package for Gold Standard's Metered & Measured Energy Cooking Devices (MECD)
methodology, version 2.0 (GS4GG PAA M400-09, published 5 May 2026). It pairs that methodology
with the MECD v2.0 policy from the Guardian Methodology Library as its policy bundle.

| Path | Contents |
|---|---|
| `sources.yaml` | Publication locations and SHA-256 hashes for the methodology PDF and the policy bundle. |
| `calc/engine.py` | Reference calculation in Python, with equation numbers from the published PDF. |
| `fixtures/synthetic-*.json` | Two synthetic test cases for metered electric cookstoves: Method 1 (Water Boiling Test) and Method 2 (Controlled Cooking Test). |

Neither the methodology PDF nor the policy bundle is stored in this repository. Running
`dgz fetch` downloads both files from their publishers into `source/` and `bundle/` and refuses
any file whose hash differs from the SHA-256 pinned in `sources.yaml`.

The two fixtures do not describe a real project. Every value is invented to exercise the
calculation, and each fixture states this in its `_label` and `_synthetic` fields. Because neither
fixture includes `_expected` values, running `parity` on this example performs a two-way check
between the Python engine and the policy's JavaScript block.

### Stages without a model key or Guardian account

```bash
uv run dgz fetch examples/mecd-v2.0
uv run dgz ingest examples/mecd-v2.0
uv run dgz sync examples/mecd-v2.0 --bundle examples/mecd-v2.0/bundle/MECD-v2.0.policy
uv run dgz calc examples/mecd-v2.0
uv run dgz parity examples/mecd-v2.0
uv run dgz lint examples/mecd-v2.0/bundle/MECD-v2.0.policy
uv run dgz render examples/mecd-v2.0 --page 28
```

In this sequence, `calc` runs both fixtures through the Python engine. Next, `parity` runs them
through the engine and the published policy's `pp_er_calcs` block, where the two agree on `be_y`,
`ae_y`, `le_y` and `er_y`. Running `lint` on the published bundle reports 21 findings, one of them
critical. Each rule is explained in `docs/lint-rules.md`.

The `render` command needs `pdftoppm` and writes page 28 of the methodology to
`rendered/page-28.png`. To render by equation number with `--equation`, run `extract` first,
because the equation's page comes from `registry/equations.yaml`.

### Stages that need a model key

`dgz extract` calls the model and writes `registry/`. The `coverage`, `schemas` and `handoff`
stages read from `registry/`, so they run after `extract`:

```bash
uv run dgz extract examples/mecd-v2.0
uv run dgz coverage examples/mecd-v2.0
uv run dgz schemas examples/mecd-v2.0
uv run dgz handoff examples/mecd-v2.0
```

You can also run the whole pipeline except the Guardian stage in one command:

```bash
uv run dgz run examples/mecd-v2.0 --skip guardian \
    --bundle examples/mecd-v2.0/bundle/MECD-v2.0.policy
```

This run stops at the lint gate because the published bundle has a critical finding. Pass
`--continue-on-fail` to continue past the lint gate and run the `handoff` stage.

All files written by the `mecd-v2.0` stages are listed in `examples/mecd-v2.0/.gitignore`, so
running any of these stages leaves the working tree clean.

## library

`library/sources.yaml` pins three published bundles from the Guardian Methodology Library:
MECD v2.0, VM0047 v1.1 (from the DLT Earth bounty programme), and the Verra ARR policy for VM0047
(from the library's Verra folder). Download them with `uv run dgz fetch examples/library`.

Once fetched, these bundles are used in three ways:

- As reference bundles for the lint stage (`dgz run <package> --only lint --reference <bundle>`).
- As baselines for `dgz practices --baseline`.
- As inputs to the integration tests, which run with `DGZ_TEST_LIBRARY=1 uv run pytest -m library`.
