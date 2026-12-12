# Staging verification handoff

Both staging PostgreSQL schemas reached `d63fd82b501a` with 33 RLS
policies each. A local SQLite backup copy also reached that revision.

The rollback-only PostgreSQL rehearsal exercised 66 table/subject combinations,
32 foreign detail routes, foreign mutation routes and reciprocal Universal Search.
The restricted login was denied direct access to application rows. Both direct
and transaction-pooler connections passed the A → B → no-claims reset check.
All 33 application tables in each private schema were empty after the rehearsal.

The end-to-end run also used two confirmed Supabase accounts and verified
login, cookie persistence, access-token refresh, refresh-token rotation,
logout revocation and authenticated navigation at 320, 375, 390 and 430 px.
The real-session isolation harness passed 104 route, mutation, attachment
and Search assertions with rollback-only fixtures. The provider and test
machine clocks differed slightly, so the verifier allows 15 seconds of
issuance skew and applies strict expiration.

The Stage 2B operator credentials are for migrations. The staging app launcher requires
a separate LOGIN role named `jc_request` with NOINHERIT, NOBYPASSRLS, NOSUPERUSER,
NOCREATEDB and NOCREATEROLE. Grant it permission to SET ROLE authenticated only.
It must not own the database, schema, policies or tables. Keep its generated password
and complete transaction-pooler URI only in private local configuration.

Use the isolated checkout's ignored .env with STAGE3_REQUEST_DATABASE_URL,
SUPABASE_PUBLISHABLE_KEY, FLASK_SECRET_KEY and JC_ALLOWED_SUBJECTS (comma-separated
verified Supabase user UUIDs). Run `python scripts/run_staging.py` in that checkout.
It listens on 127.0.0.1:5001. The production allowlist must contain only Josh's UUID.
Keep the two synthetic accounts private to staging. Never reuse infrastructure credentials.

Public signup must be disabled in the staging project's Authentication settings.
Anonymous sign-in must remain disabled. Create synthetic confirmed users through the
Auth dashboard or official admin API, never by writing auth.users. No service-role
key is needed by the running Flask app.

The ignored staging checkout .env accepts STAGE3_USER_A_EMAIL,
STAGE3_USER_A_PASSWORD, STAGE3_USER_B_EMAIL and STAGE3_USER_B_PASSWORD
for the end-to-end Auth rehearsal. Remove those four values after validation.
The provider verifies legacy HS256 bearer tokens against Supabase Auth.

The direct transaction design follows [Supabase's reference](https://supabase.com/docs/reference/server/middleware-withpostgresclient).
The application verifies asymmetric signatures against the project JWKS, binds verified
claims and role on every request transaction, and sets the private schema search path
inside that transaction. Test on both direct and pooled sessions before accepting Stage 3.

Staging advisor warning: leaked-password protection is disabled. Review that
setting before production. Staging uses disposable accounts with unique passwords.
