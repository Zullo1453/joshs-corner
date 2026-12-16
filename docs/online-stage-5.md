# Online Stage 5 — Vercel staging

## Project and runtime

Use a personal Vercel Hobby team and the `joshs-corner-staging` project connected
to `Zullo1453/joshs-corner`. Use the generated `.vercel.app` domains. The
first-class Flask entrypoint is `wsgi.py`. The project requests Python 3.12 and
Sydney (`syd1`). Use a single function region on Hobby. Check the actual region
after the first deployment. The application's server-side permissions apply to
both Preview and Production targets within this staging-only project.

The staging entrypoint requires the restricted `jc_request` transaction-pooler
login and the exact Supabase staging project. It checks configuration before
constructing Flask. The server initializes no SQLite database, runs no
migrations and writes only optional public feed caches to the temporary
directory. The database and private Storage bucket are managed separately.

## Environment variable names

Set the following in the staging project's Preview and Production targets.
Use independent session-signing secrets for those two targets. Mark sensitive
values accordingly and send them through secret-safe input.

| Variable | Intended value |
| --- | --- |
| `DATABASE_URL` | Restricted staging transaction-pooler URI on port 6543 with TLS |
| `FLASK_SECRET_KEY` | Random Flask signing secret |
| `SUPABASE_URL` | Staging project origin |
| `SUPABASE_PUBLISHABLE_KEY` | Staging publishable key |
| `SUPABASE_STORAGE_BUCKET` | Private attachment bucket |
| `JC_ALLOWED_SUBJECTS` | Two existing synthetic account UUIDs |

Vercel supplies `VERCEL` automatically. Keep synthetic passwords on the test
machine. Exclude environment files, local SQLite, uploads and backups from the
deployment. Preview and staging share the synthetic backend, so use distinct
fixtures and clean them up after each validation.

## Delivery and protection

Enable free Vercel Authentication with Standard Protection when available.
Hobby Standard Protection covers generated deployment and Preview URLs. A
project's stable domain can remain outside that perimeter. Supabase Auth,
CSRF, application authorization and RLS are required on every hostname. Use
Vercel's Automation Bypass only for controlled tests. Keep its secret out of
URLs, repository files, browser-delivered code and logs.

Connect GitHub with access limited to this repository. Use a feature-branch
push to create a Preview deployment, then test its generated URL. Review
changes before merging. The staging project's main-branch deployment is
still synthetic and uses the staging database. Confirm the deployment
metadata identifies the expected Git SHA and the build/runtime logs contain
no credentials. Maintain a record of the last verified deployment URL and
revision.


## Staging verification

The stable staging URL is [joshs-corner-staging.vercel.app](https://joshs-corner-staging.vercel.app).
Vercel requires its first deployment to use the target labeled Production.
Both that target and Preview use the same disposable Sydney Supabase project.
The targets have distinct Flask signing keys. The deployed Flask functions use
Python 3.12 and run in Sydney.

The [verified CLI Preview](https://joshs-corner-staging-q8lewomq6-jz-7116.vercel.app)
and the stable staging deployment passed sign-in, rejected invalid credentials,
rotated a refresh token and cleared the session on sign-out. Both synthetic
accounts reached 16 authenticated pages. Each account could create and find
its own note and upload, reload and delete its own image. The other account
could neither find those results nor read or modify their records. A PNG with
an invalid checksum returned a validation error. The restricted TLS pooler
cleared claims and role after each transaction. All 33 application tables had
RLS and the staging revision was `d63fd82b501a`.

Chrome mobile checks passed at 320, 375, 390 and 430 px. The checks covered seven
pages, drawer order and touch navigation, Search, horizontal overflow and asset
loading. On the stable domain the first authenticated Hub request took 1.07 s.
Sample warm requests took 128 ms for Hub, 346 ms for Notes, 368 ms for Search and
160 ms for an attachment. These are client-side samples.

Git-driven delivery is pending GitHub authorization. Vercel rejected the
repository connection attempt even though direct CLI deployments succeeded.
Use the staging project's Git settings to connect `Zullo1453/joshs-corner`.
Grant the GitHub app access only to that repository. After connecting, verify
the Preview deployment source and commit SHA before merging.

Build and runtime logs for the verified deployment and Preview were screened
for credential patterns. Vercel Authentication protects the generated URLs
and an automation bypass credential is configured on the staging project for
controlled checks. Supabase Auth guards the stable domain. Supabase's security
advisor reports that leaked-password protection is disabled in staging.

## Rollback

**Code rollback.** On Hobby, use Instant Rollback to the immediately previous
eligible deployment if it was verified and its configuration remains valid.
For a Preview or older revision, revert the code on the branch and deploy the
result through Git. After Instant Rollback, explicitly promote the next
verified deployment to restore automatic assignment of the staging domain.

**Database rollback.** Vercel code rollback leaves Supabase schema, rows and
Storage untouched. Check compatibility with the current Alembic revision
before promoting any earlier code. Plan a database restore or forward fix
separately. The authoritative localhost database and uploads remain local
during all deployment or rollback operations.

Before production, revoke the broad staging Supabase connector and replace it
with project-scoped access. Real data migration and production cutover require
their own approved plan.

References: [Vercel Flask](https://vercel.com/docs/frameworks/backend/flask),
[Hobby protection](https://vercel.com/docs/deployment-protection),
[Automation Bypass](https://vercel.com/docs/deployment-protection/methods-to-bypass-deployment-protection/protection-bypass-automation),
[Instant Rollback](https://vercel.com/docs/instant-rollback).
