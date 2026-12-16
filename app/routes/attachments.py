from io import BytesIO

from flask import Blueprint, abort, current_app, g, jsonify, request, send_file

from ..attachments import (ImageValidationError, attachment_path, cloud_storage,
                           create_draft_attachment, delete_attachment, pending_delete,
                           retry_attachment_deletes, storage_backend)
from ..extensions import db
from ..models import Attachment
from ..supabase_storage import ObjectMissing, StorageUnavailable


attachments_bp = Blueprint("attachments", __name__, url_prefix="/attachments")


@attachments_bp.post("/upload")
def upload():
    image = request.files.get("image")
    if image is None:
        return jsonify(error="Choose an image to upload."), 400
    try:
        attachment = create_draft_attachment(image, request.form.get("draft_token", ""))
    except ImageValidationError as error:
        return jsonify(error=str(error)), 400
    except StorageUnavailable:
        return jsonify(error="Image storage is temporarily unavailable. Try again shortly."), 503
    return jsonify(
        id=attachment.id,
        url=f"/attachments/{attachment.id}",
        width=attachment.width,
        height=attachment.height,
        mime_type=attachment.mime_type,
    ), 201


@attachments_bp.get("/<int:attachment_id>")
def serve(attachment_id):
    attachment = db.get_or_404(Attachment, attachment_id)
    if cloud_storage():
        if pending_delete(attachment):
            abort(404)
        try:
            data = storage_backend().read(attachment.stored_filename)
        except ObjectMissing:
            abort(404)
        except StorageUnavailable:
            abort(503)
        if attachment.mime_type not in {"image/png", "image/webp"} or len(data) != attachment.file_size:
            abort(404)
        response = send_file(BytesIO(data), mimetype=attachment.mime_type, conditional=False)
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response
    path = attachment_path(attachment)
    if not path.is_file():
        abort(404)
    return send_file(path, mimetype=attachment.mime_type, conditional=True, max_age=0)


@attachments_bp.post("/<int:attachment_id>/delete")
def delete(attachment_id):
    attachment = db.get_or_404(Attachment, attachment_id)
    if cloud_storage() and request.form.get("draft_only") and (
        attachment.owner_type != "draft" or attachment.draft_token != request.form.get("draft_token")
    ):
        # The editor may have saved the draft in the meantime. Its next
        # content save will unlink the image atomically with the HTML change.
        return ("", 204)
    delete_attachment(attachment)
    db.session.commit()
    if cloud_storage():
        g.retry_storage_deletes = False
        try:
            if not retry_attachment_deletes():
                return jsonify(status="pending"), 202
        except Exception:
            db.session.rollback()
            current_app.logger.warning("Private attachment deletion will be retried.")
            return jsonify(status="pending"), 202
        if db.session.get(Attachment, attachment_id) is not None:
            return jsonify(status="pending"), 202
    return ("", 204)
