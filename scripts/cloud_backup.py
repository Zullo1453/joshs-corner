"""Independent logical backup of the Josh's Corner staging application."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote
from uuid import UUID, uuid4

import psycopg
from psycopg import conninfo, sql

from app.auth import NoRedirect
from app.backup import _checksum
from app.supabase_storage import MAX_CLOUD_IMAGE, NAME
from urllib.request import Request, build_opener

PROJECT = "chgcxieqrldwyicunxjv"
SCHEMA = "joshs_corner_stage2b"
PRODUCTION_PROJECT = "zaawxeowdnpcjvdfkviy"
PRODUCTION_SCHEMA = "joshs_corner_production"
BUCKET = "attachments"
DUMP = "database/application.dump"
FORMAT = 1
PACKAGE = re.compile(r"jc-cloud-\d{8}T\d{12}Z-[a-f0-9]{8}")
HEX = re.compile(r"[a-f0-9]{64}")


class BackupError(ValueError):
    pass


def fail(message):
    raise BackupError(message)


def command(tool, *args, env=None, output=False):
    result = subprocess.run(
        [tool, *args], env=env, stdout=subprocess.PIPE if output else subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, check=False, timeout=1800,
    )
    if result.returncode:
        fail(f"{Path(tool).name} failed (exit {result.returncode}).")
    return result.stdout if output else None


def pg_environment(dsn):
    parts = conninfo.conninfo_to_dict(dsn.replace("postgresql+psycopg://", "postgresql://", 1))
    names = dict(host="PGHOST", port="PGPORT", user="PGUSER", password="PGPASSWORD",
                 dbname="PGDATABASE", sslmode="PGSSLMODE", sslrootcert="PGSSLROOTCERT",
                 connect_timeout="PGCONNECT_TIMEOUT")
    if set(parts) - names.keys():
        fail("Unsupported connection options.")
    env = {key: value for key, value in os.environ.items() if not key.startswith("PG")}
    env.update({names[key]: value for key, value in parts.items()})
    return env


def source_dsn(value, *, production=False):
    project = PRODUCTION_PROJECT if production else PROJECT
    parts = conninfo.conninfo_to_dict(value.replace("postgresql+psycopg://", "postgresql://", 1))
    if set(parts) - {"host", "port", "user", "password", "dbname", "sslmode", "sslrootcert", "connect_timeout"}:
        fail("Unsupported connection options.")
    host, user = parts.get("host"), parts.get("user")
    if parts.get("dbname") != "postgres" or (host, user, parts.get("port", "5432")) not in (
        (f"db.{project}.supabase.co", "postgres", "5432"),
        (host, f"postgres.{project}", "5432"),
    ) or not (
        host == f"db.{project}.supabase.co" or re.fullmatch(r"[a-z0-9-]+\.pooler\.supabase\.com", host or "")
    ) or not parts.get("password"):
        fail("Use the selected project direct or session-pooler database login.")
    parts["sslmode"] = parts.get("sslmode", "require")
    if parts["sslmode"] not in ("require", "verify-full"):
        fail("A TLS connection is required.")
    if production:
        parts["sslmode"] = "verify-full"
        parts["sslrootcert"] = str(Path(__file__).resolve().parents[1] / "app/data/supabase-production-ca.crt")
    parts.setdefault("connect_timeout", "10")
    return conninfo.make_conninfo(**parts)


def file_key(name):
    owner, separator, leaf = name.partition("/")
    if not separator or str(UUID(owner)) != owner or not NAME.fullmatch(leaf):
        fail("Storage object path cannot be represented safely.")
    return f"storage/{BUCKET}/{owner}/{leaf}"


def catalog(conn, schema=SCHEMA):
    rows = conn.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = %s ORDER BY tablename", (schema,)
    ).fetchall()
    counts = {}
    for (name,) in rows:
        table = sql.Identifier(schema, name)
        counts[name] = conn.execute(sql.SQL("SELECT count(*) FROM {}").format(table)).fetchone()[0]
    revision, = conn.execute(sql.SQL("SELECT version_num FROM {}").format(
        sql.Identifier(schema, "alembic_version"))).fetchone()
    return revision, counts


def storage_inventory(conn):
    bucket = conn.execute("SELECT public FROM storage.buckets WHERE id = %s", (BUCKET,)).fetchone()
    if bucket != (False,):
        fail("Expected the private attachments bucket.")
    entries = conn.execute(
        """SELECT name, owner_id, metadata->>'mimetype', (metadata->>'size')::bigint,
                  version::text, updated_at
           FROM storage.objects WHERE bucket_id = %s ORDER BY name""", (BUCKET,),
    ).fetchall()
    for name, owner, mime, size, _, _ in entries:
        file_key(name)
        if name.split("/")[0] != owner or mime != (
            "image/png" if name.endswith(".png") else "image/webp"
        ) or type(size) is not int or not 0 < size <= MAX_CLOUD_IMAGE:
            fail("Unexpected Storage object ownership, content type, or size.")
    return entries


def attachment_inventory(conn, schema=SCHEMA):
    return conn.execute(sql.SQL(
        "SELECT user_id::text, stored_filename, mime_type, file_size, draft_token, owner_type "
        "FROM {} ORDER BY id"
    ).format(sql.Identifier(schema, "attachment"))).fetchall()


def reconcile(attachments, objects):
    metadata = {(f"{owner}/{filename}", mime, size) for owner, filename, mime, size, _, _ in attachments}
    stored = {(name, mime, size) for name, _, mime, size, _, _ in objects}
    if metadata != stored or len(metadata) != len(attachments) or any(
        draft is None and kind == "draft" for _, _, _, _, draft, kind in attachments
    ):
        fail("Attachment records and Storage inventory differ. Resolve pending deletes or orphaned files first.")


def storage_download(name, owner, mime, size, tokens, key, project=PROJECT):
    token = tokens.get(owner)
    if not token:
        fail("A Storage read token is required for each object owner.")
    url = f"https://{project}.supabase.co/storage/v1/object/authenticated/{BUCKET}/{quote(name, safe='/')}"
    request = Request(url, headers={"apikey": key, "Authorization": "Bearer " + token})
    with build_opener(NoRedirect()).open(request, timeout=20) as response:
        data = response.read(size + 1)
        if len(data) != size or response.headers.get_content_type() != mime:
            fail("Storage response did not match its catalog entry.")
        return data


def validate(root, pg_restore="pg_restore"):
    root = Path(root)
    manifest_path = root / "manifest.json"
    checksum_path = root / "manifest.sha256"
    if any(path.is_symlink() for path in (root, manifest_path, checksum_path)):
        fail("Backup packages cannot contain links.")
    if checksum_path.read_text("ascii").strip() != _checksum(manifest_path):
        fail("Manifest checksum mismatch.")
    m = json.loads(manifest_path.read_text("utf-8"))
    target = (m["project"], m["environment"], m["schema"])
    if (m["format"] != FORMAT or target not in {
            (PROJECT, "staging", SCHEMA), (PRODUCTION_PROJECT, "production-readiness", PRODUCTION_SCHEMA),
            (PRODUCTION_PROJECT, "production", PRODUCTION_SCHEMA)}
            or (target[1] == "production-readiness" and (m["object_count"] or any(
                count for name, count in m["table_counts"].items() if name != "alembic_version")))
            or m["bucket"] != BUCKET or m["validation"] != "passed"
            or not re.fullmatch(r"[a-f0-9]{40}", m["git_commit"])
            or not re.fullmatch(r"[a-f0-9]{12}", m["revision"])
            or datetime.fromisoformat(m["created_at"]).utcoffset() != timezone.utc.utcoffset(None)
            or m["table_counts"].get("alembic_version") != 1
            or any(type(n) is not int or n < 0 for n in m["table_counts"].values())):
        fail("Invalid backup metadata.")
    files = {DUMP: m["dump"]}
    for entry in m["objects"]:
        path = file_key(entry["name"])
        if path in files or entry["content_type"] != (
            "image/png" if path.endswith(".png") else "image/webp"
        ) or not 0 < entry["size"] <= MAX_CLOUD_IMAGE:
            fail("Invalid Storage metadata.")
        files[path] = entry
    if (m["object_count"] != len(m["objects"])
            or m["object_bytes"] != sum(o["size"] for o in m["objects"])
            or m["table_counts"].get("attachment") != len(m["objects"])):
        fail("Invalid object totals.")
    items = list(root.rglob("*"))
    if any(p.is_symlink() or p.is_junction() for p in items):
        fail("Backup packages cannot contain links.")
    seen = {p.relative_to(root).as_posix() for p in items if p.is_file()}
    if seen != set(files) | {"manifest.json", "manifest.sha256"}:
        fail("Unexpected or missing backup files.")
    for name, entry in files.items():
        path = root / name
        if (type(entry["size"]) is not int or entry["size"] < 1 or path.stat().st_size != entry["size"]
                or not HEX.fullmatch(entry["sha256"]) or _checksum(path) != entry["sha256"]):
            fail("Backup file checksum or size mismatch.")
    archive = root / DUMP
    toc = command(pg_restore, "--list", str(archive), output=True).decode("utf-8", "replace")
    schema = m["schema"]
    if f" SCHEMA - {schema} " not in toc or f" TABLE DATA {schema} alembic_version " not in toc:
        fail("The application schema or migration data is missing from the archive.")
    command(pg_restore, "--file", os.devnull, str(archive))
    return m


def file_metadata(path):
    return {"size": path.stat().st_size, "sha256": _checksum(path)}


def capture(root, dsn, git_commit, tokens, publishable_key, pg_dump="pg_dump", pg_restore="pg_restore", *, production=False, readiness=True):
    if not production and not readiness:
        fail("Select the production backup target explicitly.")
    schema = PRODUCTION_SCHEMA if production else SCHEMA
    project = PRODUCTION_PROJECT if production else PROJECT
    if not re.fullmatch(r"[a-f0-9]{40}", git_commit):
        fail("Use the exact application commit from the deployment metadata.")
    dsn = source_dsn(dsn, production=production)
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    now = datetime.now(timezone.utc)
    package = root / (now.strftime("jc-cloud-%Y%m%dT%H%M%S%fZ-") + uuid4().hex[:8])
    with tempfile.TemporaryDirectory(prefix=".capture-", dir=root) as temporary:
        work = Path(temporary) / "package"
        dump = work / DUMP
        dump.parent.mkdir(parents=True, mode=0o700)
        with psycopg.connect(dsn) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            snapshot, = conn.execute("SELECT pg_export_snapshot()").fetchone()
            revision, counts = catalog(conn, schema)
            inventory = storage_inventory(conn)
            attachments = attachment_inventory(conn, schema)
            if production and readiness and (inventory or any(count for name, count in counts.items() if name != "alembic_version")):
                fail("Production readiness capture requires an empty application schema and bucket.")
            reconcile(attachments, inventory)
            command(pg_dump, "--format=custom", f"--schema={schema}", f"--snapshot={snapshot}",
                    "--no-password", "--file", str(dump), env=pg_environment(dsn))
            objects = []
            for name, owner, mime, size, _, _ in inventory:
                path = work / file_key(name)
                path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                path.write_bytes(storage_download(name, owner, mime, size, tokens, publishable_key, project))
                objects.append({"name": name, "content_type": mime, **file_metadata(path)})
        with psycopg.connect(dsn) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            if inventory != storage_inventory(conn) or attachments != attachment_inventory(conn, schema):
                fail("Attachments changed during capture. Retry when Storage is quiet.")
        manifest = {
            "format": FORMAT, "project": project, "environment": ("production-readiness" if readiness else "production") if production else "staging", "schema": schema,
            "bucket": BUCKET, "created_at": now.isoformat(), "git_commit": git_commit,
            "revision": revision, "table_counts": counts, "dump": file_metadata(dump),
            "object_count": len(objects), "object_bytes": sum(o["size"] for o in objects),
            "objects": objects, "validation": "passed",
        }
        path = work / "manifest.json"
        path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", "utf-8")
        (work / "manifest.sha256").write_text(_checksum(path) + "\n", "ascii")
        validate(work, pg_restore)
        work.rename(package)
    return package


def validated_packages(root, pg_restore, environment='staging'):
    packages = []
    if not Path(root).is_dir():
        return []
    for path in Path(root).iterdir():
        if path.is_dir() and not path.is_symlink() and not path.is_junction() and PACKAGE.fullmatch(path.name):
            try:
                manifest = validate(path, pg_restore)
                if manifest["environment"] == environment:
                    packages.append((manifest["created_at"], path))
            except (ValueError, TypeError, KeyError, OSError):
                continue
    return [path for _, path in sorted(packages, reverse=True)]


def monthly_copy(package, root, pg_restore):
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    destination = root / package.name
    if destination.exists():
        if validate(destination, pg_restore) != validate(package, pg_restore):
            fail("Existing monthly copy differs from source.")
        return
    with tempfile.TemporaryDirectory(prefix=".copy-", dir=root) as temp:
        copy = Path(temp) / "package"
        shutil.copytree(package, copy)
        validate(copy, pg_restore)
        copy.rename(destination)


def retain(package, root, pg_restore="pg_restore", secondary=None, *, environment="staging"):
    manifest = validate(package, pg_restore)
    if environment not in ("staging", "production") or manifest["environment"] != environment:
        fail("Readiness evidence must not enter regular retention.")
    monthly = root / "monthly"
    monthly.mkdir(parents=True, exist_ok=True, mode=0o700)
    month = manifest["created_at"][:7].replace("-", "")
    existing = [path for path in validated_packages(monthly, pg_restore, environment) if path.name[9:15] == month]
    monthly_package = existing[0] if existing else monthly / package.name
    if not existing:
        monthly_copy(package, monthly, pg_restore)
    if secondary:
        monthly_copy(monthly_package, secondary, pg_restore)
    for directory, limit in ((root / "rolling", 10), (monthly, 12)):
        for obsolete in validated_packages(directory, pg_restore, environment)[limit:]:
            shutil.rmtree(obsolete)


def restore_database(package, dsn, pg_restore="pg_restore"):
    manifest = validate(package, pg_restore)
    schema = manifest["schema"]
    parts = conninfo.conninfo_to_dict(dsn)
    if (parts.get("host") != "127.0.0.1" or not re.fullmatch(r"jc_rehearsal_[a-z0-9_]+", parts.get("dbname", ""))
            or not parts.get("port") or parts["port"] == "5432"):
        fail("Restore requires a dedicated loopback rehearsal database on a separate port.")
    with psycopg.connect(dsn) as conn:
        if conn.execute("SELECT to_regnamespace(%s)", (schema,)).fetchone() != (None,):
            fail("The rehearsal database already contains the application schema.")
    command(pg_restore, "--single-transaction", "--no-owner", "--no-password", "--dbname", parts["dbname"],
            str(Path(package) / DUMP), env=pg_environment(dsn))
    with psycopg.connect(dsn) as conn:
        if catalog(conn, schema) != (manifest["revision"], manifest["table_counts"]):
            fail("Restored database does not match the manifest.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path)
    sub = parser.add_subparsers(dest="operation", required=True)
    backup = sub.add_parser("capture")
    backup.add_argument("--root", type=Path, required=True)
    backup.add_argument("--git-commit", required=True)
    backup.add_argument("--secondary-monthly", type=Path)
    readiness = sub.add_parser("production-readiness")
    readiness.add_argument("--root", type=Path, required=True)
    readiness.add_argument("--git-commit", required=True)
    check = sub.add_parser("validate")
    check.add_argument("package", type=Path)
    status = sub.add_parser("status")
    status.add_argument("root", type=Path)
    restore = sub.add_parser("restore")
    restore.add_argument("package", type=Path)
    args = parser.parse_args()
    tool = lambda name: str(args.pg_bin / (name + (".exe" if os.name == "nt" else ""))) if args.pg_bin else name
    try:
        if args.operation == "capture":
            root = args.root.resolve()
            # Keep rolling output and retention scoped to the dedicated format.
            if root.name != "joshs-corner-cloud" or any(
                part.lower() in {".git", "instance", "the golden snapshot september 2026"} for part in root.parts
            ):
                fail("Choose a dedicated joshs-corner-cloud archive directory.")
            with archive_lock(root):
                tokens = json.loads(os.getenv("JC_BACKUP_OWNER_TOKENS", "{}"))
                path = capture(root / "rolling", os.environ["JC_BACKUP_DATABASE_URL"], args.git_commit,
                               tokens, os.getenv("JC_BACKUP_PUBLISHABLE_KEY", ""),
                               tool("pg_dump"), tool("pg_restore"))
                retain(path, root, tool("pg_restore"), args.secondary_monthly)
                print(path)
        elif args.operation == "production-readiness":
            root = args.root.resolve()
            if root.name != "production-readiness" or any(
                part.lower() in {".git", "instance", "the golden snapshot september 2026"} for part in root.parts
            ):
                fail("Choose a dedicated production-readiness directory.")
            with archive_lock(root):
                path = capture(root, os.environ["JC_PRODUCTION_ADMIN_DATABASE_URL"], args.git_commit,
                               {}, "", tool("pg_dump"), tool("pg_restore"), production=True)
            print(path)
        elif args.operation == "validate":
            m = validate(args.package, tool("pg_restore"))
            print(f"Validated {m['revision']} with {m['object_count']} Storage objects.")
        elif args.operation == "status":
            rolling = validated_packages(args.root / "rolling", tool("pg_restore"))
            monthly = validated_packages(args.root / "monthly", tool("pg_restore"))
            report = {"rolling_count": len(rolling), "monthly_count": len(monthly)}
            if rolling:
                latest = validate(rolling[0], tool("pg_restore"))
                age = datetime.now(timezone.utc) - datetime.fromisoformat(latest["created_at"])
                report.update(last_success_utc=latest["created_at"], age_seconds=int(age.total_seconds()),
                              package_bytes=sum(p.stat().st_size for p in rolling[0].rglob("*") if p.is_file()))
            print(json.dumps(report, sort_keys=True))
        else:
            restore_database(args.package, os.environ["JC_REHEARSAL_DATABASE_URL"], tool("pg_restore"))
            print("Database restored and table counts verified.")
    except (KeyError, TypeError, ValueError, OSError, psycopg.Error, subprocess.SubprocessError) as error:
        # Provider exceptions may contain credentials or record values.
        message = str(error) if isinstance(error, BackupError) else type(error).__name__
        print(f"Cloud backup operation stopped: {message}", file=sys.stderr)
        return 1
    return 0


@contextmanager
def archive_lock(root):
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = root / ".capture.lock"
    lock.touch(exist_ok=False)
    try:
        yield
    finally:
        lock.unlink()


if __name__ == "__main__":
    raise SystemExit(main())
