import re
from pathlib import Path
from uuid import UUID

import pytest

from app.extensions import db
from wsgi import STAGING_ORIGIN, STAGING_REF, staging_app, staging_config


@pytest.fixture
def environment():
    return {
        "DATABASE_URL": f"postgresql://jc_request.{STAGING_REF}:fixture@aws-0-ap-southeast-2.pooler.supabase.com:6543/postgres?sslmode=require",
        "FLASK_SECRET_KEY": "s" * 48,
        "SUPABASE_URL": STAGING_ORIGIN,
        "SUPABASE_PUBLISHABLE_KEY": "sb_publishable_fixture",
        "SUPABASE_STORAGE_BUCKET": "attachments",
        "JC_ALLOWED_SUBJECTS": f"{UUID(int=1)},{UUID(int=2)}",
    }


@pytest.mark.parametrize("name", [
    "DATABASE_URL", "FLASK_SECRET_KEY", "SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY",
    "SUPABASE_STORAGE_BUCKET", "JC_ALLOWED_SUBJECTS",
])
def test_staging_rejects_each_missing_setting(environment, name):
    environment.pop(name)
    with pytest.raises(RuntimeError):
        staging_config(environment)


@pytest.mark.parametrize(("name", "value"), [
    ("DATABASE_URL", "sqlite:///fixture.db"),
    ("DATABASE_URL", f"postgresql://postgres.{STAGING_REF}:fixture@aws-0.pooler.supabase.com:6543/postgres?sslmode=require"),
    ("DATABASE_URL", f"postgresql://jc_request.{STAGING_REF}:fixture@aws-0.pooler.supabase.com:5432/postgres?sslmode=require"),
    ("DATABASE_URL", f"postgresql://jc_request.{STAGING_REF}:fixture@aws-0.pooler.supabase.com:6543/postgres?sslmode=require&host=elsewhere"),
    ("SUPABASE_URL", "https://elsewhere.invalid"),
    ("SUPABASE_PUBLISHABLE_KEY", "fixture-privileged-key"),
    ("SUPABASE_STORAGE_BUCKET", "other-bucket"),
    ("JC_ALLOWED_SUBJECTS", str(UUID(int=1))),
])
def test_staging_rejects_configuration_drift(environment, name, value):
    environment[name] = value
    with pytest.raises(RuntimeError):
        staging_config(environment)


def test_staging_routes_fail_closed_and_use_secure_cookies(environment, monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("JC_LOOPBACK_HTTP", "1")
    app = staging_app(environment)
    with app.app_context():
        engine = db.engine
        assert engine.dialect.name == "postgresql"
        assert engine.pool.size() == 1
    for extension in ("on_this_day", "figure_of_day"):
        assert app.extensions[extension].cache_path.parent == app.config["SERVER_EPHEMERAL_CACHE_DIR"]
        assert Path(app.instance_path) not in app.extensions[extension].cache_path.parents
    client = app.test_client()
    assert client.get("/login").status_code == 403
    proxy = {"X-Forwarded-Proto": "https"}
    redirect = client.get("/lists/", headers=proxy)
    assert redirect.status_code == 302 and redirect.location == "/login"
    assert client.get("/attachments/1", headers=proxy).location == "/login"
    assert client.post("/search", json={"query": "staging"}, headers=proxy).status_code == 401
    page = client.get("/login", headers=proxy)
    assert page.status_code == 200 and page.headers["Cache-Control"] == "private, no-store"
    cookies = page.headers.getlist("Set-Cookie")
    assert any(cookie.startswith("__Host-session=") and "Secure" in cookie and "HttpOnly" in cookie
               and "SameSite=Lax" in cookie and "Domain=" not in cookie for cookie in cookies)
    assert client.post("/login", data={}, headers=proxy).status_code == 400


def test_staging_errors_redact_unhandled_details(environment, monkeypatch):
    from app import auth

    def unavailable(*args, **kwargs):
        raise RuntimeError("private exception payload")

    monkeypatch.setattr(auth, "provider", unavailable)
    app = staging_app(environment)
    messages = []
    monkeypatch.setattr(app.logger, "error", lambda message, *args: messages.append(message % args))
    client = app.test_client()
    proxy = {"X-Forwarded-Proto": "https"}
    page = client.get("/login", headers=proxy)
    token = re.search(rb'name="csrf_token" value="([^"]+)"', page.data)[1].decode()
    response = client.post("/login", headers={**proxy, "Referer": "https://localhost/login"},
                           data={"csrf_token": token})
    assert response.status_code == 500
    assert "private exception payload" not in response.text
    assert messages == ["Staging request failed (RuntimeError)"]
