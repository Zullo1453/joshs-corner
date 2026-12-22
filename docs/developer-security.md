# Developer security reviews with CommBank CodeCheck

CodeCheck is an advisory static source review run by Codex. It uses specialist
review agents and independent finding review. The official MIT-licensed release
is a one-time publication without ongoing maintenance or support from CommBank.
The installed version is `0.0.1`, pinned to upstream commit
`3231a0def630ff7f1529de47af2ea763d23b8217`.
[Official repository](https://github.com/Commonwealth-Bank-of-Australia/CodeCheck)
and [CommBank's description](https://www.commbank.com.au/support/security/codecheck.html).

## When to invoke it

- Skip CSS, text, ordinary visual and layout changes.
- Optional for ordinary feature work outside security boundaries.
- Review before merging changes to authentication, sessions, CSRF, authorization,
  RLS, ownership, invitations, sharing, database queries, uploads, Storage, API
  endpoints, permissions, administrative tools, secrets, configuration or recovery.
- Whole-tree reviews are occasional, intentional maintenance. No hooks, CI jobs,
  deploy checks or background schedules invoke CodeCheck.

Use the established branch, implementation, normal tests, focused CodeCheck,
triage, fixes, regression, Preview, human review and merge workflow. CodeCheck
does not replace regression, RLS/ownership tests, secret and dependency audits,
CSRF and attachment tests, backups, or Preview.

## Installation and invocation

The inspected upstream repository contains Markdown skills, plugin descriptors,
an empty MCP configuration, and an optional formatting dependency. No runtime
dependencies, credentials, account, hooks or external scanner are required.
On Windows the ignored clone is `backups/codecheck-upstream`. Install from the
official repository using these commands from the project checkout if needed:

```powershell
git clone https://github.com/Commonwealth-Bank-of-Australia/CodeCheck.git backups/codecheck-upstream
git -C backups/codecheck-upstream checkout --detach 3231a0def630ff7f1529de47af2ea763d23b8217
codex plugin marketplace add (Resolve-Path backups/codecheck-upstream).Path
codex plugin add codecheck@cba-codecheck
codex plugin list
```

Start a fresh Codex session for plugin discovery. Request **Run CodeCheck on this
branch before merge. Review only changes relative to main and affected security
flows.** Use `$codecheck app/auth.py` for a named file (include dependencies as
required), or **Run CodeCheck on app/auth.py and its authorization dependencies,
limited to authentication/session/ownership CWEs.** Review changed diff first,
then dependent controls, then the subsystem if evidence requires it. A deeper
review is explicitly requested as **Run a deeper CodeCheck review of the tracked
application, migrations and administration tooling.** The harness can start many
agents and use substantial Codex allowance, so keep scope intentional and avoid
rescanning unaffected code.

## Review isolation and privacy

Use an isolated source-only review directory with read-only agent access and
network restricted to the existing model provider. Export tracked source at the
reviewed commit with `git archive` for a baseline; for a diff review use a clean
clone containing the branch and baseline commits, with no private files copied.
Never run the review against the normal checkout with private backups, `.env`,
DPAPI secrets, uploads or databases present. Exclude production infrastructure
credentials and do not use cloud tools, real records or application execution.
The review sends source to the existing Codex model provider under its normal
terms. CommBank does not receive code or findings. There is no separate scanning
service or fee. Model usage still consumes Codex allowance. The plugin's own
read-only instructions are advisory; enforce the review boundary separately.

## Triage and reporting

Record severity, file/line, CWE, evidence, attack path, confidence, applicable
CVSS vector, and limitations. Independently refute plausible candidates and
reproduce with fictional inputs where practical. Classify as valid/fix required,
valid/accepted risk, false positive, or needs investigation. Explain controls
and residual risk. Keep detailed reports private where they contain actionable
security findings; document relevant tested mitigations so future reviews can
reassess them. A clean finding report is not proof of absence of vulnerabilities.
Do not merge with unresolved high/critical genuine findings. Remediate separately
and retest. CodeCheck itself does not make edits or change infrastructure.

For a focused manual PR review, use the above prompt with the branch checked out
and its baseline available. An optional manually dispatched GitHub Action or
occasional scheduled review could be evaluated later with its own isolated
credentials, time/usage limits and approval. No such automation is enabled.

To upgrade, inspect a newer upstream commit and its descriptors before updating
the pinned clone and reinstalling. To remove, run `codex plugin remove
codecheck@cba-codecheck`, then `codex plugin marketplace remove cba-codecheck`.
No application runtime components depend on it.
