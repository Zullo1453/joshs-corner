"""Private Supabase Storage REST transport using the current user's verified JWT."""
import http.client
import json
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener
from uuid import UUID

from .auth import NoRedirect

MAX_CLOUD_IMAGE = 3 * 1024 * 1024
MAX_CLOUD_REQUEST = 4_000_000
MIME_TYPES = {"png": "image/png", "webp": "image/webp"}
NAME = re.compile(r"[A-Za-z0-9_-]{32}\.(png|webp)")


class StorageUnavailable(RuntimeError):
    pass


class ObjectMissing(StorageUnavailable):
    pass


class ObjectConflict(StorageUnavailable):
    pass


class SupabaseStorageBackend:
    def __init__(self, origin, key, bucket, subject, token):
        if (not re.fullmatch(r"https://[a-z0-9]{20}\.supabase\.co", origin or "")
                or not (key or "").startswith("sb_publishable_") or bucket != "attachments"
                or not isinstance(subject, UUID) or not token):
            raise StorageUnavailable("Private attachment storage is unavailable.")
        self.origin = origin
        self.bucket = bucket
        self.subject = subject
        self.headers = {"apikey": key, "Authorization": "Bearer " + token}

    def _key(self, filename):
        if not NAME.fullmatch(filename):
            raise StorageUnavailable("Invalid attachment metadata.")
        return f"{self.subject}/{filename}"

    def _request(self, method, path, data=None, headers=None, limit=65536):
        request = Request(self.origin + "/storage/v1/" + path, method=method, data=data,
                          headers={**self.headers, **(headers or {})})
        try:
            with build_opener(NoRedirect()).open(request, timeout=8) as response:
                body = response.read(limit + 1)
                if len(body) > limit:
                    raise StorageUnavailable("Storage response exceeded the configured limit.")
                return body
        except HTTPError as error:
            try:
                details = json.loads(error.read(8192))
                code = details.get("code") or details.get("error")
            except (OSError, ValueError, AttributeError, http.client.HTTPException):
                code = None
            finally:
                error.close()
            if error.code == 404 or code in ("NoSuchKey", "not_found"):
                raise ObjectMissing("Attachment is unavailable.") from None
            if error.code == 409 or code in ("ResourceAlreadyExists", "Duplicate"):
                raise ObjectConflict("Attachment already exists.") from None
            raise StorageUnavailable("Private attachment storage is unavailable.") from None
        except (OSError, URLError, http.client.HTTPException):
            raise StorageUnavailable("Private attachment storage is unavailable.") from None

    def write(self, filename, data):
        key = self._key(filename)
        if not 0 < len(data) <= MAX_CLOUD_IMAGE:
            raise StorageUnavailable("Invalid attachment size.")
        self._request("POST", f"object/{self.bucket}/{key}", data, {
            "Content-Type": MIME_TYPES[filename.rsplit(".", 1)[1]],
            "Cache-Control": "max-age=0", "x-upsert": "false",
        })

    def read(self, filename):
        key = self._key(filename)
        return self._request("GET", f"object/authenticated/{self.bucket}/{key}",
                             limit=MAX_CLOUD_IMAGE)

    def delete(self, filename):
        key = self._key(filename)
        self._request("DELETE", f"object/{self.bucket}", json.dumps({"prefixes": [key]}).encode(),
                      {"Content-Type": "application/json"})
