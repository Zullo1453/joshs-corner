"""Capture a private Stage 8 migration comparison from read-only SQLite."""
import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from PIL import Image

from app import create_app
from app.attachments import local_attachment_ids
from app.extensions import db
from app.search import UniversalSearchService

REVISION = "d63fd82b501a"
QUERIES = ("journal", "notes", "project", "run", "list", "reading", "weather")


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, default=encode,
                                     separators=(",", ":")).encode()).hexdigest()


def encode(value):
    if isinstance(value, bytes):
        return {"bytes_hex": value.hex()}
    raise TypeError("Unsupported SQLite value")


def identifier(value):
    return '"' + value.replace('"', '""') + '"'


def collect(snapshot, uploads):
    with closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro", uri=True)) as conn:
        revision, = conn.execute("select version_num from alembic_version").fetchone()
        integrity = conn.execute("pragma integrity_check").fetchall()
        fk = conn.execute("pragma foreign_key_check").fetchall()
        if revision != REVISION or integrity != [("ok",)] or fk:
            raise ValueError("SQLite revision, integrity or foreign keys failed verification")
        tables = {}
        references = []
        for (table,) in conn.execute("select name from sqlite_schema where type='table' "
                                     "and name not like 'sqlite_%' order by name"):
            quoted = identifier(table)
            columns = [row[1] for row in conn.execute(f"pragma table_info({quoted})")]
            order = "id" if "id" in columns else ", ".join(map(identifier, columns))
            rows = conn.execute(f"select * from {quoted} order by {order}").fetchall()
            owners = (dict(conn.execute(f"select user_id,count(*) from {quoted} group by user_id"))
                      if "user_id" in columns else {})
            tables[table] = {"rows": len(rows), "sha256": fingerprint([columns, rows]), "owners": owners}
            if table != "attachment" and "id" in columns:
                for row in rows:
                    ids = sorted({aid for value in row if isinstance(value, str)
                                  for aid in local_attachment_ids(value)})
                    if ids:
                        references.append({"table": table, "row_id": row[columns.index("id")],
                                           "attachment_ids": ids})
        files = []
        for row_id, name, mime, size, owner, parent in conn.execute(
            "select id,stored_filename,mime_type,file_size,owner_type,owner_id from attachment order by id"
        ):
            path = uploads / name
            if (path.parent != uploads or path.is_symlink() or path.stat().st_size != size):
                raise ValueError("Attachment file or path did not match SQLite metadata")
            with path.open("rb") as handle:
                digest = hashlib.file_digest(handle, "sha256").hexdigest()
            with Image.open(path) as image:
                if Image.MIME.get(image.format) != mime:
                    raise ValueError("Attachment MIME did not match its content")
                image.verify()
            files.append({"id": row_id, "filename": name, "size": size, "mime": mime,
                          "sha256": digest, "owner_type": owner, "owner_id": parent})
        known = {file["id"] for file in files}
        orphan_paths = sorted(p.name for p in uploads.iterdir() if p.is_file()
                              and p.name not in {f["filename"] for f in files})
        dangling_ids = sorted({aid for ref in references for aid in ref["attachment_ids"]} - known)
    return {"revision": revision, "integrity": "ok", "foreign_key_violations": 0,
            "tables": tables, "uploads": files, "references": references,
            "orphan_filenames": orphan_paths, "dangling_attachment_ids": dangling_ids}


def search_baseline(snapshot, cache):
    app = create_app({"TESTING": True, "JC_AUTH_MODE": "trusted_local",
                      "SQLALCHEMY_DATABASE_URI": f"sqlite:///file:{snapshot.as_posix()}?mode=ro&uri=true",
                      "SERVER_EPHEMERAL_CACHE_DIR": cache})
    with app.test_request_context():
        try:
            samples = {}
            for query in QUERIES:
                results, unavailable = UniversalSearchService().search(query)
                if unavailable:
                    raise ValueError("A Search source was unavailable")
                samples[query] = {"count": len(results),
                                  "sha256": fingerprint([result.public() for result in results])}
            return samples
        finally:
            db.engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("local_checkout", type=Path)
    args = parser.parse_args()
    root = args.local_checkout.resolve(strict=True)
    source = (root / "instance/joshs_corner.db").resolve(strict=True)
    uploads = (root / "instance/uploads").resolve(strict=True)
    if not source.is_relative_to(root) or not uploads.is_relative_to(root):
        raise ValueError("Expected the normal checkout's local runtime paths")
    output = root / "backups/stage7"
    if output.resolve() != output:
        raise ValueError("Baseline directory must stay within the local backup directory")
    output.mkdir(mode=0o700, exist_ok=True)
    timestamp = datetime.now(timezone.utc)
    path = output / f"baseline-{timestamp:%Y%m%dT%H%M%SZ}-{uuid4().hex[:8]}.json"
    with TemporaryDirectory(prefix=".snapshot-", dir=output) as temp:
        snapshot = Path(temp) / "baseline.db"
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as live:
            with closing(sqlite3.connect(snapshot)) as copy:
                live.backup(copy)
        baseline = collect(snapshot, uploads)
        baseline.update(captured_at=timestamp.isoformat(), search=search_baseline(snapshot, Path(temp)))
    with path.open("x", encoding="utf-8") as handle:
        json.dump(baseline, handle, indent=2, sort_keys=True)
        handle.write("\n")
    print(path)
    print(json.dumps({"revision": baseline["revision"], "tables": len(baseline["tables"]),
                      "application_rows": sum(t["rows"] for n, t in baseline["tables"].items()
                                              if n != "alembic_version"),
                      "uploads": len(baseline["uploads"]), "search_probes": len(baseline["search"]),
                      "orphan_files": len(baseline["orphan_filenames"]),
                      "dangling_attachment_ids": len(baseline["dangling_attachment_ids"])}))


if __name__ == "__main__":
    main()
