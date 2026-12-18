# Online Stage 8 cutover

Production URL: https://joshs-corner.vercel.app

The approved freeze stopped the localhost server and disabled the local
startup and backup tasks. The final SQLite backup and original database
are retained. Import used explicit IDs and mapped the deterministic local
owner to the verified production owner. All 33 application tables and 894
rows matched exactly after normalization, including timestamps. All four
attachments matched SHA-256, and seven ordered Search probes matched.
Production login, representative modules, logout, owner RLS and foreign
identity denial, and mobile widths 320, 375, 390, and 430 passed.

The first real production archive contains all 894 application rows and
four objects. It was validated independently with pg_restore. Private
cutover evidence and archive locations are recorded in
backups/stage8/active-cutover.json. The production backup uses the actual
deployed application SHA. The local startup marker prevents accidental
reuse of the old writable application. Keep the marker and disabled tasks.

The old SQLite database is a frozen rollback/reference artifact. Do not
reopen it for writes after the authority switch. Recover cloud changes from
a validated cloud package if rollback is needed. There is no dual-write
system. Production backup scheduling and credential renewal require
separate operational setup; the initial archive is verified.
