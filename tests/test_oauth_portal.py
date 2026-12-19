"""End-to-end tests for OAuth 2.0 + PKCE, Ariana SSO, Client Portal and Superadmin policies in Ariana LLM."""

from __future__ import annotations

import base64
import hashlib
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from app.auth.portal_auth import sign_ariana_sso_token
from app.config import get_settings, reset_settings_cache
from app.db.database import get_session_factory, init_db
from app.db.seed import run_seed
from app.main import app


def _make_pkce() -> tuple[str, str]:
    verifier = "test_verifier_1234567890_abcdef_llm"
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def _setup_app(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'llm_oauth_test.db').as_posix()}")
    monkeypatch.setenv("ADMIN_BOOTSTRAP_USER", "admin")
    monkeypatch.setenv("ADMIN_BOOTSTRAP_PASSWORD", "secret_admin_password")
    monkeypatch.setenv("ARIANA_OAUTH_CLIENT_ID", "eva_crm")
    monkeypatch.setenv("ARIANA_OAUTH_CLIENT_SECRET", "eva_secret_test")
    monkeypatch.setenv("ARIANA_SSO_SECRET", "sso_secret_test")
    reset_settings_cache()
    init_db()
    db = get_session_factory()()
    try:
        run_seed(db)
    finally:
        db.close()
    return TestClient(app)


def test_llm_oauth_sso_create_detect_rotate_and_portal_isolation(tmp_path, monkeypatch):
    client = _setup_app(tmp_path, monkeypatch)
    settings = get_settings()
    redirect_uri = "https://clinicasancho.sigcrm.pro/integraciones-cuentas/callback/ariana-llm"
    verifier, challenge = _make_pkce()

    sso_a = sign_ariana_sso_token(
        {
            "email": "john@clinicasancho.com",
            "name": "John Tello",
            "tenant_domain": "clinicasancho.sigcrm.pro",
            "org_name": "Clínica Sancho",
        },
        settings.ariana_sso_secret,
    )

    r_auth = client.get(
        "/oauth/authorize",
        params={
            "client_id": "eva_crm",
            "redirect_uri": redirect_uri,
            "state": "st_llm_1",
            "code_challenge": challenge,
            "origin_domain": "clinicasancho.sigcrm.pro",
            "origin_label": "Clínica Sancho",
            "sso_hint": sso_a,
        },
    )
    assert r_auth.status_code == 200
    assert "Clínica Sancho" in r_auth.text
    assert "POSTPAID" in r_auth.text

    r_app = client.post(
        "/oauth/authorize/approve",
        data={
            "client_id": "eva_crm",
            "redirect_uri": redirect_uri,
            "state": "st_llm_1",
            "code_challenge": challenge,
            "origin_domain": "clinicasancho.sigcrm.pro",
            "origin_label": "Clínica Sancho",
            "decision": "approve",
            "action_mode": "create",
        },
        follow_redirects=False,
    )
    assert r_app.status_code == 302
    code = parse_qs(urlparse(r_app.headers["location"]).query)["code"][0]

    r_tok = client.post(
        "/oauth/token",
        json={
            "client_id": "eva_crm",
            "client_secret": "eva_secret_test",
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        },
    )
    assert r_tok.status_code == 200
    body = r_tok.json()
    assert body["access_token"].startswith("ak_live_")
    assert body["organization"]["billing_mode"] == "postpaid"
    assert body["authorized_by"]["email"] == "john@clinicasancho.com"
    key1_id = body["key_id"]
    key1_token = body["access_token"]

    # Works against /v1/models
    assert client.get("/v1/models", headers={"Authorization": f"Bearer {key1_token}"}).status_code == 200

    # Second authorize detects existing key & rotates cleanly
    r_auth2 = client.get(
        "/oauth/authorize",
        params={
            "client_id": "eva_crm",
            "redirect_uri": redirect_uri,
            "state": "st_llm_2",
            "code_challenge": challenge,
            "origin_domain": "clinicasancho.sigcrm.pro",
        },
    )
    assert r_auth2.status_code == 200
    assert "Este entorno ya tiene un token activo" in r_auth2.text

    r_app2 = client.post(
        "/oauth/authorize/approve",
        data={
            "client_id": "eva_crm",
            "redirect_uri": redirect_uri,
            "state": "st_llm_2",
            "code_challenge": challenge,
            "origin_domain": "clinicasancho.sigcrm.pro",
            "decision": "approve",
            "action_mode": "rotate",
        },
        follow_redirects=False,
    )
    code2 = parse_qs(urlparse(r_app2.headers["location"]).query)["code"][0]
    r_tok2 = client.post(
        "/oauth/token",
        json={
            "client_id": "eva_crm",
            "client_secret": "eva_secret_test",
            "code": code2,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        },
    )
    assert r_tok2.status_code == 200
    key2_token = r_tok2.json()["access_token"]
    assert key2_token != key1_token
    assert client.get("/v1/models", headers={"Authorization": f"Bearer {key1_token}"}).status_code in (401, 403)
    assert client.get("/v1/models", headers={"Authorization": f"Bearer {key2_token}"}).status_code == 200

    # Portal isolation for Org B
    client_b = TestClient(app)
    sso_b = sign_ariana_sso_token(
        {
            "email": "maria@otraempresa.com",
            "name": "Maria",
            "tenant_domain": "otraempresa.sigcrm.pro",
            "org_name": "Otra Empresa",
        },
        settings.ariana_sso_secret,
    )
    assert client_b.get("/portal/sso", params={"token": sso_b}, follow_redirects=False).status_code == 302
    assert client_b.get("/portal/api/keys").json()["items"] == []
    assert client_b.post(f"/portal/api/keys/{key1_id}/toggle").status_code == 404


def test_llm_public_registration_switch_and_redirect_whitelist(tmp_path, monkeypatch):
    client = _setup_app(tmp_path, monkeypatch)

    assert (
        client.post(
            "/portal/api/register",
            json={"email": "ext@acme.com", "name": "Acme", "org_name": "Acme Corp", "password": "password123"},
        ).status_code
        == 403
    )

    assert (
        client.get(
            "/oauth/authorize",
            params={"client_id": "eva_crm", "redirect_uri": "https://evil.attacker.com/steal"},
        ).status_code
        == 400
    )

    r_adm = client.post("/api/admin/auth/login", json={"identifier": "admin", "password": "secret_admin_password"})
    assert r_adm.status_code == 200
    r_upd = client.put("/admin/api/platform-settings", json={"allow_public_registration": True})
    assert r_upd.status_code == 200
    assert r_upd.json()["settings"]["allow_public_registration"] is True

    r_ok = client.post(
        "/portal/api/register",
        json={"email": "ext@acme.com", "name": "Acme", "org_name": "Acme Corp", "password": "password123"},
    )
    assert r_ok.status_code == 201


def test_llm_portal_filters_csv_and_direct_password(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from decimal import Decimal
    from app.db.models import UsageLog

    client = _setup_app(tmp_path, monkeypatch)
    settings = get_settings()
    redirect_uri = "https://demo.sigcrm.pro/integraciones-cuentas/callback/ariana-llm"
    verifier, challenge = _make_pkce()
    sso = sign_ariana_sso_token(
        {"email": "ana@demo.com", "name": "Ana", "tenant_domain": "demo.sigcrm.pro", "org_name": "Demo Co"},
        settings.ariana_sso_secret,
    )
    assert client.get(
        "/oauth/authorize",
        params={"client_id": "eva_crm", "redirect_uri": redirect_uri, "state": "s1", "code_challenge": challenge, "origin_domain": "demo.sigcrm.pro", "sso_hint": sso},
    ).status_code == 200

    # Login without password gives friendly SSO hint
    r_no_pw = client.post("/portal/api/login", json={"email": "ana@demo.com", "password": "any"})
    assert r_no_pw.status_code == 401
    assert "SSO" in r_no_pw.json()["detail"]

    # Render /portal HTML cleanly
    r_html = client.get("/portal")
    assert r_html.status_code == 200
    assert "Consumo por Modelo" in r_html.text

    # Set optional direct password & verify login works
    assert client.post("/portal/api/password", json={"new_password": "MiClaveSegura123"}).status_code == 200
    c2 = TestClient(app)
    assert c2.post("/portal/api/login", json={"email": "ana@demo.com", "password": "MiClaveSegura123"}).status_code == 200

    # Create key and insert 2 usage logs on different models
    r_app = client.post(
        "/oauth/authorize/approve",
        data={"client_id": "eva_crm", "redirect_uri": redirect_uri, "state": "s1", "code_challenge": challenge, "origin_domain": "demo.sigcrm.pro", "decision": "approve", "action_mode": "create"},
        follow_redirects=False,
    )
    code = parse_qs(urlparse(r_app.headers["location"]).query)["code"][0]
    key_id = client.post(
        "/oauth/token",
        json={"client_id": "eva_crm", "client_secret": "eva_secret_test", "code": code, "redirect_uri": redirect_uri, "code_verifier": verifier},
    ).json()["key_id"]

    db = get_session_factory()()
    try:
        db.add_all([
            UsageLog(request_id="r1", api_key_id=key_id, model_alias="ariana-pro", backend_model="qwen3:14b", prompt_tokens=100, completion_tokens=50, total_tokens=150, cost_usd=Decimal("0.0020"), total_ms=500, status_code=200, created_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)),
            UsageLog(request_id="r2", api_key_id=key_id, model_alias="ariana-ocr-es", backend_model="qwen3-vl:8b-instruct", prompt_tokens=1000, completion_tokens=200, total_tokens=1200, cost_usd=Decimal("0.0050"), total_ms=1200, status_code=200, created_at=datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)),
        ])
        db.commit()
    finally:
        db.close()

    # Filter all models across December
    d_all = client.get("/portal/api/dashboard", params={"date_from": "2026-12-01", "date_to": "2026-12-31"}).json()
    assert d_all["dashboard"]["requests"] == 2
    assert d_all["dashboard"]["total_tokens"] == 1350
    assert len(d_all["by_model"]) == 2

    # Filter single model
    d_one = client.get("/portal/api/dashboard", params={"date_from": "2026-12-01", "date_to": "2026-12-31", "model": "ariana-ocr-es"}).json()
    assert d_one["dashboard"]["requests"] == 1
    assert d_one["dashboard"]["total_tokens"] == 1200

    # Filter narrower date range (only Dec 10)
    d_date = client.get("/portal/api/dashboard", params={"date_from": "2026-12-09", "date_to": "2026-12-11"}).json()
    assert d_date["dashboard"]["requests"] == 1
    assert d_date["by_model"][0]["model_alias"] == "ariana-pro"

    # CSV export
    r_csv = client.get("/portal/api/export.csv", params={"date_from": "2026-12-01", "date_to": "2026-12-31", "model": "ariana-ocr-es"})
    assert r_csv.status_code == 200
    assert "ariana-ocr-es" in r_csv.text
    assert "ariana-pro" not in r_csv.text
