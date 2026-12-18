import hashlib
from uuid import UUID

import pytest

import wsgi
from app.extensions import db


@pytest.fixture
def production(monkeypatch):
    monkeypatch.setattr(wsgi, "PRODUCTION_VERCEL_PROJECT", "prj_fixture_production")
    key = "sb_publishable_test-only"
    monkeypatch.setattr(wsgi, "PRODUCTION_KEY_SHA256", hashlib.sha256(key.encode()).hexdigest())
    return {
        "VERCEL_PROJECT_ID": "prj_fixture_production",
        "JC_PRODUCTION_VERCEL_PROJECT_ID": "prj_fixture_production",
        "VERCEL_ENV": "production",
        "DATABASE_URL": (f"postgresql://jc_request.{wsgi.PRODUCTION_REF}:fixture@"
                         "aws-0-ap-southeast-2.pooler.supabase.com:6543/postgres"
                         "?sslmode=verify-full&sslrootcert=system"),
        "FLASK_SECRET_KEY": "s" * 48,
        "SUPABASE_URL": wsgi.PRODUCTION_ORIGIN,
        "SUPABASE_PUBLISHABLE_KEY": key,
        "SUPABASE_STORAGE_BUCKET": "attachments",
        "JC_ALLOWED_SUBJECTS": str(UUID(int=3)),
    }


def test_each_required_value_fails_before_flask(production, monkeypatch):
    def initialization_forbidden(config):
        pytest.fail("Invalid hosted configuration reached Flask")

    monkeypatch.setattr(wsgi, "create_app", initialization_forbidden)
    for name in production:
        incomplete = production.copy()
        del incomplete[name]
        with pytest.raises(RuntimeError):
            wsgi.deployment_app(incomplete)


@pytest.mark.parametrize("change", [
    {"SUPABASE_URL": wsgi.STAGING_ORIGIN},
    {"SUPABASE_PUBLISHABLE_KEY": "sb_publishable_staging"},
    {"VERCEL_PROJECT_ID": wsgi.STAGING_VERCEL_PROJECT},
    {"VERCEL_PROJECT_ID": "prj_unrelated"},
    {"VERCEL_ENV": "preview"},
    {"JC_ALLOWED_SUBJECTS": f"{UUID(int=1)},{UUID(int=2)}"},
    {"DATABASE_URL": "sqlite:///local.db"},
])
def test_production_rejects_mismatched_configuration(production, change):
    with pytest.raises(RuntimeError):
        wsgi.deployment_app(production | change)


@pytest.mark.parametrize("old,new", [
    (wsgi.PRODUCTION_REF, wsgi.STAGING_REF),
    ("jc_request.", "postgres."),
    (":6543", ":5432"),
    ("verify-full", "require"),
    ("sslrootcert=system", "host=localhost"),
    ("pooler.supabase.com", "pooler.supabase.com.example.org"),
])
def test_production_rejects_unsafe_pooler(production, old, new):
    production["DATABASE_URL"] = production["DATABASE_URL"].replace(old, new)
    with pytest.raises(RuntimeError):
        wsgi.production_config(production)


def test_production_runtime_ignores_local_bypass(production, monkeypatch):
    monkeypatch.setenv("JC_LOOPBACK_HTTP", "1")
    monkeypatch.setenv("JC_AUTH_MODE", "trusted_local")
    app = wsgi.deployment_app(production)
    with app.app_context():
        assert db.engine.dialect.name == "postgresql"
    assert app.config["JC_AUTH_MODE"] == "supabase"
    assert app.config["ATTACHMENT_STORAGE"] == "supabase"
    assert app.config["JC_DATABASE_SCHEMA"] == "joshs_corner_production"
    assert app.config["WTF_CSRF_ENABLED"]
    client = app.test_client()
    assert client.get("/login").status_code == 403
    secure = {"X-Forwarded-Proto": "https"}
    assert client.get("/notes/", headers=secure).location == "/login"
    assert client.get("/login", headers=secure).status_code == 200
    assert client.post("/login", data={}, headers=secure).status_code == 400


def test_production_settings_cannot_run_in_staging(production):
    production["VERCEL_PROJECT_ID"] = wsgi.STAGING_VERCEL_PROJECT
    production.pop("JC_PRODUCTION_VERCEL_PROJECT_ID")
    with pytest.raises(RuntimeError):
        wsgi.deployment_app(production)
