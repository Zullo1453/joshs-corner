"""Explicit-ID cutover import and parity comparison for the approved production schema."""
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from psycopg import conninfo

from app import models
from app.extensions import db
from app.ownership import LOCAL_OWNER_ID
from scripts.cloud_backup import PRODUCTION_SCHEMA, source_dsn

SCHEMA = PRODUCTION_SCHEMA


def engine_for(dsn, *, rehearsal=False):
    if rehearsal:
        p = conninfo.conninfo_to_dict(dsn)
        if p.get("host") != "127.0.0.1" or p.get("port") != "55467" or not p.get("dbname", "").startswith("jc_rehearsal_"):
            raise ValueError("Expected an isolated local rehearsal database.")
    else:
        p = conninfo.conninfo_to_dict(source_dsn(dsn, production=True))
    query = {k: p[k] for k in ("sslmode", "sslrootcert", "connect_timeout") if k in p}
    return create_engine(URL.create("postgresql+psycopg", username=p["user"], password=p["password"],
                                    host=p["host"], port=int(p.get("port", 5432)),
                                    database=p["dbname"], query=query), hide_parameters=True)


def normal(value):
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    return value


def import_snapshot(snapshot, target, owner, *, rehearsal=False):
    snapshot = Path(snapshot).resolve(strict=True)
    if snapshot.name != "cutover-snapshot.db" or "backups" not in snapshot.parts:
        raise ValueError("Import requires a private validated backup snapshot.")
    owner = UUID(str(owner))
    if owner == LOCAL_OWNER_ID:
        raise ValueError("Destination owner cannot be the local identity.")
    engine = create_engine(f"sqlite:///file:{snapshot.as_posix()}?mode=ro&uri=true", hide_parameters=True)
    tables = db.metadata.sorted_tables
    counts = {}
    try:
        with engine.connect() as local, target.begin() as remote:
            url = target.url
            if rehearsal:
                if url.host != "127.0.0.1" or url.port != 55467 or not url.database.startswith("jc_rehearsal_"):
                    raise ValueError("Unexpected rehearsal target.")
            elif url.username not in ("postgres", "postgres.zaawxeowdnpcjvdfkviy") or url.host not in (
                    "db.zaawxeowdnpcjvdfkviy.supabase.co", "aws-1-ap-southeast-2.pooler.supabase.com"):
                raise ValueError("Unexpected production target.")
            remote.execute(text("SELECT pg_advisory_xact_lock(6032718)"))
            remote.execute(text(f"SET LOCAL search_path TO {SCHEMA}"))
            remote.execute(text("SET LOCAL TIME ZONE 'UTC'"))
            if remote.execute(text("SELECT version_num FROM alembic_version")).scalar_one() != "d63fd82b501a":
                raise ValueError("Unexpected target revision.")
            for table in tables:
                if remote.execute(table.select().limit(1)).first():
                    raise ValueError("Target must be empty.")
            for table in tables:
                rows = [dict(row) for row in local.execute(table.select().order_by(table.c.id)).mappings()]
                for row in rows:
                    if "user_id" in row:
                        if row["user_id"] != LOCAL_OWNER_ID:
                            raise ValueError("Unexpected source owner.")
                        row["user_id"] = owner
                    for key,value in row.items():
                        row[key] = normal(value)
                if rows:
                    remote.execute(table.insert(), rows)
                    last = rows[-1]["id"]
                    sequence = remote.execute(text("SELECT pg_get_serial_sequence(:table,'id')"),
                                              {"table":f"{SCHEMA}.{table.name}"}).scalar_one()
                    if sequence:
                        name = remote.execute(text("SELECT relname FROM pg_class WHERE oid=CAST(:s AS regclass)"),
                                              {"s":sequence}).scalar_one()
                        quoted = remote.dialect.identifier_preparer.quote_identifier(name)
                        remote.execute(text(f"ALTER SEQUENCE {SCHEMA}.{quoted} RESTART WITH {last+1}"))
                imported = [dict(row) for row in remote.execute(table.select().order_by(table.c.id)).mappings()]
                imported = [{k:normal(v) for k,v in row.items()} for row in imported]
                if imported != rows:
                    raise ValueError(f"Exact typed row parity failed for {table.name}.")
                counts[table.name] = len(rows)
            # A complete parity gate precedes commit.
            for table in tables:
                if remote.execute(text(f'SELECT count(*) FROM "{table.name}"')).scalar_one() != counts[table.name]:
                    raise ValueError("Target row count changed.")
            return counts
    finally:
        engine.dispose()
