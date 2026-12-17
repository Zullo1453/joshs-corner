"""Verify Auth recreation against a Stage 6 package in an isolated local restore."""
import hashlib
import json
import logging
import os
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import Request, build_opener
from uuid import UUID, uuid4

import psycopg
from flask import g
from psycopg import sql
from psycopg.conninfo import make_conninfo
from sqlalchemy import create_engine

from app import create_app
from app.auth import NoRedirect, verify
from app.extensions import db
from app.search import UniversalSearchService
from app.supabase_storage import SupabaseStorageBackend
from scripts import cloud_backup as backup
from scripts.cloud_cutover import remap_restored_owner
from scripts.rehearse_cloud_recovery import logins, prepare_target, rls_counts, settings, url

ORIGIN = f"https://{backup.PROJECT}.supabase.co"


def auth_request(path, key, method, payload=None, bearer=None):
    headers = {"apikey": key, "Content-Type": "application/json"}
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    request = Request(ORIGIN + "/auth/v1/" + path, headers=headers, method=method,
                      data=json.dumps(payload).encode() if payload is not None else None)
    try:
        with build_opener(NoRedirect()).open(request, timeout=15) as response:
            return response.status, json.loads(response.read(262144) or b"{}")
    except HTTPError as error:
        with error:
            return error.code, {}


def configuration(root):
    private = settings(root / ".env")
    recovery = settings(root / "backups/cloud-stage6-tools/.env.identity-recovery")
    stage = settings(Path(os.environ["JC_STAGE6_STAGING_ENV"]))
    admin_key = recovery.get("JC_STAGE6_AUTH_ADMIN_KEY", "")
    if not admin_key.startswith("sb_secret_"):
        raise RuntimeError("A staging Auth admin key is required.")
    return private, stage["SUPABASE_PUBLISHABLE_KEY"], admin_key


def run(root, package):
    private, publishable, admin_key = configuration(root)
    tools = root / "backups/cloud-stage6-tools"
    pg_restore = str(tools / "pgsql/bin/pg_restore.exe")
    manifest = backup.validate(package, pg_restore)
    assert manifest["object_count"] == 2
    admin = make_conninfo(host="127.0.0.1", port=55467, user="jc_rehearsal", dbname="postgres",
                         sslmode="disable", password=(tools / "rehearsal.pgpassword").read_text())
    request_password = token_urlsafe(32)
    target = prepare_target(admin, request_password)
    database = psycopg.conninfo.conninfo_to_dict(target)["dbname"]
    request_url = url(make_conninfo(target, user="jc_request", password=request_password))
    engine = create_engine(url(target), hide_parameters=True)
    email = f"jc-stage6-{uuid4().hex}@example.com"
    created = set()
    objects = []
    stage = "restore"

    def create_user(password):
        status, response = auth_request("admin/users", admin_key, "POST", {
            "email": email, "password": password, "email_confirm": True,
        })
        assert status in (200, 201), f"Auth create HTTP {status}"
        subject = UUID(response["id"])
        created.add(subject)
        assert response["email"].casefold() == email
        return subject

    def delete_user(subject):
        status, _ = auth_request(f"admin/users/{subject}", admin_key, "DELETE")
        assert status in (200, 204, 404), f"Auth retire HTTP {status}"
        created.discard(subject)

    def app_for(owner, other, cache):
        return create_app(dict(SQLALCHEMY_DATABASE_URI=request_url, SECRET_KEY=token_urlsafe(48),
                               JC_AUTH_MODE="supabase", SUPABASE_URL=ORIGIN,
                               SUPABASE_PUBLISHABLE_KEY=publishable,
                               JC_ALLOWED_SUBJECTS=f"{owner},{other}", SESSION_COOKIE_SECURE=True,
                               SUPABASE_STORAGE_BUCKET=backup.BUCKET,
                               ATTACHMENT_STORAGE="supabase", SERVER_EPHEMERAL_CACHE_DIR=cache))

    def with_credentials(password):
        return dict(private, STAGE3_USER_A_EMAIL=email, STAGE3_USER_A_PASSWORD=password)

    def token_for(app, client, expected):
        token = client.get_cookie("__Host-jc-access").value
        with app.test_request_context(base_url="https://localhost"):
            verify(token)
            assert g.verified_subject == expected
        return token

    def query(app, client, term):
        with app.test_request_context(base_url="https://localhost"):
            verify(client.get_cookie("__Host-jc-access").value)
            results, errors = UniversalSearchService().search(term)
            assert not errors
            return [result.public() for result in results]

    try:
        backup.restore_database(package, target, pg_restore)
        archived = {}
        with psycopg.connect(target) as conn:
            for owner, note_id, title, file_id, filename in conn.execute(
                f"SELECT n.user_id,n.id,n.title,a.id,a.stored_filename FROM {backup.SCHEMA}.note n "
                f"JOIN {backup.SCHEMA}.attachment a ON a.owner_id=n.id AND a.user_id=n.user_id "
                "WHERE a.owner_type='note'"
            ):
                archived[owner] = (note_id, title, file_id, filename)
        status, other_identity = auth_request("token?grant_type=password", publishable, "POST", {
            "email": private["STAGE3_USER_B_EMAIL"], "password": private["STAGE3_USER_B_PASSWORD"],
        })
        assert status == 200
        other = UUID(other_identity["user"]["id"])
        original, = archived.keys() - {other}
        assert other in archived and len(archived) == 2
        note, title, attachment, filename = archived[original]
        item, = [item for item in manifest["objects"] if item["name"] == f"{original}/{filename}"]
        bytes_ = (package / backup.file_key(item["name"])).read_bytes()
        old_password, new_password = token_urlsafe(32), token_urlsafe(32)
        stage = "create disposable source identity"
        old = create_user(old_password)
        with engine.begin() as conn:
            assert set(remap_restored_owner(conn, original, old).values()) == {1}
        with TemporaryDirectory() as cache:
            cache = Path(cache)
            old_app = app_for(old, other, cache)
            old_client, other_client = logins(old_app, with_credentials(old_password))
            old_token = token_for(old_app, old_client, old)
            token_for(old_app, other_client, other)
            old_storage = SupabaseStorageBackend(ORIGIN, publishable, backup.BUCKET, old, old_token)
            old_storage.write(filename, bytes_)
            objects.append(old_storage)
            assert old_storage.read(filename) == bytes_
            before = query(old_app, old_client, title)
            assert before and not query(old_app, other_client, title)
            expected = rls_counts(target, [old, other])

            stage = "retire source and recreate account"
            old_storage.delete(filename)
            objects.remove(old_storage)
            delete_user(old)
            fresh = create_user(new_password)
            assert fresh not in (old, original, other)
            assert auth_request("token?grant_type=password", publishable, "POST", {
                "email": email, "password": old_password,
            })[0] in (400, 401)

            stage = "remap preserved records and re-upload archived bytes"
            with engine.begin() as conn:
                assert set(remap_restored_owner(conn, old, fresh).values()) == {1}
            fresh_app = app_for(fresh, other, cache)
            fresh_client, other_client = logins(fresh_app, with_credentials(new_password))
            fresh_token = token_for(fresh_app, fresh_client, fresh)
            storage = SupabaseStorageBackend(ORIGIN, publishable, backup.BUCKET, fresh, fresh_token)
            storage.write(filename, bytes_)
            objects.append(storage)
            assert hashlib.sha256(storage.read(filename)).hexdigest() == item["sha256"]
            status, _ = auth_request("user", publishable, "GET", bearer=fresh_token)
            assert status == 200
            base = "https://localhost"
            assert fresh_client.get(f"/notes/detail/{note}", base_url=base).status_code == 200
            reply = fresh_client.get(f"/attachments/{attachment}", base_url=base)
            assert reply.status_code == 200 and reply.mimetype == item["content_type"]
            assert hashlib.sha256(reply.data).hexdigest() == item["sha256"]
            assert query(fresh_app, fresh_client, title) == before
            assert not query(fresh_app, other_client, title)
            assert other_client.get(f"/attachments/{attachment}", base_url=base).status_code == 404
            assert fresh_client.get(f"/notes/detail/{archived[other][0]}", base_url=base).status_code == 404
            assert rls_counts(target, [fresh, other]) == expected
            retired_client = fresh_app.test_client()
            retired_client.set_cookie("__Host-jc-access", old_token)
            assert retired_client.get(f"/attachments/{attachment}", base_url=base).status_code == 302
            with psycopg.connect(target) as conn:
                conn.execute("SELECT set_config('request.jwt.claims', %s, true)", (json.dumps({"sub": str(old)}),))
                conn.execute("SET LOCAL ROLE authenticated")
                conn.execute(f"SET LOCAL search_path TO {backup.SCHEMA}")
                for table in db.metadata.sorted_tables:
                    assert conn.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table.name))).fetchone() == (0,)
            source = backup.source_dsn(private["STAGE2B_DIRECT_DATABASE_URL"])
            with psycopg.connect(source) as conn:
                observed = backup.storage_inventory(conn)
            assert not any(row[0] == f"{old}/{filename}" for row in observed)
            assert any(row[:4] == (f"{fresh}/{filename}", str(fresh), item["content_type"], item["size"])
                       for row in observed)
            print(f"Synthetic Auth remap {old} -> {fresh}. Search, RLS, and Storage SHA-256 matched.")
    except Exception as error:
        print(f"Identity rehearsal failed during {stage} ({type(error).__name__}).")
        raise
    finally:
        for storage in objects:
            storage.delete(filename)
        for subject in sorted(created):
            delete_user(subject)
        engine.dispose()
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(database)))
        print("Disposable accounts, test objects, and local restored database cleaned up.")


if __name__ == "__main__":
    import sys
    logging.disable(logging.CRITICAL)
    try:
        run(Path(os.environ["JC_STAGE6_LOCAL_PROJECT"]), Path(sys.argv[1]))
    except Exception as error:
        from traceback import extract_tb
        print(type(error).__name__, [(Path(f.filename).name, f.lineno) for f in extract_tb(error.__traceback__)])
        raise SystemExit(1) from None
