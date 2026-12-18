# Online Stage 9 operations and mobile

Production is authoritative. The old localhost startup remains blocked and
its original scheduled tasks stay disabled. Keep the Stage 8 final archive
and first cloud package outside rolling retention.

The independent Windows task runs scripts/run_production_backup.ps1 as the
current Windows user every three days while that account is signed in. Missed
runs are started when available. It uses user-bound Windows DPAPI encrypted
credentials in the ignored backups/stage9 folder. The production database
administrator credential is currently required by the existing snapshot dump
and catalog tooling; the owner's password obtains a fresh isolated Auth
session for private Storage reads. Both are production-only, long-lived
credentials; rotate on compromise or planned maintenance and recreate the
DPAPI file. A separate backup role and token can reduce privilege in a future
review. No broad organization token or revoked Auth admin key is used.
The password is never stored by the browser or logged by the task.

The runner resolves the actual deployed Git SHA at /release.json, verifies
the production project, and uses the independent PostgreSQL archive and
Storage checksums. Rolling retention keeps ten validated production packages,
monthly retention keeps twelve, and the existing personal OneDrive monthly
folder receives only a validated monthly copy. Staging and readiness
packages are excluded. The Stage 8 recovery package is preserved separately.
Failed runs return nonzero, retain prior known-good backups and report only
an exception class. The local health file and status command expose last
successful UTC time, age, rolling and monthly counts, bytes and failure or
overdue status. The hosted app cannot safely read a PC-local file; keep this
status local rather than introducing a write-capable telemetry endpoint.

PowerShell status command:
```powershell
$env:JC_BACKUP_PC_ROOT = "D:/Josh's Corner Project"
.venv/Scripts/python.exe -m scripts.production_backup status
```

The PWA manifest uses the existing 192 and 512 pixel icons and standalone
display mode, with Apple touch icon and title metadata on both login and
authenticated pages. No service worker is installed, so personal pages and
responses are not cached by a worker and there is no offline write support.
Add the HTTPS production URL to the home screen from Safari on iPhone or
Chrome on Android. Physical-device installation still needs owner testing.

The current password flow uses Secure, HttpOnly, SameSite=Lax cookies.
Access tokens refresh automatically; browser cookies persist up to 365 days
after rotation, subject to Supabase session revocation and browser settings.
Logout clears cookies and revokes the current session. Supabase passkeys
are currently experimental and require a separate browser/WebAuthn ceremony.
Defer until this can be rehearsed without exposing tokens or weakening the
existing Flask server session. No application PIN is added.

References:
- https://supabase.com/docs/guides/auth/passkeys
- https://supabase.com/docs/guides/auth/sessions
- https://developer.mozilla.org/en-US/docs/Web/Progressive_web_apps/Guides/Making_PWAs_installable
