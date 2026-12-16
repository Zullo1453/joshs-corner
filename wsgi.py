"""First-class Vercel Flask entrypoint for the synthetic staging environment."""
import os
from pathlib import Path
from tempfile import gettempdir
from urllib.parse import parse_qsl, urlsplit
from uuid import UUID

from flask import jsonify
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

from app import create_app
from app.runtime import normalize_database_uri

STAGING_REF = "chgcxieqrldwyicunxjv"
STAGING_ORIGIN = f"https://{STAGING_REF}.supabase.co"


def staging_config(env):
    """Raise generic errors before initializing Flask or creating a database engine."""
    try:
        uri = normalize_database_uri(env.get("DATABASE_URL", ""))
        parsed = urlsplit(uri)
        tls = parse_qsl(parsed.query, strict_parsing=True)
        valid_db = (
            parsed.scheme == "postgresql+psycopg"
            and (parsed.hostname or "").endswith(".pooler.supabase.com")
            and (parsed.username, parsed.port, parsed.path) == (f"jc_request.{STAGING_REF}", 6543, "/postgres")
            and bool(parsed.password) and not parsed.fragment
            and tls in ([("sslmode", "require")], [("sslmode", "verify-full")])
        )
        subjects = env.get("JC_ALLOWED_SUBJECTS", "").split(",")
        valid_subjects = len(subjects) == 2 and len(set(subjects)) == 2 and all(
            str(UUID(value)) == value for value in subjects
        )
    except ValueError:
        raise RuntimeError("Invalid staging database or account configuration.") from None

    secret = env.get("FLASK_SECRET_KEY", "")
    key = env.get("SUPABASE_PUBLISHABLE_KEY", "")
    if not (valid_db and valid_subjects and len(secret) >= 32
            and env.get("SUPABASE_URL") == STAGING_ORIGIN
            and key.startswith("sb_publishable_")
            and env.get("SUPABASE_STORAGE_BUCKET") == "attachments"):
        raise RuntimeError("Incomplete or unsafe staging configuration.")
    return {
        "SQLALCHEMY_DATABASE_URI": uri,
        "SECRET_KEY": secret,
        "JC_AUTH_MODE": "supabase",
        "JC_ALLOWED_SUBJECTS": ",".join(subjects),
        "SUPABASE_URL": STAGING_ORIGIN,
        "SUPABASE_PUBLISHABLE_KEY": key,
        "SUPABASE_STORAGE_BUCKET": "attachments",
        "ATTACHMENT_STORAGE": "supabase",
        "WTF_CSRF_ENABLED": True,
        "SERVER_EPHEMERAL_CACHE_DIR": Path(gettempdir()) / "joshs-corner-cache",
    }


def staging_app(env):
    app = create_app(staging_config(env))
    # Trust only the scheme from Vercel's last proxy hop. Keep the real Host
    # and leave forwarded client identity, ports and path prefixes untouched.
    app.config.update(JC_LOOPBACK_HTTP=False, SESSION_COOKIE_SECURE=True,
                      SESSION_COOKIE_NAME="__Host-session", DEBUG=False,
                      PROPAGATE_EXCEPTIONS=False)
    app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1)

    @app.errorhandler(Exception)
    def handle_staging_error(error):
        if isinstance(error, HTTPException):
            return error
        # Database and HTTP exceptions can contain parameters or response text.
        app.logger.error("Staging request failed (%s)", type(error).__name__)
        return jsonify(error="The request could not be completed."), 500

    return app


app = staging_app(os.environ) if os.getenv("VERCEL") == "1" else None
