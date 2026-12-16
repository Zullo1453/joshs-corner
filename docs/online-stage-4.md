# Online Stage 4 — Supabase Storage

Normal localhost continues using the SQLite database and LocalStorageBackend.
Supabase-authenticated mode serves uploads through the private `attachments`
bucket. It uses the publishable key and the verified user's bearer token. Use
`scripts/run_staging.py` with the Stage 3 ignored environment in the staging
checkout to run the full Flask/Auth/PostgreSQL/Storage stack on port 5001.

Existing attachment IDs and `/attachments/<id>` URLs are unchanged. The app
checks authentication, scoped metadata and deletion state on each request,
then retrieves the bounded private object and serves it with `no-store`.
Neither credentials nor signed URLs reach the browser. The object key is
derived from the verified UUID and existing generated filename, so the
application migration head stays `d63fd82b501a`.

## Bucket and limits

Use [the staging provisioning SQL](../ops/staging-attachments.sql) only for
Josh's Corner Staging (`chgcxieqrldwyicunxjv`). It creates a private bucket
with PNG/WebP output and a 3 MiB file cap. Storage RLS checks the owner and
UUID prefix for select, insert and delete. Insert also checks the generated
filename format. There is no update policy, so an existing key cannot be
overwritten. The SQL creates bucket metadata only. Object creation and
removal use the Storage API.

The [Vercel default function body limit](https://vercel.com/docs/functions/limitations)
is 4.5 MB for requests and responses. The
[20 MiB public beta](https://vercel.com/changelog/vercel-functions-now-support-request-bodies-up-to-20mib)
requires Performance memory and is not assumed on Hobby. Cloud mode limits
input and output to 3 MiB and the multipart request to 4,000,000 bytes. Keep
the existing server-side format validation, EXIF orientation, metadata-free
re-encoding, 2560px resize and the alpha channel where present. Cloud decoding
is capped at 25 MP. Supabase's
[Free project maximum](https://supabase.com/docs/guides/storage/uploads/file-limits)
is higher than this bucket's application limit. Trusted local uploads retain
their existing 10 MiB input and processing behaviour.

## Failure and recovery

Upload flushes the metadata first, writes a new non-overwriting object, then
commits the metadata. If upload or commit fails, the app rolls back and attempts
compensating deletion when metadata did not persist. A crash or simultaneous
database and network failure may leave an orphan. Reconcile object keys against
metadata using an approved operator tool and delete through the Storage API
after checking age and ownership. Never delete rows from `storage.objects`
directly to remove files.

Cloud deletion first saves a tombstone in the same transaction as the rich-text
or parent record change. A tombstone is an attachment with draft owner type,
null parent and null draft token. It cannot be downloaded or reassociated.
After commit, the app deletes the object, then removes the tombstone. Failures
leave a retryable row, and later attachment writes retry a bounded number of
deletions. An interrupted cleanup can safely retry an absent object. Existing
images removed in the editor are detached on content save.

## Backups and production gate

Local database and upload backups still use the existing ZIP and manifest
workflow. Future cloud backups should capture both attachment metadata and
private object bytes, with a checksummed key manifest and a restore test that
verifies the original IDs and stable application URLs. Revoke the broad staging
connector and replace it with project-scoped access before creating or connecting
production infrastructure.

No production bucket, real upload migration or Vercel deployment is part of
Stage 4. The staging advisor still reports the Stage 3 Auth warning that
leaked-password protection is disabled.
