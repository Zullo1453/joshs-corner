"""Explicit-ID import and ownership remapping for a disposable rehearsal."""
from pathlib import Path
from uuid import UUID

from sqlalchemy import create_engine, text

from app.extensions import db
from app.ownership import Owned
from scripts.cloud_backup import SCHEMA, fail, source_dsn


def import_fixture(source, target, owner_map):
    """Import one synthetic SQLite fixture into a verified empty staging schema."""
    source_dsn(target.url.render_as_string(hide_password=False))
    source = Path(source)
    if source.name != "stage6-synthetic.test.db" or source.is_symlink() or not source.is_file():
        fail("Only the synthetic Stage 6 SQLite fixture is accepted.")
    source = source.resolve()
    engine = create_engine(f"sqlite:///file:{source.as_posix()}?mode=ro&uri=true")
    models = {mapper.local_table.name: mapper.class_ for mapper in db.Model.registry.mappers}
    ordered = db.metadata.sorted_tables
    allowed = {UUID(str(owner)) for owner in owner_map.values()}
    if len(owner_map) != 2 or len(allowed) != 2:
        fail("The rehearsal requires two distinct owners.")
    counts = {}
    try:
        with engine.connect() as local, target.begin() as remote:
            remote.execute(text("SELECT pg_advisory_xact_lock(6032718)"))
            remote.execute(text(f"SET LOCAL search_path TO {SCHEMA}"))
            if remote.execute(text("SELECT version_num FROM alembic_version")).scalar_one() != "d63fd82b501a":
                fail("Unexpected staging revision.")
            if any(remote.execute(text(f'SELECT EXISTS (SELECT FROM "{table.name}")')).scalar_one()
                   for table in ordered):
                fail("The rehearsal namespace must start empty.")
            for table in ordered:
                records = [dict(row) for row in local.execute(table.select()).mappings()]
                counts[table.name] = len(records)
                if issubclass(models[table.name], Owned):
                    for row in records:
                        row["user_id"] = owner_map[row["user_id"]]
                if records:
                    remote.execute(table.insert(), records)
                    last = max(row["id"] for row in records)
                    sequence = remote.execute(text(
                        "SELECT pg_get_serial_sequence(:table, 'id')"
                    ), {"table": f"{SCHEMA}.{table.name}"}).scalar_one()
                    if sequence:
                        # ALTER SEQUENCE RESTART is transactional, including on rollback.
                        name = remote.execute(text(
                            "SELECT relname FROM pg_class WHERE oid = CAST(:sequence AS regclass)"
                        ), {"sequence": sequence}).scalar_one()
                        safe_name = remote.dialect.identifier_preparer.quote_identifier(name)
                        remote.execute(text(f"ALTER SEQUENCE {SCHEMA}.{safe_name} RESTART WITH {last + 1}"))
            for table in ordered:
                if remote.execute(text(f'SELECT count(*) FROM "{table.name}"')).scalar_one() != counts[table.name]:
                    fail("Imported table counts do not match the fixture.")
    finally:
        engine.dispose()
    return counts


def remap_restored_owner(connection, old, new):
    """Change an owner only inside the isolated local recovery database."""
    old, new = UUID(str(old)), UUID(str(new))
    parts = connection.engine.url
    if (parts.host != "127.0.0.1" or not parts.database.startswith("jc_rehearsal_")
            or parts.port in (None, 5432) or old == new):
        fail("Ownership remapping requires a disposable local restore and distinct UUIDs.")
    tables = [table for table in db.metadata.sorted_tables if "user_id" in table.c]
    connection.execute(text(f"SET LOCAL search_path TO {SCHEMA}"))
    if any(connection.execute(table.select().where(table.c.user_id == new).limit(1)).first()
           for table in tables):
        fail("The destination owner already owns records.")
    counts = {}
    for table in tables:
        # An identity change must preserve the original modification times and search ranking.
        unchanged = {column.name: column for column in table.c if column.onupdate is not None}
        result = connection.execute(
            table.update().where(table.c.user_id == old).values(user_id=new, **unchanged)
        )
        counts[table.name] = result.rowcount
    return counts


def restored_object_paths(manifest, owner_map):
    """Plan equivalent keys for bytes to be uploaded by each restored identity."""
    owners = {str(UUID(str(old))): str(UUID(str(new))) for old, new in owner_map.items()}
    paths = {}
    for entry in manifest["objects"]:
        owner, leaf = entry["name"].split("/")
        paths[entry["name"]] = f"{owners.get(owner, owner)}/{leaf}"
    if len(set(paths.values())) != len(paths):
        fail("Ownership mapping would collide with existing Storage keys.")
    return paths
