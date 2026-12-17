"""End-to-end Stage 6 rehearsal using generated data and the two staging accounts."""
import hashlib
import json
import logging
import os
import tempfile
from io import BytesIO
from pathlib import Path
from urllib.parse import quote
from uuid import UUID, uuid4

import psycopg
from flask import g
from PIL import Image
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from sqlalchemy import create_engine, text

from app import create_app
from app.extensions import db
from app.search import UniversalSearchService
from app.supabase_storage import SupabaseStorageBackend
from scripts import cloud_backup as backup
from scripts.cloud_cutover import import_fixture, remap_restored_owner, restored_object_paths
from tests.stage3_fixtures import records
from wsgi import staging_app


def settings(path):
    return {key.strip(): value.strip().strip("'\"") for line in path.read_text("utf-8-sig").splitlines()
            if not line.lstrip().startswith("#") and "=" in line for key, value in [line.split("=", 1)]}


def url(dsn):
    p = conninfo_to_dict(dsn)
    return (f"postgresql+psycopg://{quote(p['user'], safe='')}:{quote(p['password'], safe='')}"
            f"@{p['host']}:{p.get('port', 5432)}/{p['dbname']}?sslmode={p.get('sslmode', 'require')}")


def logins(app, private):
    clients = []
    for letter in ("A", "B"):
        client = app.test_client()
        base = "https://localhost"
        page = client.get("/login", base_url=base)
        import re
        csrf = re.search(rb'name="csrf_token" value="([^"]+)"', page.data)[1].decode()
        response = client.post("/login", base_url=base, headers={"Referer": base + "/login"}, data={
            "csrf_token": csrf, "email": private[f"STAGE3_USER_{letter}_EMAIL"],
            "password": private[f"STAGE3_USER_{letter}_PASSWORD"],
        })
        assert response.status_code == 303
        clients.append(client)
    return clients


def fixture(path, labels, images):
    app = create_app({"SQLALCHEMY_DATABASE_URI": f"sqlite:///{path.as_posix()}",
                      "JC_AUTH_MODE": "trusted_local"})
    owners = [uuid4(), uuid4()]
    ids = []
    with app.app_context():
        db.create_all()
        for index, owner in enumerate(owners):
            batch = records(labels[index])
            from app.models import Note, Attachment
            note = next(row for row in batch if isinstance(row, Note))
            attachment = next(row for row in batch if isinstance(row, Attachment))
            with app.test_request_context():
                app.config["JC_AUTH_MODE"] = "supabase"
                g.verified_subject = owner
                db.session.add_all(batch)
                db.session.flush()
                attachment.stored_filename, data = images[index]
                attachment.file_size = len(data)
                attachment.width = attachment.height = 2
                attachment.owner_type = "note"
                attachment.owner_id = note.id
                attachment.draft_token = None
                note.body = f'<p>{labels[index]}</p><img src="/attachments/{attachment.id}">'
                ids.append((note.id, attachment.id))
                db.session.commit()
            app.config["JC_AUTH_MODE"] = "trusted_local"
    return owners, ids


def scan(connection):
    connection.exec_driver_sql("SET LOCAL TIME ZONE 'UTC'")
    result = {}
    for table in db.metadata.sorted_tables:
        compiled = text(f'SELECT to_jsonb(t)::text FROM {backup.SCHEMA}."{table.name}" t ORDER BY id')
        lines = "\n".join(connection.execute(compiled).scalars())
        result[table.name] = hashlib.sha256(lines.encode()).hexdigest()
    return result


def inspect_app(app, clients, labels, ids, data):
    observed = []
    for i, client in enumerate(clients):
        own_note, own_file = ids[i]
        foreign_note, foreign_file = ids[1-i]
        base = "https://localhost"
        for path in ("/", "/journal/", "/notes/", "/todos/", "/todos/projects", "/deadlines",
                     "/upcoming", "/lists/", "/lists/templates", "/gym", "/gym/runs",
                     "/games/", "/watchlist/", "/reading/", "/automations"):
            assert client.get(path, base_url=base).status_code == 200, path
        assert client.get(f"/notes/detail/{own_note}", base_url=base).status_code == 200
        assert client.get(f"/notes/detail/{foreign_note}", base_url=base).status_code == 404
        assert client.get(f"/attachments/{own_file}", base_url=base).data == data[i][1]
        assert client.get(f"/attachments/{foreign_file}", base_url=base).status_code == 404
        with app.test_request_context(base_url=base):
            from app.auth import verify
            verify(client.get_cookie("__Host-jc-access").value)
            observations = {}
            for term in ("StageSix", labels[i], labels[1-i]):
                results, errors = UniversalSearchService().search(term)
                assert not errors and (len(results) == 0 if term == labels[1-i] else len(results) > 0)
                observations[term] = [r.public() for r in results]
            observed.append(observations)
    return observed


def rls_counts(dsn, subjects):
    observed = []
    with psycopg.connect(dsn) as conn:
        for owner in subjects:
            with conn.transaction(force_rollback=True):
                conn.execute("SELECT set_config('request.jwt.claims', %s, true)", (
                    json.dumps({"sub": str(owner), "role": "authenticated"}),))
                conn.execute("SET LOCAL ROLE authenticated")
                conn.execute(f"SET LOCAL search_path TO {backup.SCHEMA}")
                counts = {table.name: conn.execute(f'SELECT count(*) FROM "{table.name}"').fetchone()[0]
                          for table in db.metadata.sorted_tables}
                assert set(counts.values()) == {1}
                observed.append(counts)
    return observed


def prepare_target(admin, request_role):
    database = "jc_rehearsal_" + uuid4().hex[:12]
    with psycopg.connect(admin, autocommit=True) as conn:
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname='authenticated'").fetchone():
            conn.execute("CREATE ROLE authenticated NOLOGIN")
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname='jc_request'").fetchone():
            conn.execute("CREATE ROLE jc_request LOGIN NOINHERIT NOBYPASSRLS")
        from psycopg import sql
        conn.execute(sql.SQL("ALTER ROLE jc_request PASSWORD {}").format(sql.Literal(request_role)))
        conn.execute("GRANT authenticated TO jc_request")
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
    target = make_conninfo(admin, dbname=database)
    with psycopg.connect(target) as conn:
        conn.execute("CREATE SCHEMA auth")
        conn.execute("""CREATE FUNCTION auth.uid() RETURNS uuid LANGUAGE sql STABLE AS $$
                     SELECT (nullif(current_setting('request.jwt.claims', true), '')::jsonb->>'sub')::uuid $$""")
        conn.execute("GRANT USAGE ON SCHEMA auth TO authenticated")
    return target


def main():
    logging.disable(logging.CRITICAL)
    base = Path(os.environ["JC_STAGE6_TOOLS"])
    project = Path(os.environ["JC_STAGE6_LOCAL_PROJECT"])
    work = Path(os.environ["JC_STAGE6_ARCHIVE"])
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    private = settings(project / ".env")
    config = settings(Path(os.environ["JC_STAGE6_STAGING_ENV"]))
    dsn = backup.source_dsn(private["STAGE2B_DIRECT_DATABASE_URL"])
    pg = create_engine(url(dsn), hide_parameters=True)
    key = config["SUPABASE_PUBLISHABLE_KEY"]
    subjects = [UUID(value) for value in config["JC_ALLOWED_SUBJECTS"].split(",")]
    stage_url = config["STAGE3_REQUEST_DATABASE_URL"] + "?sslmode=require"
    runtime = dict(config, DATABASE_URL=stage_url,
                   SUPABASE_URL=f"https://{backup.PROJECT}.supabase.co", SUPABASE_STORAGE_BUCKET="attachments")
    staging = staging_app(runtime)
    clients = logins(staging, private)
    by_subject = {}
    from app.auth import verify
    for client in clients:
        with staging.test_request_context(base_url="https://localhost"):
            verify(client.get_cookie("__Host-jc-access").value)
            by_subject[g.verified_subject] = g.verified_access_token
    assert set(by_subject) == set(subjects)
    subjects = list(by_subject)
    with psycopg.connect(dsn) as conn:
        revision, counts = backup.catalog(conn)
        assert revision == "d63fd82b501a" and sum(counts.values()) == 1 and not backup.storage_inventory(conn)
    print("Verified empty staging source and both synthetic Auth accounts.", flush=True)

    labels = ["StageSixAlpha" + uuid4().hex[:8], "StageSixBeta" + uuid4().hex[:8]]
    images = []
    for i in range(2):
        image = BytesIO()
        Image.new("RGBA", (2, 2), (32, 100 * i, 220, 127)).save(image, format="PNG")
        images.append((uuid4().hex + ".png", image.getvalue()))
    bin_path = base / "pgsql/bin"
    dump, restore = (str(bin_path / (name + ".exe")) for name in ("pg_dump", "pg_restore"))
    uploaded = []
    imported = False
    try:
        with tempfile.TemporaryDirectory(prefix="synthetic-", dir=work) as tmp:
            path = Path(tmp) / "stage6-synthetic.test.db"
            old, ids = fixture(path, labels, images)
            with (path.parent / ".source-frozen").open("x"):
                uploads = path.parent / "uploads"
                uploads.mkdir()
                for filename, data in images:
                    (uploads / filename).write_bytes(data)
                for owner, (filename, data) in zip(subjects, images):
                    storage = SupabaseStorageBackend(runtime["SUPABASE_URL"], key, "attachments",
                                                    owner, by_subject[owner])
                    storage.write(filename, (uploads / filename).read_bytes())
                    uploaded.append((storage, filename))
                counts = import_fixture(path, pg, dict(zip(old, subjects)))
                imported = True
                assert len(counts) == 33 and set(counts.values()) == {2}
            before = rls_counts(dsn, subjects)
            search = inspect_app(staging, clients, labels, ids, images)
            with pg.connect() as conn:
                hashes = scan(conn)
            with psycopg.connect(dsn) as conn, conn.transaction(force_rollback=True):
                generated, = conn.execute(
                    f"INSERT INTO {backup.SCHEMA}.note (user_id,title,body,is_favourite,created_at,updated_at) "
                    "VALUES (%s,'synthetic sequence check','',false,now(),now()) RETURNING id",
                    (subjects[0],),
                ).fetchone()
                assert generated > max(note for note, _ in ids)
            print("SQLite import, all 33 table counts, ID sequences, source Search and Storage passed.", flush=True)
            with backup.archive_lock(work):
                package = backup.capture(work / "rolling", dsn, os.environ["JC_STAGE6_DEPLOYED_COMMIT"],
                                         {str(k): v for k, v in by_subject.items()}, key, dump, restore)
                backup.retain(package, work, restore)
            manifest = backup.validate(package, restore)
            print(f"Package validated: {package.name}, {manifest['object_count']} files.", flush=True)
            admin = make_conninfo(host="127.0.0.1", port=55467, user="jc_rehearsal", dbname="postgres",
                                  sslmode="disable", password=(base / "rehearsal.pgpassword").read_text())
            request_password = uuid4().hex + uuid4().hex
            target = prepare_target(admin, request_password)
            backup.restore_database(package, target, restore)
            import shutil
            objects = Path(tmp) / "restored-object-store"
            shutil.copytree(package / "storage/attachments", objects)
            for item in manifest["objects"]:
                restored = objects / item["name"]
                assert backup.file_metadata(restored) == {"size": item["size"], "sha256": item["sha256"]}
            restored_app = create_app(dict(
                SQLALCHEMY_DATABASE_URI=url(make_conninfo(target, user="jc_request", password=request_password)),
                SECRET_KEY=uuid4().hex + uuid4().hex, JC_AUTH_MODE="supabase",
                SUPABASE_URL=runtime["SUPABASE_URL"], SUPABASE_PUBLISHABLE_KEY=key,
                JC_ALLOWED_SUBJECTS=config["JC_ALLOWED_SUBJECTS"], SESSION_COOKIE_SECURE=True,
                SUPABASE_STORAGE_BUCKET="attachments", ATTACHMENT_STORAGE="supabase",
                SERVER_EPHEMERAL_CACHE_DIR=Path(tmp) / "cache",
            ))
            restored_clients = logins(restored_app, private)
            assert before == rls_counts(target, subjects)
            target_pg = create_engine(url(target), hide_parameters=True)
            with target_pg.connect() as conn:
                restored_hashes = scan(conn)
                matches = [name for name, digest in hashes.items() if digest != restored_hashes[name]]
                assert not matches, f"Restored table differences: {matches}"
            # Replace only the generated test keys using the recovered bytes
            # so the restored attachment route uses real private Storage.
            for storage, filename in uploaded:
                storage.delete(filename)
                stored = objects / str(storage.subject) / filename
                storage.write(filename, stored.read_bytes())
                assert hashlib.sha256(storage.read(filename)).hexdigest() == backup._checksum(stored)
            assert inspect_app(restored_app, restored_clients, labels, ids, images) == search
            new = uuid4()
            with target_pg.begin() as conn:
                counts = remap_restored_owner(conn, subjects[0], new)
                assert set(counts.values()) == {1}
            assert rls_counts(target, [new, subjects[1]]) == before
            paths = restored_object_paths(manifest, {subjects[0]: new})
            for old_path, new_path in paths.items():
                if old_path != new_path:
                    destination = objects / new_path
                    destination.parent.mkdir()
                    (objects / old_path).rename(destination)
                    expected = next(item for item in manifest["objects"] if item["name"] == old_path)
                    assert backup.file_metadata(destination)["sha256"] == expected["sha256"]
            with psycopg.connect(target) as conn:
                with conn.transaction(force_rollback=True):
                    conn.execute("SELECT set_config('request.jwt.claims', %s, true)", (
                        json.dumps({"sub": str(subjects[0]), "role": "authenticated"}),))
                    conn.execute("SET LOCAL ROLE authenticated")
                    conn.execute(f"SET LOCAL search_path TO {backup.SCHEMA}")
                    for table in db.metadata.sorted_tables:
                        assert conn.execute(f'SELECT count(*) FROM "{table.name}"').fetchone()[0] == 0
            target_pg.dispose()
            print("Restore matched 33 table hashes, both owner counts, Search results and rendered files. UUID and file-key remap passed.", flush=True)
    finally:
        if imported:
            with pg.begin() as conn:
                conn.execute(text("SELECT pg_advisory_xact_lock(6032718)"))
                conn.execute(text(f"SET LOCAL search_path TO {backup.SCHEMA}"))
                # Every imported row was mapped to the two staging-only users.
                # Abort cleanup if any unrelated writes changed the fixture.
                for table in db.metadata.sorted_tables:
                    count = conn.execute(text(f'SELECT count(*) FROM "{table.name}"')).scalar_one()
                    assert count == 2, "Staging changed during rehearsal; inspect before cleanup."
                from app.models import Note
                observed = set(conn.execute(Note.__table__.select().with_only_columns(
                    Note.__table__.c.title, Note.__table__.c.user_id
                )).tuples())
                assert observed == set(zip(labels, subjects)), "Staging fixture ownership changed."
                for table in reversed(db.metadata.sorted_tables):
                    conn.execute(table.delete().where(table.c.id.in_([1, 2])))
        for storage, name in uploaded:
            storage.delete(name)
        with psycopg.connect(dsn) as conn:
            assert sum(backup.catalog(conn)[1].values()) == 1 and not backup.storage_inventory(conn)
        pg.dispose()
        print("Staging fixture and uploaded images removed; authoritative localhost was not used.", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        import traceback
        frames = traceback.extract_tb(error.__traceback__)
        for frame in frames:
            print(f"{Path(frame.filename).name}:{frame.lineno} in {frame.name}")
        print(type(error).__name__)
        if isinstance(error, AssertionError) and str(error).startswith("Restored table differences:"):
            print(error)
        raise SystemExit(1) from None
