"""Image validation, storage selection, and rich-text attachment lifecycle."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
import os
import re
import secrets
from typing import Protocol

from flask import current_app, g, jsonify, request
from werkzeug.exceptions import RequestEntityTooLarge
from PIL import Image, ImageOps, UnidentifiedImageError

from .extensions import db
from .models import Attachment
from .supabase_storage import MAX_CLOUD_IMAGE, MAX_CLOUD_REQUEST, ObjectConflict, ObjectMissing, StorageUnavailable, SupabaseStorageBackend


MAX_INPUT_BYTES = 10 * 1024 * 1024
MAX_EDGE = 2560
MAX_DECODE_PIXELS = 25_000_000
OWNER_TYPES = {"journal", "note", "game", "game_play", "reading", "watchlist"}
ATTACHMENT_SRC_RE = re.compile(r'<img\b[^>]*\bsrc=["\']/attachments/(\d+)["\']', re.I)


class ImageValidationError(ValueError):
    """The submitted upload is not a supported safe image."""


class StorageBackend(Protocol):
    """Physical attachment storage behind stable Attachment IDs."""

    def path_for(self, stored_filename: str) -> Path: ...
    def write(self, stored_filename: str, data: bytes) -> Path: ...
    def delete(self, stored_filename: str) -> None: ...
    def exists(self, stored_filename: str) -> bool: ...
    def files(self) -> list[Path]: ...


class LocalStorageBackend:
    """Current local filesystem storage; a future backend can replace this only."""

    def __init__(self, root: str | Path):
        self.root = Path(root)

    def path_for(self, stored_filename: str) -> Path:
        # stored filenames are generated server-side; name-only resolution blocks traversal.
        return self.root / Path(stored_filename).name

    def write(self, stored_filename: str, data: bytes) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.path_for(stored_filename)
        path.write_bytes(data)
        return path

    def delete(self, stored_filename: str) -> None:
        self.path_for(stored_filename).unlink(missing_ok=True)

    def exists(self, stored_filename: str) -> bool:
        return self.path_for(stored_filename).is_file()

    def files(self) -> list[Path]:
        if not self.root.is_dir():
            return []
        return [path for path in self.root.iterdir() if path.is_file()]


def configured_upload_root(app=None) -> Path:
    app = app or current_app
    configured = app.config.get("UPLOAD_ROOT")
    if configured:
        return Path(configured)
    paths = app.config.get("RUNTIME_PATHS")
    return paths.uploads if paths else Path(app.instance_path) / "uploads"


def storage_backend(app=None) -> StorageBackend:
    app = app or current_app
    if app.config["ATTACHMENT_STORAGE"] == "supabase":
        return SupabaseStorageBackend(app.config.get("SUPABASE_URL"),
                                      app.config.get("SUPABASE_PUBLISHABLE_KEY"),
                                      app.config.get("SUPABASE_STORAGE_BUCKET"),
                                      getattr(g, "verified_subject", None),
                                      getattr(g, "verified_access_token", None))
    configured = app.config.get("ATTACHMENT_STORAGE_BACKEND")
    return configured if configured is not None else LocalStorageBackend(configured_upload_root(app))


def init_storage(app):
    expected = "supabase" if app.config["JC_AUTH_MODE"] == "supabase" else "local"
    configured = app.config.get("ATTACHMENT_STORAGE") or os.getenv("ATTACHMENT_STORAGE") or expected
    if configured != expected:
        raise ValueError("Attachment storage is incompatible with this authentication mode.")
    app.config["ATTACHMENT_STORAGE"] = configured
    app.config.setdefault("SUPABASE_STORAGE_BUCKET", os.getenv("SUPABASE_STORAGE_BUCKET", ""))
    app.config["ATTACHMENT_INPUT_LIMIT"] = MAX_CLOUD_IMAGE if configured == "supabase" else MAX_INPUT_BYTES

    @app.before_request
    def limit_cloud_upload():
        if configured == "supabase" and request.endpoint == "attachments.upload":
            request.max_content_length = MAX_CLOUD_REQUEST
            if request.content_length is not None and request.content_length > MAX_CLOUD_REQUEST:
                raise RequestEntityTooLarge()

    @app.errorhandler(RequestEntityTooLarge)
    def too_large(error):
        if request.endpoint == "attachments.upload":
            return jsonify(error="This upload is too large. Choose a smaller image."), 413
        return error

    @app.after_request
    def finish_storage_deletes(response):
        if getattr(g, "retry_storage_deletes", False) and response.status_code < 400:
            try:
                retry_attachment_deletes()
            except Exception:
                db.session.rollback()
                app.logger.warning("Private attachment deletion will be retried.")
        return response


def cloud_storage():
    return current_app.config["ATTACHMENT_STORAGE"] == "supabase"


def upload_root() -> Path:
    backend = storage_backend()
    if isinstance(backend, LocalStorageBackend):
        backend.root.mkdir(parents=True, exist_ok=True)
        return backend.root
    return configured_upload_root()


def attachment_path(attachment: Attachment) -> Path:
    # The local serving route stays unchanged while IDs remain the rich-text contract.
    return storage_backend().path_for(attachment.stored_filename)


def _process_image(raw: bytes, limit=MAX_INPUT_BYTES, declared_type=None) -> tuple[bytes, str, str, int, int]:
    if not raw:
        raise ImageValidationError("Choose an image to upload.")
    if len(raw) > limit:
        raise ImageValidationError(f"Images must be {limit // (1024 * 1024)} MB or smaller.")
    try:
        with Image.open(BytesIO(raw)) as probe:
            expected = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}.get(probe.format)
            if not expected:
                raise ImageValidationError("Only PNG, JPEG, and WebP images are supported.")
            if declared_type not in (None, "", "application/octet-stream", expected):
                raise ImageValidationError("The image does not match its declared file type.")
            if limit == MAX_CLOUD_IMAGE and probe.width * probe.height > MAX_DECODE_PIXELS:
                raise ImageValidationError("Use an image with at most 25 megapixels.")
            probe.verify()
        with Image.open(BytesIO(raw)) as opened:
            image = ImageOps.exif_transpose(opened)
            image.load()
            if image.width < 1 or image.height < 1:
                raise ImageValidationError("This image has invalid dimensions.")
            if max(image.size) > MAX_EDGE:
                image.thumbnail((MAX_EDGE, MAX_EDGE), Image.Resampling.LANCZOS)
            has_alpha = "A" in image.getbands() or image.mode == "P" and "transparency" in image.info
            output = BytesIO()
            if has_alpha:
                # Start with a bare image so no source metadata is copied.
                clean = Image.new("RGBA", image.size)
                clean.paste(image.convert("RGBA"))
                clean.save(output, format="PNG", optimize=True)
                mime, extension = "image/png", "png"
            else:
                image.convert("RGB").save(output, format="WEBP", quality=88, method=6)
                mime, extension = "image/webp", "webp"
            if limit == MAX_CLOUD_IMAGE and output.tell() > limit:
                raise ImageValidationError("The processed image is too large. Resize it and try again.")
            return output.getvalue(), mime, extension, image.width, image.height
    except ImageValidationError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError, ValueError) as error:
        raise ImageValidationError("The uploaded file is not a valid PNG, JPEG, or WebP image.") from error


def create_draft_attachment(file_storage, draft_token: str) -> Attachment:
    if not re.fullmatch(r"[A-Za-z0-9_-]{24,64}", draft_token or ""):
        raise ImageValidationError("The editor upload token is invalid. Refresh the page and try again.")
    limit = MAX_CLOUD_IMAGE if cloud_storage() else MAX_INPUT_BYTES
    raw = file_storage.read(limit + 1)
    data, mime_type, extension, width, height = _process_image(raw, limit, file_storage.mimetype if cloud_storage() else None)
    filename = f"{secrets.token_urlsafe(24)}.{extension}"
    attachment = Attachment(
        owner_type="draft",
        owner_id=None,
        draft_token=draft_token,
        stored_filename=filename,
        original_filename=Path(file_storage.filename or "image").name[:255] or "image",
        mime_type=mime_type,
        file_size=len(data),
        width=width,
        height=height,
    )
    backend = storage_backend()
    if cloud_storage():
        retry_attachment_deletes(backend)
    uploaded = False
    attempted = False
    try:
        db.session.add(attachment)
        db.session.flush()
        attempted = True
        backend.write(filename, data)
        uploaded = True
        db.session.commit()
    except Exception as error:
        db.session.rollback()
        if attempted and not isinstance(error, ObjectConflict):
            try:
                # A lost commit acknowledgement may still mean the row persisted.
                if not uploaded or not db.session.scalar(db.select(Attachment.id).where(Attachment.stored_filename == filename)):
                    backend.delete(filename)
            except ObjectMissing:
                pass
            except Exception:
                current_app.logger.warning("Attachment upload cleanup pending; reconcile unreferenced storage objects.")
        raise
    return attachment


def local_attachment_ids(html: str) -> set[int]:
    return {int(value) for value in ATTACHMENT_SRC_RE.findall(html or "")}


def delete_attachment(attachment: Attachment) -> None:
    if cloud_storage():
        # Keep a retryable tombstone in the same transaction as the content edit.
        attachment.owner_type = "draft"
        attachment.owner_id = None
        attachment.draft_token = None
        g.retry_storage_deletes = True
        return
    backend = storage_backend()
    db.session.delete(attachment)
    db.session.flush()
    backend.delete(attachment.stored_filename)


def pending_delete(attachment):
    return attachment.owner_type == "draft" and attachment.draft_token is None


def retry_attachment_deletes(backend=None):
    if not cloud_storage():
        return True
    backend = backend or storage_backend()
    pending = db.session.scalars(db.select(Attachment).where(
        Attachment.owner_type == "draft", Attachment.draft_token.is_(None)
    ).order_by(Attachment.id).limit(3)).all()
    success = True
    for item in pending:
        try:
            backend.delete(item.stored_filename)
        except ObjectMissing:
            pass
        except StorageUnavailable:
            success = False
            current_app.logger.warning("Private attachment deletion will be retried.")
            break
        db.session.delete(item)
    if pending:
        db.session.commit()
    return success


def sync_attachments(html: str, owner_type: str, owner_id: int, draft_token: str | None = None) -> None:
    """Make a record's attachment set exactly match its sanitised rich HTML."""
    if owner_type not in OWNER_TYPES:
        raise ValueError("Unknown attachment owner type")
    wanted = local_attachment_ids(html)
    linked = list(
        db.session.execute(
            db.select(Attachment).where(
                Attachment.owner_type == owner_type,
                Attachment.owner_id == owner_id,
            )
        ).scalars()
    )
    for attachment in linked:
        if attachment.id not in wanted:
            delete_attachment(attachment)
    if wanted:
        candidates = db.session.execute(
            db.select(Attachment).where(Attachment.id.in_(wanted))
        ).scalars().all()
        for attachment in candidates:
            is_linked = attachment.owner_type == owner_type and attachment.owner_id == owner_id
            is_matching_draft = attachment.owner_type == "draft" and draft_token and attachment.draft_token == draft_token
            if is_linked or is_matching_draft:
                attachment.owner_type = owner_type
                attachment.owner_id = owner_id
                attachment.draft_token = None


def delete_owner_attachments(owner_type: str, owner_id: int) -> None:
    attachments = db.session.execute(
        db.select(Attachment).where(
            Attachment.owner_type == owner_type,
            Attachment.owner_id == owner_id,
        )
    ).scalars().all()
    for attachment in attachments:
        delete_attachment(attachment)


def attachment_diagnostics(candidate_age_days: int = 30) -> dict:
    if cloud_storage():
        raise ValueError("Filesystem diagnostics are available for local storage only.")
    backend = storage_backend()
    root = upload_root()
    records = db.session.execute(db.select(Attachment)).scalars().all()
    record_names = {attachment.stored_filename for attachment in records}
    files = backend.files()
    cutoff = datetime.now(timezone.utc) - timedelta(days=candidate_age_days)
    missing = [attachment.id for attachment in records if not backend.exists(attachment.stored_filename)]
    candidates = [
        path.name for path in files
        if path.name not in record_names and datetime.fromtimestamp(path.stat().st_mtime, timezone.utc) < cutoff
    ]
    return {
        "stored_images": len(records),
        "total_bytes": sum(attachment.file_size for attachment in records),
        "upload_directory": str(root),
        "missing_attachment_ids": missing,
        "unreferenced_file_candidates": candidates,
    }
