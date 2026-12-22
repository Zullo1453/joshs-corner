# Security and privacy

Josh's Corner production uses Supabase authentication, PostgreSQL ownership and RLS, and private Storage behind Vercel. The historical SQLite application is frozen after production cutover. Its development launcher binds Flask to `127.0.0.1`; do not expose it directly to the internet or forward its port from a router.

Runtime databases, uploaded images, backups, caches, logs, environment files, and local configuration are excluded from Git. Production and staging use separate project configuration. See [developer security reviews](docs/developer-security.md) for the selective CodeCheck workflow.

If you find a security issue, do not post private records, backup files, or screenshots publicly. Open a minimal private report with reproduction steps that use fictional data, or contact the repository owner through the contact method listed on the repository profile once published.
