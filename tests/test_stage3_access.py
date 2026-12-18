"""Synthetic authentication boundaries; no database credentials or external network."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from app import create_app
from app import auth


@pytest.fixture
def online(monkeypatch):
    user = uuid4()
    session_id = str(uuid4())
    key = ec.generate_private_key(ec.SECP256R1())
    origin = "https://" + "z" * 20 + ".supabase.co"
    app = create_app(dict(TESTING=True, SQLALCHEMY_DATABASE_URI="postgresql+psycopg://jc_request@localhost/test",
                          JC_AUTH_MODE="supabase", SECRET_KEY="s" * 48, SUPABASE_URL=origin,
                          WTF_CSRF_ENABLED=True, SUPABASE_PUBLISHABLE_KEY="sb_publishable_test",
                          JC_ALLOWED_SUBJECTS=str(user)))
    app.extensions["jwks"] = SimpleNamespace(get_signing_key_from_jwt=lambda token: key.public_key())

    def token(**changes):
        now = datetime.now(timezone.utc)
        claims = dict(sub=str(user), role="authenticated", aud="authenticated", iss=origin+"/auth/v1",
                      exp=now+timedelta(minutes=10), iat=now, session_id=session_id, is_anonymous=False)
        return jwt.encode(dict(claims, **changes),key,algorithm="ES256")
    return app, token


@pytest.mark.parametrize("path", ["/","/lists/","/journal/","/notes/","/attachments/1","/automations/health","/automations/usage"])
def test_anonymous_personal_routes(online,path):
    response=online[0].test_client().get(path,base_url="https://localhost")
    assert response.status_code==302 and response.location.endswith("/login")


def test_unauthenticated_search(online):
    assert online[0].test_client().post("/search",json={"query":"test"},base_url="https://localhost").status_code==401


@pytest.mark.parametrize("claims", [{"role":"service_role"},{"aud":"elsewhere"},{"iss":"https://elsewhere.invalid"},
                                     {"sub":str(uuid4())},{"is_anonymous":True},{"exp":1}])
def test_verifier_refuses_invalid_identity(online,claims):
    app,make_token=online
    with app.test_request_context(base_url="https://localhost"):
        with pytest.raises(jwt.InvalidTokenError):
            auth.verify(make_token(**claims))


def test_verifier_allows_small_issuer_clock_skew_without_extending_expiry(online):
    app, make_token = online
    now = datetime.now(timezone.utc)
    with app.test_request_context(base_url="https://localhost"):
        auth.verify(make_token(iat=now + timedelta(seconds=5)))
        with pytest.raises(jwt.ImmatureSignatureError):
            auth.verify(make_token(iat=now + timedelta(minutes=1)))
        with pytest.raises(jwt.ExpiredSignatureError):
            auth.verify(make_token(exp=now - timedelta(seconds=2)))


def test_login_refresh_logout_and_csrf(online,monkeypatch):
    import re
    app,make_token=online
    calls=[]
    def provider(path,payload,bearer=None):
        calls.append(path)
        if path.startswith("token"):
            return dict(access_token=make_token(),refresh_token="synthetic-rotated")
        return {}
    monkeypatch.setattr(auth,"provider",provider)
    client=app.test_client()
    origin="https://localhost"
    page=client.get("/login",base_url=origin)
    csrf=re.search(rb'name="csrf_token" value="([^"]+)"',page.data)[1].decode()
    assert client.post("/login",data={"email":"example"},base_url=origin).status_code==400
    response=client.post("/login",data={"csrf_token":csrf,"email":"synthetic","password":"synthetic"},base_url=origin,headers={"Referer":origin+"/login"})
    assert response.status_code==303
    cookies=response.headers.getlist("Set-Cookie")
    assert all("HttpOnly" in c and "Secure" in c and "SameSite=Lax" in c for c in cookies)
    assert any("Max-Age=" in c and "__Host-jc-refresh" in c for c in cookies)
    client.set_cookie("__Host-jc-access",make_token(exp=1),secure=True)
    # A missing route exercises the gate without needing a database.
    assert client.get("/missing",base_url=origin).status_code==404
    assert calls[-1]=="token?grant_type=refresh_token"
    csrf=re.search(rb'name="csrf_token" value="([^"]+)"',client.get("/login",base_url=origin).data)[1].decode()
    assert client.post("/logout",data={"csrf_token":csrf},base_url=origin,headers={"Referer":origin+"/"}).status_code==303
    assert calls[-1]=="logout?scope=local"
    assert client.get_cookie("__Host-jc-refresh") is None
    assert client.get("/lists/",base_url=origin).status_code==302


def test_daily_session_deadline_cannot_slide_or_be_reused(online, monkeypatch):
    import re
    app, make_token = online
    now = auth.time()
    clock = [now]
    monkeypatch.setattr(auth, "time", lambda: clock[0])
    calls = []

    def provider(path, payload, bearer=None):
        calls.append(path)
        expiry = datetime.fromtimestamp(clock[0] + 600, timezone.utc)
        return {"access_token": make_token(exp=expiry), "refresh_token": "synthetic-refresh"}

    monkeypatch.setattr(auth, "provider", provider)
    client = app.test_client()
    origin = "https://localhost"
    csrf = re.search(rb'name="csrf_token" value="([^"]+)"', client.get("/login", base_url=origin).data)[1].decode()
    assert client.post("/login", data={"csrf_token": csrf}, base_url=origin,
                       headers={"Referer": origin + "/login"}).status_code == 303
    with client.session_transaction(base_url=origin) as saved:
        deadline = saved["auth_deadline"]
        assert saved.permanent and deadline == int(now) + 86400

    clock[0] = now + 23 * 3600
    client.delete_cookie("__Host-jc-access")
    refreshed = client.get("/missing", base_url=origin)
    assert refreshed.status_code == 404
    assert calls[-1] == "token?grant_type=refresh_token"
    assert 3598 <= client.get_cookie("__Host-jc-refresh").max_age <= 3600
    with client.session_transaction(base_url=origin) as saved:
        assert saved["auth_deadline"] == deadline

    clock[0] = now + 86400
    client.set_cookie("__Host-jc-access", make_token(exp=datetime.fromtimestamp(clock[0] + 600, timezone.utc)), secure=True)
    call_count = len(calls)
    assert client.get("/missing", base_url=origin).location == "/login"
    assert len(calls) == call_count
    assert client.get_cookie("__Host-jc-access") is None
    assert client.get_cookie("__Host-jc-refresh") is None


def test_tokens_without_original_login_or_from_another_session_are_denied(online, monkeypatch):
    import re
    app, make_token = online
    client = app.test_client()
    origin = "https://localhost"
    calls = []

    def provider(path, payload, bearer=None):
        calls.append(path)
        return {"access_token": make_token(), "refresh_token": "synthetic-refresh"}

    monkeypatch.setattr(auth, "provider", provider)
    client.set_cookie("__Host-jc-access", make_token(), secure=True)
    client.set_cookie("__Host-jc-refresh", "synthetic-refresh", secure=True)
    assert client.get("/missing", base_url=origin).location == "/login"
    assert not calls
    csrf = re.search(rb'name="csrf_token" value="([^"]+)"', client.get("/login", base_url=origin).data)[1].decode()
    assert client.post("/login", data={"csrf_token": csrf}, base_url=origin,
                       headers={"Referer": origin + "/login"}).status_code == 303
    other = make_token(session_id=str(uuid4()))
    client.set_cookie("__Host-jc-access", other, secure=True)
    monkeypatch.setattr(auth, "provider", lambda *args: {"access_token": other, "refresh_token": "other"})
    assert client.get("/missing", base_url=origin).location == "/login"


def test_trusted_local_requires_loopback_peer_and_host(client):
    assert client.get("/lists/",base_url="http://example.invalid").status_code==403
    assert client.get("/lists/",environ_overrides={"REMOTE_ADDR":"192.0.2.1"}).status_code==403
    assert client.get("/lists/",headers={"X-Forwarded-For":"192.0.2.1"}).status_code==403


def test_legacy_jwt_requires_auth_server_acceptance(online, monkeypatch):
    from flask import g
    app, make_token = online
    claims = jwt.decode(make_token(), options={"verify_signature": False})
    token = jwt.encode(claims, "synthetic signing material for unit test", algorithm="HS256")
    with app.test_request_context(base_url="https://localhost"):
        monkeypatch.setattr(auth, "provider", lambda path, bearer: None)
        with pytest.raises(jwt.InvalidTokenError):
            auth.verify(token)
        monkeypatch.setattr(auth, "provider", lambda path, bearer: {"id": claims["sub"]})
        auth.verify(token)
        assert str(g.verified_subject) == claims["sub"]
