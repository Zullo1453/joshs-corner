from io import BytesIO
from urllib.error import URLError
from uuid import uuid4

import pytest

from app import attachments
from app.extensions import db
from app.models import Attachment
from app.supabase_storage import MAX_CLOUD_IMAGE, ObjectMissing, StorageUnavailable, SupabaseStorageBackend
from test_attachments import image_bytes


class MemoryStorage:
    def __init__(self):
        self.objects = {}
        self.fail_delete = False
        self.lose_upload_response = False

    def write(self, name, data):
        self.objects[name] = data
        if self.lose_upload_response:
            raise StorageUnavailable()

    def read(self, name):
        if name not in self.objects:
            raise ObjectMissing()
        return self.objects[name]

    def delete(self, name):
        if self.fail_delete:
            raise StorageUnavailable()
        self.objects.pop(name, None)


@pytest.fixture
def memory(app, monkeypatch):
    backend = MemoryStorage()
    monkeypatch.setattr(attachments, "cloud_storage", lambda: True)
    monkeypatch.setattr(attachments, "storage_backend", lambda: backend)
    monkeypatch.setattr("app.routes.attachments.cloud_storage", lambda: True)
    monkeypatch.setattr("app.routes.attachments.storage_backend", lambda: backend)
    return backend


def upload(client, file=None):
    return client.post("/attachments/upload", data={
        "draft_token": "a" * 32, "image": file or (image_bytes(), "duplicate.png", "image/png"),
    })


def test_cloud_upload_validation_and_no_storage_write(client, memory):
    corrupt_png = bytearray(image_bytes(mode="RGBA").getvalue())
    idat = corrupt_png.index(b"IDAT")
    checksum = idat + 4 + int.from_bytes(corrupt_png[idat - 4:idat], "big")
    corrupt_png[checksum] ^= 1
    for file in ((BytesIO(corrupt_png), "bad-checksum.png", "image/png"),
                 (image_bytes(), "odd.webp", "image/webp"),
                 (BytesIO(b"broken"), "fake.png", "image/png"),
                 (BytesIO(b"x" * (MAX_CLOUD_IMAGE + 1)), "big.png", "image/png")):
        response = upload(client, file)
        assert response.status_code == 400
    assert not memory.objects


def test_cloud_stable_serve_duplicate_and_missing(client, memory):
    first = upload(client).json
    second = upload(client).json
    assert first["url"] != second["url"] and len(memory.objects) == 2
    response = client.get(first["url"])
    assert response.status_code == 200 and response.content_type == "image/webp"
    assert response.headers["Cache-Control"] == "private, no-store"
    memory.objects.clear()
    assert client.get(first["url"]).status_code == 404
    assert client.get("/attachments/99999").status_code == 404


def test_ambiguous_upload_response_is_cleaned_up(client, app, memory):
    memory.lose_upload_response = True
    assert upload(client).status_code == 503
    assert not memory.objects
    with app.app_context():
        assert db.session.query(Attachment).count() == 0


def test_metadata_commit_failure_compensates_upload(client, app, memory, monkeypatch):
    def fail_before_commit():
        raise RuntimeError("Synthetic metadata commit failure")
    with monkeypatch.context() as patch:
        patch.setattr(db.session, "commit", fail_before_commit)
        with pytest.raises(RuntimeError):
            upload(client)
    assert not memory.objects
    with app.app_context():
        assert db.session.query(Attachment).count() == 0


def test_delete_retries_after_storage_outage(client, app, memory):
    item = upload(client).json
    memory.fail_delete = True
    response = client.post(item["url"] + "/delete")
    assert response.status_code == 202 and len(memory.objects) == 1
    assert client.get(item["url"]).status_code == 404
    with app.app_context():
        assert attachments.pending_delete(db.session.get(Attachment, item["id"]))
    memory.fail_delete = False
    assert client.post(item["url"] + "/delete").status_code == 204
    assert not memory.objects


def test_parent_rollback_keeps_attachment_and_object(client, app, memory):
    item = upload(client).json
    with app.test_request_context():
        attachment = db.session.get(Attachment, item["id"])
        attachments.delete_attachment(attachment)
        db.session.rollback()
    assert client.get(item["url"]).status_code == 200
    assert len(memory.objects) == 1


def test_unsafe_key_rejected_without_network():
    client = SupabaseStorageBackend("https://" + "a" * 20 + ".supabase.co",
                                    "sb_publishable_fixture", "attachments", uuid4(), "fixture")
    for name in ("../image.png", "another-user/" + "x" * 32 + ".png", "x" * 32 + ".svg"):
        with pytest.raises(StorageUnavailable, match="metadata"):
            client.read(name)


def test_transport_error_is_generic_and_response_is_bounded(monkeypatch):
    import app.supabase_storage as transport
    client = SupabaseStorageBackend("https://" + "a" * 20 + ".supabase.co",
                                    "sb_publishable_fixture", "attachments", uuid4(), "fixture")
    class Opener:
        def open(self, request, timeout):
            raise URLError("synthetic private transport details")
    monkeypatch.setattr(transport, "build_opener", lambda *handlers: Opener())
    with pytest.raises(StorageUnavailable, match="^Private attachment storage is unavailable[.]$"):
        client.read("x" * 32 + ".webp")


def test_backend_configuration_never_crosses_auth_modes():
    from app import create_app
    with pytest.raises(ValueError):
        create_app({"ATTACHMENT_STORAGE": "supabase", "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"})
