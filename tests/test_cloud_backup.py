from datetime import datetime, timezone
import hashlib
import json

import pytest

from scripts import cloud_backup as backup
from scripts.cloud_cutover import restored_object_paths


def package(root, monkeypatch, num=1):
    archive = root / backup.DUMP
    archive.parent.mkdir(parents=True)
    archive.write_bytes(b"fake PostgreSQL custom dump")
    name = "12345678-1234-1234-1234-123456789abc/" + "a" * 32 + ".png"
    image = root / backup.file_key(name)
    image.parent.mkdir(parents=True)
    image.write_bytes(b"image")
    manifest = {
        "format": backup.FORMAT, "project": backup.PROJECT, "environment": "staging",
        "schema": backup.SCHEMA, "bucket": backup.BUCKET, "validation": "passed",
        "created_at": datetime(2026, 1, num, tzinfo=timezone.utc).isoformat(),
        "git_commit": "a" * 40, "revision": "d63fd82b501a",
        "table_counts": {"alembic_version": 1, "attachment": 1},
        "dump": backup.file_metadata(archive), "object_count": 1, "object_bytes": 5,
        "objects": [{"name": name, "content_type": "image/png", **backup.file_metadata(image)}],
    }
    write_manifest(root, manifest)
    monkeypatch.setattr(backup, "command", lambda *a, **kw: (
        f" SCHEMA - {backup.SCHEMA} \n TABLE DATA {backup.SCHEMA} alembic_version ".encode()
        if kw.get("output") else None
    ))
    return manifest, image


def write_manifest(root, manifest):
    data = json.dumps(manifest).encode()
    (root / "manifest.json").write_bytes(data)
    (root / "manifest.sha256").write_text(hashlib.sha256(data).hexdigest())


def test_package_checks_actual_bytes_and_inventory(tmp_path, monkeypatch):
    manifest, image = package(tmp_path, monkeypatch)
    assert backup.validate(tmp_path) == manifest
    image.write_bytes(b"other")
    with pytest.raises(ValueError, match="checksum"):
        backup.validate(tmp_path)
    image.write_bytes(b"image")
    image.unlink()
    with pytest.raises(ValueError, match="missing"):
        backup.validate(tmp_path)


@pytest.mark.parametrize("name", ["../file.png", "not-a-uuid/file.png", "file.png"])
def test_rejects_unsafe_object_names(tmp_path, monkeypatch, name):
    manifest, _ = package(tmp_path, monkeypatch)
    manifest["objects"][0]["name"] = name
    write_manifest(tmp_path, manifest)
    with pytest.raises(ValueError):
        backup.validate(tmp_path)


def test_tampered_manifest_rejected(tmp_path, monkeypatch):
    package(tmp_path, monkeypatch)
    (tmp_path / "manifest.json").write_text("{}")
    with pytest.raises(ValueError, match="Manifest checksum"):
        backup.validate(tmp_path)


def test_retention_skips_invalid_and_copies_monthly(tmp_path, monkeypatch):
    root = tmp_path / "cloud"
    rolling = root / "rolling"
    targets = [rolling / f"jc-cloud-202601{i:02}T010101000000Z-{i:08x}" for i in range(1, 13)]
    for i, target in enumerate(targets, 1):
        package(target, monkeypatch, i)
    (targets[0] / "manifest.sha256").write_text("invalid")
    secondary = tmp_path / "secondary"
    backup.retain(targets[-1], root, secondary=secondary)
    assert targets[0].exists()
    assert not targets[1].exists()
    assert len(backup.validated_packages(rolling, "pg_restore")) == 10
    assert len(backup.validated_packages(root / "monthly", "pg_restore")) == 1
    assert len(backup.validated_packages(secondary, "pg_restore")) == 1


def test_remapped_storage_key_keeps_filename(tmp_path, monkeypatch):
    manifest, _ = package(tmp_path, monkeypatch)
    name = manifest["objects"][0]["name"]
    owner, leaf = name.split("/")
    subject = "12345678-1234-1234-1234-123456789abd"
    assert restored_object_paths(manifest, {owner: subject}) == {name: f"{subject}/{leaf}"}


def test_reconcile_rejects_missing_objects():
    with pytest.raises(ValueError, match="differ"):
        backup.reconcile([("owner", "name", "image/png", 5, None, "note")], [])

@pytest.mark.parametrize("target", [backup.PROJECT, "not-the-production-ref"])
def test_production_backup_rejects_other_projects(target):
    with pytest.raises(backup.BackupError):
        backup.source_dsn(
            f"postgresql://postgres.{target}:fixture@aws-0.pooler.supabase.com:5432/postgres",
            production=True,
        )


def test_production_backup_rejects_hostaddr_override():
    with pytest.raises(backup.BackupError):
        backup.source_dsn(
            f"postgresql://postgres.{backup.PRODUCTION_PROJECT}:fixture@aws-0.pooler.supabase.com:5432/postgres?hostaddr=127.0.0.1",
            production=True,
        )


def test_readiness_package_cannot_contain_application_records(tmp_path, monkeypatch):
    manifest, _ = package(tmp_path, monkeypatch)
    manifest.update(project=backup.PRODUCTION_PROJECT, schema=backup.PRODUCTION_SCHEMA,
                    environment="production-readiness")
    write_manifest(tmp_path, manifest)
    with pytest.raises(backup.BackupError, match="Invalid backup metadata"):
        backup.validate(tmp_path)


def test_production_retention_separates_staging(tmp_path, monkeypatch):
    root = tmp_path / "cloud"
    rolling = root / "rolling"
    valid = rolling / "jc-cloud-20260102T010101000000Z-00000002"
    staging = rolling / "jc-cloud-20260101T010101000000Z-00000001"
    package(staging, monkeypatch)
    m, _ = package(valid, monkeypatch, 2)
    m.update(project=backup.PRODUCTION_PROJECT, schema=backup.PRODUCTION_SCHEMA,
             environment="production")
    write_manifest(valid, m)
    monkeypatch.setattr(backup, "command", lambda *a, **kw: (
        (" SCHEMA - " + backup.PRODUCTION_SCHEMA + " \n TABLE DATA " +
         backup.PRODUCTION_SCHEMA + " alembic_version \n SCHEMA - " + backup.SCHEMA +
         " \n TABLE DATA " + backup.SCHEMA + " alembic_version ").encode()
        if kw.get("output") else None))
    backup.retain(valid, root, environment="production")
    assert backup.validated_packages(rolling, "pg_restore", "production") == [valid]
    assert backup.validated_packages(rolling, "pg_restore") == [staging]
    assert staging.exists()
