"""Stateless Supabase authentication for server-rendered Flask requests."""
import json
import os
import re
from ipaddress import ip_address
from time import time
from datetime import timedelta
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.parse import urlsplit
from uuid import UUID

import jwt
from flask import Blueprint, abort, current_app, g, has_request_context, jsonify, redirect, render_template, request, session, url_for
from sqlalchemy import event, text

from .extensions import db

auth = Blueprint("auth", __name__)
SESSION_AGE = 24 * 3600
ISSUED_AT_SKEW = 15


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def loopback():
    try:
        peer = ip_address(request.remote_addr or "")
    except ValueError:
        return False
    host = urlsplit("//" + request.host).hostname
    local_names = {"localhost", "127.0.0.1", "::1"}
    bound_host = request.environ.get("SERVER_NAME", "").strip("[]").lower()
    return peer.is_loopback and host in local_names and bound_host in local_names and not any(
        h.lower().startswith(("forwarded", "x-forwarded-", "x-real-ip")) for h in request.headers.keys()
    )


def provider(path, payload=None, bearer=None):
    settings = current_app.config
    headers = {"apikey": settings["SUPABASE_PUBLISHABLE_KEY"], "Content-Type": "application/json"}
    if bearer:
        headers["Authorization"] = "Bearer " + bearer
    data = None if payload is None else json.dumps(payload).encode()
    req = Request(settings["SUPABASE_URL"] + "/auth/v1/" + path, data=data, headers=headers)
    try:
        with build_opener(NoRedirect()).open(req, timeout=8) as response:
            return json.loads(response.read(65536) or b"{}")
    except HTTPError as error:
        if error.code in (400, 401, 403, 422):
            return None
        abort(503)
    except (URLError, OSError, ValueError):
        abort(503)


def verify(token):
    if not token:
        raise jwt.InvalidTokenError()
    options = {"require": ["sub", "exp", "iat", "role", "session_id", "is_anonymous"]}
    validation = {"issuer": current_app.config["SUPABASE_URL"] + "/auth/v1", "audience": "authenticated",
                  "leeway": ISSUED_AT_SKEW}
    if jwt.get_unverified_header(token).get("alg") == "HS256":
        # Legacy projects publish no HMAC key. Supabase validates the exact
        # bearer first. Read claims only after it confirms the subject.
        user = provider("user", bearer=token)
        if not user or not user.get("id"):
            raise jwt.InvalidTokenError()
        claims = jwt.decode(token, options={
            **options, "verify_signature": False, "verify_exp": True, "verify_iat": True,
            "verify_nbf": True, "verify_iss": True, "verify_aud": True,
        }, **validation)
        if user["id"] != claims["sub"]:
            raise jwt.InvalidTokenError()
    else:
        verifier = current_app.extensions["jwks"]
        claims = jwt.decode(token, verifier.get_signing_key_from_jwt(token), algorithms=["ES256", "RS256"],
                            options=options, **validation)
    # Allow small differences between the provider and worker clocks when a
    # token is issued. Keep expiry strict so refresh starts immediately.
    if float(claims["exp"]) <= time():
        raise jwt.ExpiredSignatureError()
    if claims["role"] != "authenticated" or claims["is_anonymous"] is not False:
        raise jwt.InvalidTokenError()
    try:
        subject = UUID(claims["sub"])
        UUID(claims["session_id"])
    except (ValueError, TypeError, AttributeError):
        raise jwt.InvalidTokenError() from None
    if str(subject) not in current_app.config["JC_ALLOWED_SUBJECTS"]:
        raise jwt.InvalidTokenError()
    g.verified_subject = subject
    g.verified_access_token = token
    g.verified_claims = {key: claims[key] for key in ("sub", "role", "aud", "session_id", "aal") if key in claims}


def cookie_name(kind):
    return ("__Host-" if current_app.config["SESSION_COOKIE_SECURE"] else "") + "jc-" + kind


def establish(result, *, login=False):
    if not result or not all(isinstance(result.get(k), str) and result[k] for k in ("access_token", "refresh_token")):
        return False
    try:
        verify(result["access_token"])
    except jwt.PyJWTError:
        return False
    if login:
        session.clear()
        session.permanent = True
        session["auth_deadline"] = int(time()) + SESSION_AGE
        session["auth_session_id"] = g.verified_claims["session_id"]
        session["auth_subject"] = str(g.verified_subject)
    elif not matches_session():
        return False
    g.auth_tokens = (result["access_token"], result["refresh_token"])
    return True


def remaining_session():
    deadline = session.get("auth_deadline")
    if type(deadline) is not int or not session.get("auth_session_id") or not session.get("auth_subject"):
        return 0
    return max(0, min(SESSION_AGE, int(deadline - time())))


def matches_session():
    return (remaining_session() > 0
            and session["auth_session_id"] == g.verified_claims["session_id"]
            and session["auth_subject"] == str(g.verified_subject))


@auth.route("/login", methods=["GET", "POST"])
def login():
    if current_app.config["JC_AUTH_MODE"] == "trusted_local":
        return redirect(url_for("home.index"))
    error = None
    if request.method == "POST":
        result = provider("token?grant_type=password", {"email": request.form.get("email", ""), "password": request.form.get("password", "")})
        if establish(result, login=True):
            return redirect(url_for("home.index"), 303)
        error = "Unable to sign in with those details."
    return render_template("auth/login.html", error=error), 401 if error else 200


@auth.post("/logout")
def logout():
    access = getattr(g, "auth_tokens", None) or (request.cookies.get(cookie_name("access")),)
    g.auth_tokens = ()
    session.clear()
    if access[0]:
        provider("logout?scope=local", {}, access[0])
    return redirect(url_for("auth.login"), 303)


def gate():
    config = current_app.config
    if config["JC_AUTH_MODE"] == "trusted_local":
        if not loopback():
            abort(403)
        return
    if not request.is_secure and (not config["JC_LOOPBACK_HTTP"] or not loopback()):
        abort(403)
    if request.endpoint in {"static", "auth.login", "release"}:
        return
    if remaining_session():
        try:
            verify(request.cookies.get(cookie_name("access")))
            if matches_session():
                return
        except (jwt.ExpiredSignatureError, jwt.InvalidTokenError, jwt.PyJWKClientError):
            pass
        refresh = request.cookies.get(cookie_name("refresh"))
        if refresh and establish(provider("token?grant_type=refresh_token", {"refresh_token": refresh})):
            return
    session.clear()
    g.auth_tokens = ()
    if request.method not in ("GET", "HEAD") or request.is_json or request.accept_mimetypes.best == "application/json":
        return jsonify(error="Sign in required"), 401
    return redirect(url_for("auth.login"))


def cookies(response):
    if current_app.config["JC_AUTH_MODE"] == "supabase":
        response.headers["Cache-Control"] = "private, no-store"
        if hasattr(g, "auth_tokens"):
            for index,kind in enumerate(("access", "refresh")):
                value = g.auth_tokens[index] if g.auth_tokens else ""
                response.set_cookie(cookie_name(kind), value, max_age=remaining_session() if value else 0,
                                    secure=current_app.config["SESSION_COOKIE_SECURE"], httponly=True, samesite="Lax", path="/")
    return response


def init_auth(app):
    with app.app_context():
        engine = db.engine
    pg = engine.dialect.name == "postgresql"
    mode = app.config.get("JC_AUTH_MODE") or os.getenv("JC_AUTH_MODE") or ("supabase" if pg else "trusted_local")
    hosted = bool(os.getenv("VERCEL") or os.getenv("VERCEL_ENV") or os.getenv("FLASK_ENV") == "production")
    if mode not in ("supabase", "trusted_local") or (mode == "trusted_local" and (pg or hosted)):
        raise ValueError("Unsafe authentication mode")
    app.config["JC_AUTH_MODE"] = mode
    if mode == "supabase":
        schema = app.config.get("JC_DATABASE_SCHEMA", "joshs_corner_stage2b")
        if schema not in {"joshs_corner_stage2b", "joshs_corner_production"}:
            raise ValueError("Unsafe application schema")
        for key in ("SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY", "JC_ALLOWED_SUBJECTS"):
            app.config.setdefault(key, os.getenv(key, ""))
        dev_http = os.getenv("JC_LOOPBACK_HTTP") == "1" and not hosted
        app.config.update(JC_LOOPBACK_HTTP=dev_http, SESSION_COOKIE_SECURE=not dev_http,
                          SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                          PERMANENT_SESSION_LIFETIME=timedelta(seconds=SESSION_AGE),
                          SESSION_REFRESH_EACH_REQUEST=False)
        app.config["JC_ALLOWED_SUBJECTS"] = set(app.config["JC_ALLOWED_SUBJECTS"].split(","))
        issuer = app.config["SUPABASE_URL"]
        if issuer and not re.fullmatch(r"https://[a-z0-9]{20}\.supabase\.co", issuer):
            raise ValueError("Invalid Supabase project origin")
        app.extensions["jwks"] = jwt.PyJWKClient(issuer + "/auth/v1/.well-known/jwks.json", timeout=5) if issuer else None

        @app.before_request
        def require_safe_configuration():
            if (not pg or not issuer or not app.config["SUPABASE_PUBLISHABLE_KEY"].startswith("sb_publishable_")
                    or (engine.url.username or "").split(".")[0] != "jc_request"
                    or len(app.secret_key or "") < 32 or not app.config.get("WTF_CSRF_ENABLED", True)
                    or app.debug or not app.config["JC_ALLOWED_SUBJECTS"] - {""}):
                abort(503)
            if not app.config["SESSION_COOKIE_SECURE"] and not (dev_http and loopback()):
                abort(403)

        @event.listens_for(engine, "begin")
        def bind_identity(connection):
            if not has_request_context():
                return
            if not hasattr(g, "verified_claims"):
                abort(401)
            safe_role = connection.exec_driver_sql("""
                SELECT NOT rolsuper AND NOT rolbypassrls AND NOT rolcreaterole
                    AND NOT rolcreatedb AND NOT rolinherit AND rolname = 'jc_request'
                FROM pg_roles WHERE rolname = session_user
            """).scalar_one()
            if not safe_role:
                abort(503)
            connection.execute(text("SELECT set_config('request.jwt.claims', :claims, true)"),
                               {"claims": json.dumps(g.verified_claims)})
            connection.exec_driver_sql("SET LOCAL ROLE authenticated")
            connection.exec_driver_sql(f"SET LOCAL search_path TO {schema}")
    app.register_blueprint(auth)
    app.before_request(gate)
    app.after_request(cookies)
