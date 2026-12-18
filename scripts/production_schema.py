"""Build and verify the approved empty production schema, with a local rehearsal."""
import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import psycopg
from flask import Flask
from psycopg import sql, conninfo
from flask_migrate import upgrade
from sqlalchemy.engine import URL

from app.extensions import db, migrate
from app import models
from scripts import cloud_backup as backup
from scripts.rehearse_cloud_recovery import prepare_target

SCHEMA = backup.PRODUCTION_SCHEMA


def migrate_empty(dsn):
    with psycopg.connect(dsn) as conn:
        if conn.execute("SELECT to_regnamespace(%s)", (SCHEMA,)).fetchone() != (None,):
            raise RuntimeError("Production schema already exists; inspect before retrying.")
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(SCHEMA)))
    params = conninfo.conninfo_to_dict(dsn)
    app = Flask(__name__)
    query = {k: v for k, v in params.items() if k in {"sslmode", "sslrootcert", "connect_timeout"}}
    query["options"] = f"-csearch_path={SCHEMA}"
    app.config["SQLALCHEMY_DATABASE_URI"] = URL.create(
        "postgresql+psycopg", username=params["user"], password=params["password"],
        host=params["host"], port=int(params.get("port", 5432)), database=params["dbname"],
        query=query,
    )
    db.init_app(app)
    migrate.init_app(app, db)
    with app.app_context():
        try:
            upgrade(directory=str(Path(__file__).resolve().parents[1] / "migrations"))
        finally:
            db.engine.dispose()
    return verify_schema(dsn)


def verify_schema(dsn):
    with psycopg.connect(dsn) as conn:
        revision, counts = backup.catalog(conn, SCHEMA)
        if revision != "d63fd82b501a" or len(counts) != 34 or sum(counts.values()) != 1:
            raise RuntimeError("Unexpected migration revision, tables, or rows.")
        stats = conn.execute("""
            SELECT count(*), count(*) FILTER (WHERE c.relrowsecurity)
            FROM pg_class c JOIN pg_namespace n ON c.relnamespace=n.oid
            WHERE n.nspname=%s AND c.relkind='r' AND c.relname<>'alembic_version'
        """, (SCHEMA,)).fetchone()
        policies = conn.execute("SELECT count(*) FROM pg_policies WHERE schemaname=%s AND policyname='personal_records'", (SCHEMA,)).fetchone()
        if stats != (33, 33) or policies != (33,):
            raise RuntimeError("Application RLS verification failed.")
        violations = conn.execute("""SELECT count(*) FROM pg_constraint c JOIN pg_namespace n
            ON c.connamespace=n.oid WHERE n.nspname=%s AND NOT c.convalidated""", (SCHEMA,)).fetchone()
        if violations != (0,):
            raise RuntimeError("Unvalidated constraints found.")
        return revision, counts


def rehearsal(root):
    base = root / "backups/cloud-stage6-tools"
    admin = conninfo.make_conninfo(host="127.0.0.1", port=55467, user="jc_rehearsal",
                                 dbname="postgres", sslmode="disable",
                                 password=(base/"rehearsal.pgpassword").read_text())
    target = prepare_target(admin, uuid4().hex+uuid4().hex)
    name = conninfo.conninfo_to_dict(target)["dbname"]
    try:
        revision, counts = migrate_empty(target)
        print(f"Fresh production-schema rehearsal: {revision}, {len(counts)-1} tables, 33 RLS policies, empty.")
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            archive = directory / backup.DUMP
            archive.parent.mkdir()
            pg_bin = base/"pgsql/bin"
            backup.command(str(pg_bin/"pg_dump.exe"), "--format=custom", f"--schema={SCHEMA}",
                           "--no-password", "--file", str(archive), env=backup.pg_environment(target))
            import json
            from datetime import datetime, timezone
            m = {"format": backup.FORMAT, "project": backup.PRODUCTION_PROJECT,
                 "environment": "production-readiness", "schema": SCHEMA, "bucket": backup.BUCKET,
                 "created_at": datetime.now(timezone.utc).isoformat(),
                 "git_commit": "a"*40, "revision": revision, "table_counts": counts,
                 "dump": backup.file_metadata(archive), "object_count": 0, "object_bytes": 0,
                 "objects": [], "validation": "passed"}
            file = directory/"manifest.json"
            file.write_text(json.dumps(m), encoding="utf-8")
            (directory/"manifest.sha256").write_text(backup._checksum(file), encoding="ascii")
            backup.validate(directory, str(pg_bin/"pg_restore.exe"))
            # The readiness evidence must not be eligible for ordinary retention.
            assert not backup.validated_packages(directory.parent, str(pg_bin/"pg_restore.exe"))
            print("Empty production archive and manifest validated locally.")
    finally:
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        rehearsal(Path(os.environ["JC_LOCAL_PROJECT"]))
    except Exception as error:
        from traceback import extract_tb
        print(type(error).__name__, [(Path(f.filename).name, f.lineno) for f in extract_tb(error.__traceback__)])
        raise SystemExit(1) from None
