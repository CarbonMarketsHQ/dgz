# Contributing

Issues and pull requests are welcome. For a change larger than a fix, open an issue first to
agree on the approach before writing the change.

## Development setup

Clone the repository, sync the development environment and run the tests and checks:

```bash
git clone https://github.com/CarbonMarketsHQ/dgz
cd dgz
uv sync --extra dev
uv run pytest
uv run ruff check .
```

The default test run (`uv run pytest`) requires no network access, no model key and no Guardian
instance. The parity tests require Node.js on `PATH` and are skipped if it is missing. The
integration tests download published bundles from the Guardian Methodology Library and run only
when explicitly requested:

```bash
DGZ_TEST_LIBRARY=1 uv run pytest -m library
```

dgz supports Python 3.8 and later, and CI runs the tests on every version from 3.8 to 3.14.
Use only syntax and standard library features available in Python 3.8.

## Pull requests

- Add or update tests for every change in behaviour.
- Keep `uv run pytest` and `uv run ruff check .` passing.
- Test data must be synthetic or public. Never commit a methodology PDF, a client's project
  data, credentials, or a policy bundle that is not already public. List public inputs in a
  package's `sources.yaml` with a pinned SHA-256 so `dgz fetch` downloads them.
- If you add a dependency, explain why in the pull request and update `uv.lock` with `uv lock`.

## Sign-off

Every commit must include a [Developer Certificate of Origin](https://developercertificate.org/)
sign-off, certifying that you wrote the change or otherwise have the right to submit it under
the project's licence. Pass `-s` when committing:

```bash
git commit -s -m "Explain what the change does"
```

Git appends a `Signed-off-by:` line using the name and email from your git configuration.

## Adding a lint rule

The rule catalogue in `dgz/rules.yaml` is the single source for each rule's title, severity and
documentation. The linter reads this catalogue, and `docs/lint-rules.md` is generated from it.

1. Add an entry to `dgz/rules.yaml` under the matching family with the fields `id`, `family`,
   `severity`, `title`, `checks`, `why` and `fix`. Include `evaluated_by` only when the rule is
   evaluated outside `dgz lint`.
2. Write a function `rule_<id>(bundle)` in `dgz/lint.py` that returns a list of
   `LintFinding(rule="<ID>", ...)`, and call it from `lint_bundle`. A finding may report a
   lower severity than the catalogue specifies, but never a higher one.
3. Add two tests to `tests/test_rules.py`: a firing case (`test_<ID>_fires_...`) that triggers
   the rule and a quiet case (`test_<ID>_quiet_...`) that does not. Keep the difference between
   the two cases as small as possible. A test at the end of the file checks that every rule in
   the catalogue has both.
4. Regenerate the documentation and commit `docs/lint-rules.md` with the rule:

   ```bash
   uv run dgz rules --markdown > docs/lint-rules.md
   ```

   `tests/test_catalogue.py` fails when `docs/lint-rules.md` and `dgz/rules.yaml` disagree,
   when a rule in the catalogue is never emitted, or when the code emits a rule that is not in
   the catalogue.

## Code of conduct

Everyone taking part in this project is expected to follow the [code of conduct](CODE_OF_CONDUCT.md).
