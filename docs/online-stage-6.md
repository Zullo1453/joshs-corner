# Online Stage 6 — Cloud backup and recovery

The normal localhost app and its SQLite retention remain authoritative until a
separately approved cutover. Stage 6 runs from a trusted PC. Vercel serves the
application and has no backup scheduling or durable backup storage.

## Capture and validate

Use PostgreSQL 17 client tools against the current staging database. The source
must use the staging project’s direct or session-pooler PostgreSQL login with
TLS. The transaction-pooler login used by Flask is unsuitable for the exported
snapshot. Keep the DB URI and current Storage read credentials in the local
process environment. Use the Vercel deployment SHA for the application revision.

| Private environment variable | Purpose |
| --- | --- |
| `JC_BACKUP_DATABASE_URL` | Staging direct or session-pooler connection string |
| `JC_BACKUP_PUBLISHABLE_KEY` | Staging Supabase publishable key |
| `JC_BACKUP_OWNER_TOKENS` | JSON map from Storage owner UUID to a current verified user access token |
| `JC_REHEARSAL_DATABASE_URL` | Local disposable database DSN, required by restore only |

Invoke from the checkout with its Python dependencies installed.

```powershell
python -m scripts.cloud_backup --pg-bin <postgres-bin> capture --root <joshs-corner-cloud> --git-commit <deployed-sha>
python -m scripts.cloud_backup --pg-bin <postgres-bin> validate <package-directory>
python -m scripts.cloud_backup --pg-bin <postgres-bin> status <joshs-corner-cloud>
python -m scripts.cloud_backup --pg-bin <postgres-bin> restore <package-directory>
```

Each package has a custom-format dump in `database/application.dump`, bytes
in `storage/attachments/<owner UUID>/<filename>`, a versioned JSON manifest
and a SHA-256 checksum of that manifest. The manifest records the environment,
UTC timestamp, Git SHA, Alembic revision, table counts, object MIME types,
sizes, and SHA-256 hashes. Checksums verify corruption; they provide no proof
against someone with write access who can replace the package and recompute them.

The PostgreSQL dump and table counts use one exported repeatable-read snapshot.
It captures the application schema, constraints, data, sequences, indexes, and
application RLS policies. The capture compares attachment metadata with the
complete private bucket catalog, downloads all bytes over the authenticated
Storage API and rechecks inventory after the downloads. Retry a capture if
attachment changes, pending deletes or unmatched objects prevent reconciliation.
Validation checks every file and reads the complete archive with `pg_restore`.
A package becomes visible to rolling retention only after validation.

Use a private archive root such as `backups/joshs-corner-cloud`. Use Windows
filesystem access controls for the backup operator and enable volume encryption
where available. Keep its recovery key separately accessible and rehearse key
recovery. The package format adds no encryption or key to manage. For an
off-device copy, use a private, organization-approved synced location with
appropriate access controls. If the archive needs file-level encryption before
sync, establish and test independent key recovery first.

Retention keeps 10 validated rolling packages and 12 monthly packages. Each
month uses its first validated package. The optional `--secondary-monthly`
directory receives the validated monthly package. The client does not prune the
secondary location. Run the local `status` command for last successful backup, age, size, and
rolling and monthly counts. The report excludes local paths.
After production cutover, schedule the capture about every three days on the
trusted client. Use a secret store and operator-approved renewable access
credentials before enabling unattended capture. No production schedule exists.

## Restore and identity recovery

First validate the package. The Stage 6 command restores atomically into an
empty local rehearsal database. The disposable restore test creates a fresh
database and uses an `auth.uid()` shim with the application role names, so the
archived RLS policies can run against real PostgreSQL. The application verifies
the staging Auth sessions as usual. The rehearsal replaces only its two generated Storage keys from the recovered
bytes, then verifies rendering through the restored application using the
real private Storage API. It removes both keys after testing.

The application dump excludes Supabase Auth and managed Storage internals.
A future hosted recovery must provision the managed services, recreate
application role grants, configure the private bucket and its policies, then
restore each object via a supported Storage upload, authenticated as its
intended owner. Verify the owner, key, bytes, size and MIME type. Exclude
administrator keys from runtime configuration. The archive is independent
of the source provider’s signed URLs or continuing availability.

Recover the existing Auth account UUID where possible. When recreating a
confirmed account yields a new UUID, verify the intended account out of band.
Run an explicit administrator-only ownership transaction in the isolated restore,
replacing the old UUID in directly owned rows. Child rows keep their existing IDs
and references. Review the per-table counts, confirm the old UUID sees no rows
and check that the new UUID sees exactly the expected data before accepting the
restore. Then upload the recovered bytes under the new UUID prefix, keeping
each basename intact. The integer attachment IDs in rich text remain valid.
The tested rehearsal remaps the database locally, preserving modification times,
and uploads the archived bytes through the private Storage API under the new
Auth UUID. Apply no ownership mapping in web requests or startup.

## Rehearsal result

On 17 December 2026 the disposable PostgreSQL 17 restore matched hashes for
33 application tables and returned exactly one row per table for each owner
under RLS. Both synthetic sessions matched their Search results before and
after recovery and passed 15 application page checks each. Two image uploads
were re-created in private Storage from archived bytes. The app returned both
recovered images to their owners and denied the other user. The restore also
passed the old-UUID denial check after a local ownership remap. A follow-up rehearsal restored the archived fixture into a fresh local
database and assigned its records to a disposable Supabase Auth identity.
The supported Auth Admin API retired and recreated the same synthetic email
with a new UUID. The replacement user reached the original attachment URL,
its private Storage bytes matched SHA-256, and Search results and RLS counts
matched. The retired UUID saw no application rows and had no Storage object.
The other staging user remained isolated. Both disposable accounts, the
re-uploaded object, and the local restore database were cleaned up.

The staging test rows and images were removed. The staging app and normal
localhost app continued operating. No schedule or OneDrive sync was enabled.

## Cutover and rollback

The rehearsal generates a separate two-user SQLite fixture and images. It
imports explicit integer IDs with owner mapping into empty staging, resets
the PostgreSQL sequences after those IDs and verifies the next insert. The
archive is then captured and restored into disposable PostgreSQL. Compare all
table counts and row hashes, per-owner RLS, Search, attachment checksums
and rendering before considering the recovery usable.

For a future approved cutover, record the versions, rehearse the runbook, freeze
writes to the source, create and validate the final local backup, import the
database and upload files, verify all counts and parity, then switch authority
and run smoke tests before reopening writes. If validation fails before the
switch, undo only the target rehearsal or failed import and re-enable the local
source. After the switch, take a cloud backup before rollback and recover the
authoritative cloud state in isolation. Reopening an older SQLite copy after
cloud writes risks losing those updates. Keep one authoritative environment.

The current broad Supabase connector must be revoked and replaced with
project-scoped access before creating or connecting any production project.
Production tooling, credentials and final real-data migration need a separately
approved plan. The Stage 6 capture validates the exact staging project.

- [Supabase backup guidance](https://supabase.com/docs/guides/platform/backups)
- [PostgreSQL dump documentation](https://www.postgresql.org/docs/17/app-pgdump.html)
- [PostgreSQL restore documentation](https://www.postgresql.org/docs/17/app-pgrestore.html)
- [Supabase Storage object ownership](https://supabase.com/docs/guides/storage/security/ownership)
