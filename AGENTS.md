# Josh's Corner development workflow

Follow the branch, normal tests, Preview, review and merge workflow. Production
is authoritative. Keep credentials, runtime data, backups and uploads out of
Git and source review environments.

CodeCheck is on-demand. Skip it for routine CSS, copy and visual polish. It is
optional for ordinary features. Run a focused CodeCheck review before merging
changes affecting Auth, sessions, RLS, ownership, database access, uploads,
sharing, administration, credentials, recovery or other security boundaries.
Start with the diff and affected dependencies. Broaden only when findings
justify it. Whole-repository scans are occasional and explicitly requested.
Do not automatically invoke CodeCheck on every branch, commit or deployment.
See [developer security reviews](docs/developer-security.md) for installation,
private source isolation, scope, reporting and triage. Existing tests and
security checks remain part of the normal workflow.
