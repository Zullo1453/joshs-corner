"""First-class Vercel Flask entrypoint for the isolated hosted environments."""
import hashlib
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
STAGING_VERCEL_PROJECT = "prj_Gbvo8DS2k1iZehf1O0jJOOvqSA6z"
PRODUCTION_REF = "zaawxeowdnpcjvdfkviy"
PRODUCTION_ORIGIN = f"https://{PRODUCTION_REF}.supabase.co"
# Publishable keys are opaque. Bind the supplied public key to this project
# rather than accepting a staging key with the same prefix.
PRODUCTION_VERCEL_PROJECT = "prj_ECR2meh8I2qeIcO6efge7vNQYB5G"
PRODUCTION_KEY_SHA256 = "8b74f0007deb291db7d86c4527de5ef7c062853ba3e5cf6bec216e6851346b80"


def cloud_config(env, *, production):
    ref = PRODUCTION_REF if production else STAGING_REF
    origin = f"https://{ref}.supabase.co"
    environment = "production" if production else "staging"
    try:
        uri = normalize_database_uri(env.get("DATABASE_URL", ""))
        parsed = urlsplit(uri)
        tls = parse_qsl(parsed.query, strict_parsing=True)
        valid_db = (
            parsed.scheme == "postgresql+psycopg"
            and (parsed.hostname or "").endswith(".pooler.supabase.com")
            and (parsed.username, parsed.port, parsed.path) == (f"jc_request.{ref}", 6543, "/postgres")
            and bool(parsed.password) and not parsed.fragment
            and (sorted(tls) == [("sslmode", "verify-full"), ("sslrootcert", "system")]
                 if production else tls in ([("sslmode", "require")], [("sslmode", "verify-full")]))
        )
        subjects = env.get("JC_ALLOWED_SUBJECTS", "").split(",")
        valid_subjects = len(subjects) == (1 if production else 2) and len(set(subjects)) == len(subjects) and all(
            str(UUID(value)) == value for value in subjects
        )
    except ValueError:
        raise RuntimeError(f"Invalid {environment} database or account configuration.") from None

    secret = env.get("FLASK_SECRET_KEY", "")
    key = env.get("SUPABASE_PUBLISHABLE_KEY", "")
    if production:
        project_id = env.get("VERCEL_PROJECT_ID", "")
        if (project_id != PRODUCTION_VERCEL_PROJECT
                or project_id != env.get("JC_PRODUCTION_VERCEL_PROJECT_ID")
                or env.get("VERCEL_ENV") != "production"
                or hashlib.sha256(key.encode()).hexdigest() != PRODUCTION_KEY_SHA256):
            raise RuntimeError("Production deployment identity or publishable key does not match.")
    if not (valid_db and valid_subjects and len(secret) >= 32
            and env.get("SUPABASE_URL") == origin
            and key.startswith("sb_publishable_")
            and env.get("SUPABASE_STORAGE_BUCKET") == "attachments"):
        raise RuntimeError(f"Incomplete or unsafe {environment} configuration.")
    if production:
        from sqlalchemy.engine import make_url
        ca = Path(__file__).resolve().parent / "app/data/supabase-production-ca.crt"
        uri = make_url(uri).update_query_dict({"sslrootcert": str(ca)}).render_as_string(hide_password=False)
    return {
        "SQLALCHEMY_DATABASE_URI": uri,
        "SECRET_KEY": secret,
        "JC_AUTH_MODE": "supabase",
        "JC_ALLOWED_SUBJECTS": ",".join(subjects),
        "SUPABASE_URL": origin,
        "JC_DATABASE_SCHEMA": "joshs_corner_production" if production else "joshs_corner_stage2b",
        "SUPABASE_PUBLISHABLE_KEY": key,
        "SUPABASE_STORAGE_BUCKET": "attachments",
        "ATTACHMENT_STORAGE": "supabase",
        "WTF_CSRF_ENABLED": True,
        "SERVER_EPHEMERAL_CACHE_DIR": Path(gettempdir()) / f"joshs-corner-{environment}-cache",
    }


def staging_config(env):
    return cloud_config(env, production=False)


def production_config(env):
    return cloud_config(env, production=True)


def hosted_app(config, environment):
    app = create_app(config)
    # Trust only the scheme from Vercel's last proxy hop. Keep the real Host
    # and leave forwarded client identity, ports and path prefixes untouched.
    app.config.update(JC_LOOPBACK_HTTP=False, SESSION_COOKIE_SECURE=True,
                      SESSION_COOKIE_NAME="__Host-session", DEBUG=False,
                      PROPAGATE_EXCEPTIONS=False)
    app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1)

    @app.get("/release.json")
    def release():
        import re
        sha = os.getenv("VERCEL_GIT_COMMIT_SHA", "")
        project = os.getenv("VERCEL_PROJECT_ID", "")
        if not re.fullmatch(r"[a-f0-9]{40}", sha):
            return jsonify(error="Release metadata unavailable"), 503
        return jsonify(project=project, git_commit=sha)

    @app.errorhandler(Exception)
    def handle_hosted_error(error):
        if isinstance(error, HTTPException):
            return error
        # Database and HTTP exceptions can contain parameters or response text.
        app.logger.error(f"{environment.capitalize()} request failed (%s)", type(error).__name__)
        return jsonify(error="The request could not be completed."), 500

    return app


def staging_app(env):
    return hosted_app(staging_config(env), "staging")


def deployment_app(env):
    project_id = env.get("VERCEL_PROJECT_ID")
    if project_id == STAGING_VERCEL_PROJECT:
        if env.get("JC_PRODUCTION_VERCEL_PROJECT_ID"):
            raise RuntimeError("Production configuration is forbidden on staging.")
        return staging_app(env)
    return hosted_app(production_config(env), "production")


app = deployment_app(os.environ) if os.getenv("VERCEL") == "1" else None
