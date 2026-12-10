## What does this change?

<!-- One or two sentences. Link the issue it closes: "Closes #123". -->

## Why?

<!-- The problem or use case. Skip if the linked issue explains it. -->

## How was it tested?

- [ ] `.venv/bin/python -m pytest -q`
- [ ] `cd frontend && npm run build`
- [ ] e2e (`cd e2e && npx playwright test`), or why it was not run
- [ ] Checked by hand in the synthetic demo (`python -m llw.api.dev_fixtures`) or on pilot data

<!-- Add commands, numbers or screenshots. For UI changes, include before/after screenshots. -->

## Checklist

- [ ] I read [`docs/dev/CONTRACTS.md`](../docs/dev/CONTRACTS.md). If this changes a table, data layout, class taxonomy or API contract, `CONTRACTS.md` is updated in this PR.
- [ ] Schema changes are a new idempotent `db/migrations/0NN_*.sql` file (no edits to applied migrations).
- [ ] Tests were added or updated for behaviour changes.
- [ ] The component README is updated if usage, results or known issues changed. Reported metrics say what they were measured against (weak or verified labels).
- [ ] The "suspected change, not a legal determination" disclaimer is kept wherever alerts are shown.
- [ ] No secrets, `.env` files, personal data, field photos, raw registry layers or large data files are committed.

## Notes for reviewers

<!-- Anything risky, follow-up work, or questions. -->
