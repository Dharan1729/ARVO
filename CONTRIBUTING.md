# Contributing to ARVO · Lake & Land Watch

Thank you for helping. ARVO turns free Sentinel-1/2 imagery into reviewable encroachment alerts for lakes and
government land. Contributions of every size are welcome: a verified change example, a typo fix, a new model
backbone or a better screen for a district officer.

By taking part you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md). Security problems go through
[SECURITY.md](SECURITY.md), not public issues.

## Most-wanted contributions

1. **Labelled change examples.** There is no human-verified change ground truth yet, so the change detector has
   no measured precision. A single well-documented example (location, dates, what changed, how you know) is
   valuable. Use the [labelled example issue form](https://github.com/Dharan1729/ARVO/issues/new?template=labelled_example.yml). Only submit
   what you have checked against imagery or on the ground, and never include personal data about land owners
   or occupants.
2. **Model backbones.** Segmentation models are configured in YAML and any `segmentation-models-pytorch` or
   Hugging Face SegFormer architecture can be dropped in. Foundation-model backbones (Prithvi-EO-2.0, Clay, DOFA)
   have a stub in [`llw/ml/models/foundation.py`](llw/ml/models/foundation.py). Report results with the
   spatially blocked split described in [`llw/ml/README.md`](llw/ml/README.md) so numbers stay comparable.
3. **UI for non-GIS users.** The people who act on alerts are district officers and field inspectors, not GIS
   analysts. Plain-language evidence views, mobile/field workflows, accessibility and translations (Telugu,
   Urdu, Hindi) all help.

Other good starting points: the open bugs in [`e2e/REPORT.md`](e2e/REPORT.md) §3, the [roadmap](README.md#roadmap),
and any issues labelled `good first issue`.

## Development setup

You need Docker, Python 3.11 and Node 20 or newer. The pipeline was developed on an Apple M4 (PyTorch MPS);
CUDA is not required, and nothing below needs a GPU.

```bash
git clone https://github.com/Dharan1729/ARVO.git && cd ARVO

# PostGIS 17 on host port 5433 (migrations in db/migrations are applied on first boot)
docker compose up -d db

# Python package in editable mode, with test extras
python3.11 -m venv .venv && .venv/bin/pip install -e ".[dev]"
# CPU-only PyTorch (smaller download), as in CI:
#   .venv/bin/pip install --extra-index-url https://download.pytorch.org/whl/cpu -e ".[dev]"

# Dashboard dependencies
(cd frontend && npm install)
```

Settings come from `LLW_*` environment variables or a `.env` file at the repo root (see `llw/config.py` and
`llw/api/settings.py`). Never commit `.env`.

## Synthetic demo (no satellite downloads)

The fastest way to see the whole system is the synthetic fixture set: 6 fake lakes, 6 alerts in different
lifecycle states and generated imagery, loaded into a separate database `llw_demo` so it can never mix with real
data.

```bash
.venv/bin/python -m llw.api.dev_fixtures                      # create llw_demo and load DEMO-* fixtures
LLW_DB_URL=postgresql+psycopg://llw:llw_dev_pw@localhost:5433/llw_demo \
  .venv/bin/uvicorn llw.api.main:app --reload --port 8000     # API, OpenAPI at http://localhost:8000/docs
(cd frontend && npm run dev)                                  # dashboard at http://localhost:5173
```

Sign in as `officer`, `reviewer`, `auditor`, etc. with the development-only password `LLW-demo-2026`
(all roles are listed in [`llw/api/README.md`](llw/api/README.md)). Reset with
`.venv/bin/python -m llw.api.dev_fixtures --drop-db`.

The real pipeline (registry, imagery, ML, change engine) downloads about 50 GB of public data for the 5 pilot
cells. See "Running the real pipeline" in the [README](README.md) and each component's README.

## Before you change an interface

Read [`docs/dev/CONTRACTS.md`](docs/dev/CONTRACTS.md) first. It defines the class taxonomy, the processing grid,
the data directory layout, raster formats, **which component writes which table**, asset codes and coding
standards. If your change alters any of these, update `CONTRACTS.md` in the same pull request and say so in the
description. In short:

- Schema changes are new, idempotent files `db/migrations/0NN_*.sql`. Never edit an applied migration.
- `audit_event` is append-only and hash-chained. Do not add code paths that update or delete audit rows.
- Every alert is a *suspected change, not a legal determination*. Keep that disclaimer in API payloads, screens
  and PDFs.
- Pipeline steps are idempotent, call `start_run`/`finish_run`, and log every data repair with counts.
- Do not add raw government registry layers, imagery or model weights to the repository. Their licences are
  unclear or the files are too large; point to the fetch scripts in `research/` instead.

## Tests

Run what is relevant to your change before opening a pull request. CI runs the first two on every PR.

```bash
# Python (creates and drops a throw-away DB llw_test; never touches llw or data/)
.venv/bin/python -m pytest -q
.venv/bin/python -m pytest -q tests/test_api_*.py            # just the API
LLW_TEST_DB=llw_test_mine .venv/bin/python -m pytest -q       # separate DB name if suites run in parallel

# Frontend type-check and production build
(cd frontend && npm run build)

# End-to-end (Playwright, about 15 minutes, 1 worker)
(cd e2e && npm install && npx playwright install chromium && npx playwright test)
```

Registry database tests are skipped automatically when the downloaded source layers are missing.

The end-to-end suite currently runs against an isolated **copy of a pilot database** (`llw_e2e`) with its own
API (port 8011), Vite server (5174) and Martin tile server (3011). The setup steps are in
[`e2e/REPORT.md`](e2e/REPORT.md) §6. It never writes to `llw`. If you do not have pilot data, run pytest and the
frontend build, then describe how you checked the UI by hand. Porting the e2e suite to the synthetic fixtures is
itself a welcome contribution.

## Commits and pull requests

- Branch from `main` and keep each pull request to one concern. Small PRs are reviewed faster.
- Write commit messages in the imperative mood with a short subject line (≤ 72 characters), for example
  `Fix queue paging when a filter returns no alerts`. Explain the *why* in the body when it is not obvious.
- Fill in the [pull request template](.github/pull_request_template.md): what changed, how you tested it,
  and whether contracts, migrations or the UI changed (add a screenshot for UI changes).
- Add or update tests for behaviour changes. Bug fixes should come with a test that fails without the fix.
- Update the README of the component you touched if its usage, results or known issues changed. When you report
  model or change-detection numbers, say what they were measured against (weak labels or verified labels).
- Do not commit secrets, `.env` files, personal data, real field photos or large data files.
- By contributing you agree that your contribution is licensed under the [Apache License 2.0](LICENSE).

## Reporting bugs and proposing features

Use the [issue forms](https://github.com/Dharan1729/ARVO/issues/new/choose). For bugs, include steps to reproduce, what you expected, and the
request id (`X-Request-ID` response header) or log lines if the API is involved. Check that screenshots and logs
contain no passwords, tokens or personal data.

Questions and ideas that are not yet concrete fit best in GitHub Discussions, if enabled, or in an issue.
