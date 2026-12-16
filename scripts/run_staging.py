"""Launch the private Stage 3 login screen locally, separate from the live SQLite app."""
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    config = {}
    for line in (ROOT / ".env").read_text(encoding="utf-8-sig").splitlines():
        key, separator, value = line.partition("=")
        if separator and not key.strip().startswith("#"):
            config[key.strip()] = value.strip().strip("'\"")
    ref = "chgcxieqrldwyicunxjv"
    uri = config.get("STAGE3_REQUEST_DATABASE_URL", "")
    target = urlsplit(uri)
    if not (target.hostname or "").endswith(".pooler.supabase.com") or (
        target.username, target.port, target.path
    ) != (f"jc_request.{ref}", 6543, "/postgres") or target.query or target.fragment:
        raise SystemExit("Set the Stage 3 staging transaction-pooler URI for jc_request in the private .env")
    for key in ("JC_ALLOWED_SUBJECTS", "SUPABASE_PUBLISHABLE_KEY", "FLASK_SECRET_KEY"):
        if not config.get(key):
            raise SystemExit(f"Set {key} in the private .env")
        os.environ[key] = config[key]
    os.environ.update(DATABASE_URL=uri+"?sslmode=require", JC_AUTH_MODE="supabase", JC_LOOPBACK_HTTP="1",
                      SUPABASE_URL=f"https://{ref}.supabase.co",
                      ATTACHMENT_STORAGE="supabase", SUPABASE_STORAGE_BUCKET="attachments")
    from app import create_app
    create_app().run(host="127.0.0.1", port=5001, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()
