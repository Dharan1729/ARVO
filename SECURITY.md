# Security policy

ARVO · Lake & Land Watch handles evidence that may end up in legal or administrative proceedings, so we take
integrity and confidentiality problems seriously: authentication and authorisation bypasses, jurisdiction-scoping
leaks, tampering with the hash-chained audit log or dossier verification, path traversal in evidence routes,
injection, and anything that exposes field photos or personal data.

## Reporting a vulnerability

**Please do not open a public issue, discussion or pull request for a security problem.**

Report it privately through GitHub's private vulnerability reporting:

1. Go to the repository's [Security tab](https://github.com/Dharan1729/ARVO/security).
2. Click **Report a vulnerability** (or open a
   [new advisory](https://github.com/Dharan1729/ARVO/security/advisories/new) directly).
3. Describe the issue, the affected component and version or commit, steps to reproduce, and the impact you
   expect. A minimal proof of concept helps.

What to expect:

- An acknowledgement within 7 days.
- An initial assessment and, if the report is accepted, a plan for a fix within 30 days.
- Credit in the advisory and release notes, if you want it.

This is a small, volunteer-maintained project, so timelines are best effort. Please give us a reasonable chance to
release a fix before disclosing publicly; we will coordinate a disclosure date with you through the advisory.

When testing, use your own local deployment, ideally with the synthetic fixtures
(`python -m llw.api.dev_fixtures`). Do not test against deployments you do not operate, and do not access, modify
or retain data that is not yours.

## Supported versions

ARVO is a pilot prototype. Only the latest code on `main` (and the most recent tagged release, once releases
exist) receives security fixes.

| Version | Supported |
|---|---|
| `main` / latest release (0.1.x) | Yes |
| Older commits and forks | No |

## Demo credentials and development defaults are not for production

The repository ships values that exist only to make local development easy. **None of them are safe on a server
that real users or real data can reach:**

- The demo users (`admin`, `officer`, `reviewer`, `auditor`, …) created by `llw.api.seed` and
  `llw.api.dev_fixtures` all share the published password `LLW-demo-2026`.
- The development database password `llw_dev_pw` used in `docker-compose.yml` and the examples.
- The built-in development JWT secret used when `LLW_JWT_SECRET` is unset and `LLW_ENV` is not `production`.
- `LLW_COOKIE_SECURE=false`, the default CORS origins for `localhost`, and database / tile ports published on
  the host.

For any real deployment follow [`deploy/README.md`](deploy/README.md): set `LLW_ENV=production`, a random
`LLW_JWT_SECRET` of at least 32 characters, a strong `LLW_DB_PASSWORD`, `LLW_COOKIE_SECURE=true` behind HTTPS,
do not publish the database or Martin ports, and create real accounts (or connect the state identity provider)
instead of seeding demo users. In production mode the API refuses to start without a JWT secret, and the seeder
refuses to create demo users unless forced.

The public read-only demo in [`deploy/demo/`](deploy/demo/) runs only synthetic data. Its credentials are
published on purpose and grant no access to anything real.

## Known limitations

Open security-relevant findings from the QA pass, such as the audit-chain race and the fact that Martin vector
tiles are authenticated but not jurisdiction-filtered, are tracked in [`e2e/REPORT.md`](e2e/REPORT.md) and the
[roadmap](README.md#roadmap). You do not need to report those again, but details that make them worse are welcome.
