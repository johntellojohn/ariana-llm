"""OAuth 2.0 + PKCE, Ariana SSO, Client Portal (/portal), and Superadmin OAuth/Org endpoints for Ariana LLM."""

from __future__ import annotations

import json
import re
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session
import csv
import io

from app.auth.admin_auth import require_admin
from app.auth.portal_auth import (
    clear_portal_session_cookie,
    get_optional_portal_context,
    list_user_orgs,
    normalize_domain,
    redirect_uri_matches_patterns,
    require_portal_api,
    set_portal_session_cookie,
    verify_ariana_sso_token,
    verify_pkce_s256,
)
from app.config import generate_api_key, get_settings, hash_api_key, hash_password, verify_password
from app.db.database import get_db
from app.db.models import (
    AdminUser,
    ApiKey,
    OAuthAuthCode,
    OAuthClient,
    Organization,
    OrganizationMember,
    PlatformSetting,
    PortalUser,
    UsageLog,
)

router = APIRouter(tags=["oauth-portal"])
TEMPLATES = Jinja2Templates(directory=str(Path(__file__).resolve().parent.parent / "web" / "templates"))

DEFAULT_PLATFORM_SETTINGS = {
    "allow_public_registration": "0",
    "default_eva_billing_mode": "postpaid",
    "default_independent_billing_mode": "prepaid",
}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _is_secure_request(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").lower() == "https"


def _append_query(url: str, params: dict[str, str]) -> str:
    parsed = urlparse(url)
    existing = dict(parse_qsl(parsed.query, keep_blank_values=True))
    existing.update({k: v for k, v in params.items() if v is not None})
    return urlunparse(parsed._replace(query=urlencode(existing)))


def _slugify(text: str) -> str:
    clean = re.sub(r"[^a-z0-9]+", "-", (text or "").strip().lower()).strip("-")
    return clean[:48] or f"org-{secrets.token_hex(3)}"


def ensure_oauth_seed(db: Session) -> None:
    settings = get_settings()
    for key, val in DEFAULT_PLATFORM_SETTINGS.items():
        if not db.get(PlatformSetting, key):
            db.add(PlatformSetting(key=key, value=val))

    eva_client = db.scalar(select(OAuthClient).where(OAuthClient.client_id == settings.ariana_oauth_client_id))
    secret_hash = hash_api_key(settings.ariana_oauth_client_secret)
    if not eva_client:
        db.add(
            OAuthClient(
                client_id=settings.ariana_oauth_client_id,
                client_secret_hash=secret_hash,
                name="Ariana CRM / EVA",
                description="Integración nativa 1-click para todos los entornos y demos de EVA.",
                allowed_redirect_patterns=settings.ariana_oauth_allowed_redirects,
                is_first_party=True,
                is_active=True,
            )
        )
    elif eva_client.is_first_party:
        eva_client.client_secret_hash = secret_hash
        eva_client.allowed_redirect_patterns = settings.ariana_oauth_allowed_redirects
    db.commit()


def _get_platform_settings(db: Session) -> dict[str, Any]:
    rows = db.scalars(select(PlatformSetting)).all()
    raw = {r.key: r.value for r in rows}
    return {
        "allow_public_registration": raw.get("allow_public_registration", "0") == "1",
        "default_eva_billing_mode": raw.get("default_eva_billing_mode", "postpaid") or "postpaid",
        "default_independent_billing_mode": raw.get("default_independent_billing_mode", "prepaid") or "prepaid",
    }


def _upsert_eva_sso_identity(
    db: Session,
    *,
    email: str,
    name: str,
    tenant_domain: str,
    org_name: str,
    role: str = "owner",
) -> tuple[PortalUser, Organization]:
    clean_email = email.strip().lower()
    clean_name = (name or clean_email.split("@")[0]).strip()[:120]
    clean_domain = normalize_domain(tenant_domain)
    clean_org = (org_name or clean_domain or clean_name).strip()[:120]
    clean_role = role if role in ("owner", "admin", "viewer") else "owner"
    cfg = _get_platform_settings(db)

    user = db.scalar(select(PortalUser).where(PortalUser.email == clean_email))
    if user:
        user.name = clean_name
        user.last_login_at = _utcnow()
        user.is_active = True
    else:
        user = PortalUser(
            email=clean_email,
            name=clean_name,
            password_hash=None,
            auth_provider="ariana_sso",
            is_active=True,
            last_login_at=_utcnow(),
        )
        db.add(user)
        db.flush()

    org = None
    if clean_domain:
        org = db.scalar(
            select(Organization).where(
                Organization.tenant_domain == clean_domain,
                Organization.account_type == "eva_tenant",
            )
        )
    if org:
        if clean_org and org.name != clean_org:
            org.name = clean_org
    else:
        base_slug = _slugify(clean_domain or clean_org)
        slug = base_slug
        suffix = 1
        while db.scalar(select(Organization).where(Organization.slug == slug)):
            suffix += 1
            slug = f"{base_slug}-{suffix}"
        org = Organization(
            slug=slug,
            name=clean_org,
            account_type="eva_tenant",
            tenant_domain=clean_domain,
            billing_mode=cfg["default_eva_billing_mode"],
            is_active=True,
        )
        db.add(org)
        db.flush()

    member = db.scalar(
        select(OrganizationMember).where(
            OrganizationMember.organization_id == org.id,
            OrganizationMember.user_id == user.id,
        )
    )
    if not member:
        db.add(OrganizationMember(organization_id=org.id, user_id=user.id, role=clean_role))
    db.commit()
    db.refresh(user)
    db.refresh(org)
    return user, org


def _find_active_key_for_origin(db: Session, *, organization_id: int, origin_domain: str) -> ApiKey | None:
    clean_domain = normalize_domain(origin_domain)
    if not clean_domain:
        return None
    return db.scalar(
        select(ApiKey)
        .where(
            ApiKey.organization_id == int(organization_id),
            ApiKey.origin_domain == clean_domain,
            ApiKey.is_active.is_(True),
        )
        .order_by(ApiKey.id.desc())
        .limit(1)
    )


class PortalLoginBody(BaseModel):
    email: str = Field(..., min_length=3)
    password: str = Field(..., min_length=1)


class PortalRegisterBody(BaseModel):
    email: str = Field(..., min_length=3)
    name: str = Field(..., min_length=2)
    org_name: str = Field(..., min_length=2)
    password: str = Field(..., min_length=8)


class SwitchOrgBody(BaseModel):
    organization_id: int


class PortalPasswordBody(BaseModel):
    new_password: str = Field(..., min_length=8, max_length=128)


class OAuthTokenBody(BaseModel):
    grant_type: str = "authorization_code"
    client_id: str
    client_secret: str
    code: str
    redirect_uri: str
    code_verifier: str = ""


class PlatformSettingsBody(BaseModel):
    allow_public_registration: bool | None = None
    default_eva_billing_mode: str | None = None
    default_independent_billing_mode: str | None = None


class CreateOAuthClientBody(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    description: str = ""
    client_id: str | None = None
    allowed_redirect_patterns: str = Field(..., min_length=8)


# ───────────────────────────────────────────────────────────────────────────
# OAUTH 2.0 + PKCE + ARIANA SSO
# ───────────────────────────────────────────────────────────────────────────


@router.get("/oauth/authorize", response_class=HTMLResponse, include_in_schema=False)
def oauth_authorize_page(
    request: Request,
    client_id: str = Query(...),
    redirect_uri: str = Query(...),
    state: str = Query(""),
    code_challenge: str = Query(""),
    scope: str = Query("chat vision embeddings"),
    origin_domain: str = Query(""),
    origin_label: str = Query(""),
    sso_hint: str = Query(""),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    client = db.scalar(
        select(OAuthClient).where(OAuthClient.client_id == client_id.strip(), OAuthClient.is_active.is_(True))
    )
    if not client:
        return TEMPLATES.TemplateResponse(
            request=request,
            name="oauth_authorize.html",
            context={"service_name": "Ariana LLM", "error": f"Aplicación OAuth no reconocida ({client_id})."},
            status_code=400,
        )

    if not redirect_uri_matches_patterns(redirect_uri, client.allowed_redirect_patterns):
        return TEMPLATES.TemplateResponse(
            request=request,
            name="oauth_authorize.html",
            context={
                "service_name": "Ariana LLM",
                "error": "La URL de retorno (redirect_uri) no está autorizada para esta aplicación.",
            },
            status_code=400,
        )

    resolved_domain = normalize_domain(origin_domain or urlparse(redirect_uri).netloc)
    resolved_label = (origin_label or resolved_domain or client.name).strip()
    platform_cfg = _get_platform_settings(db)

    portal_ctx = get_optional_portal_context(request, db)
    pending_cookie: tuple[int, int] | None = None

    if client.is_first_party and sso_hint:
        claims = verify_ariana_sso_token(sso_hint, settings.ariana_sso_secret)
        if claims:
            user, org = _upsert_eva_sso_identity(
                db,
                email=str(claims["email"]),
                name=str(claims.get("name") or claims["email"]),
                tenant_domain=str(claims.get("tenant_domain") or resolved_domain),
                org_name=str(claims.get("org_name") or resolved_label),
                role=str(claims.get("role") or "owner"),
            )
            orgs = list_user_orgs(db, user.id)
            active_org = next((o for o in orgs if o["id"] == org.id), orgs[0])
            portal_ctx = {
                "user": {"id": user.id, "email": user.email, "name": user.name},
                "org": active_org,
                "orgs": orgs,
            }
            pending_cookie = (user.id, org.id)
            if org.tenant_domain:
                resolved_domain = normalize_domain(org.tenant_domain)
            if org.name:
                resolved_label = org.name

    existing_key = None
    if portal_ctx:
        existing_key = _find_active_key_for_origin(
            db,
            organization_id=int(portal_ctx["org"]["id"]),
            origin_domain=resolved_domain,
        )

    resp = TEMPLATES.TemplateResponse(
        request=request,
        name="oauth_authorize.html",
        context={
            "service_name": "Ariana LLM",
            "service_capabilities": "Chat Completions, Visión/OCR, Razonamiento y Embeddings en GPU propia",
            "error": None,
            "client": client,
            "portal_ctx": portal_ctx,
            "existing_key": existing_key,
            "allow_public_registration": platform_cfg["allow_public_registration"],
            "default_billing_mode": platform_cfg["default_eva_billing_mode"]
            if client.is_first_party
            else platform_cfg["default_independent_billing_mode"],
            "oauth_params": {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "state": state,
                "code_challenge": code_challenge,
                "scope": scope,
                "origin_domain": resolved_domain,
                "origin_label": resolved_label,
            },
        },
    )
    if pending_cookie:
        set_portal_session_cookie(
            resp,
            user_id=pending_cookie[0],
            org_id=pending_cookie[1],
            secure=_is_secure_request(request),
        )
    return resp


@router.post("/oauth/authorize/approve", include_in_schema=False)
def oauth_authorize_approve(
    request: Request,
    client_id: str = Form(...),
    redirect_uri: str = Form(...),
    state: str = Form(""),
    code_challenge: str = Form(""),
    scope: str = Form("chat vision embeddings"),
    origin_domain: str = Form(""),
    origin_label: str = Form(""),
    organization_id: int = Form(0),
    decision: str = Form("approve"),
    action_mode: str = Form("create"),
    db: Session = Depends(get_db),
):
    client = db.scalar(
        select(OAuthClient).where(OAuthClient.client_id == client_id.strip(), OAuthClient.is_active.is_(True))
    )
    if not client or not redirect_uri_matches_patterns(redirect_uri, client.allowed_redirect_patterns):
        raise HTTPException(status_code=400, detail="Solicitud OAuth inválida.")

    if decision != "approve":
        return RedirectResponse(url=_append_query(redirect_uri, {"error": "access_denied", "state": state}), status_code=302)

    portal_ctx = get_optional_portal_context(request, db)
    if not portal_ctx:
        raise HTTPException(status_code=401, detail="Debes iniciar sesión antes de autorizar.")

    target_org = portal_ctx["org"]
    if organization_id > 0:
        found = next((o for o in portal_ctx["orgs"] if o["id"] == int(organization_id)), None)
        if found:
            target_org = found

    clean_domain = normalize_domain(origin_domain or urlparse(redirect_uri).netloc)
    existing = _find_active_key_for_origin(db, organization_id=int(target_org["id"]), origin_domain=clean_domain)
    resolved_mode = "rotate" if (action_mode == "rotate" and existing) else "create"
    scopes = [s.strip() for s in scope.replace(",", " ").split() if s.strip()] or ["chat", "vision", "embeddings"]

    raw_code = f"akcode_{secrets.token_urlsafe(32)}"
    db.add(
        OAuthAuthCode(
            code_hash=hash_api_key(raw_code),
            client_id=client.client_id,
            user_id=int(portal_ctx["user"]["id"]),
            organization_id=int(target_org["id"]),
            redirect_uri=redirect_uri,
            origin_domain=clean_domain,
            origin_label=(origin_label or target_org["name"]).strip()[:140],
            action_mode=resolved_mode,
            existing_key_id=existing.id if existing else None,
            scopes_json=json.dumps(scopes),
            code_challenge=code_challenge.strip(),
            expires_at=_utcnow() + timedelta(seconds=90),
        )
    )
    db.commit()
    return RedirectResponse(url=_append_query(redirect_uri, {"code": raw_code, "state": state}), status_code=302)


@router.post("/oauth/token")
def oauth_token_exchange(body: OAuthTokenBody, db: Session = Depends(get_db)):
    settings = get_settings()
    client = db.scalar(
        select(OAuthClient).where(OAuthClient.client_id == body.client_id.strip(), OAuthClient.is_active.is_(True))
    )
    if not client or not secrets.compare_digest(client.client_secret_hash, hash_api_key(body.client_secret.strip())):
        raise HTTPException(status_code=401, detail="Credenciales de cliente OAuth inválidas.")

    code_row = db.scalar(select(OAuthAuthCode).where(OAuthAuthCode.code_hash == hash_api_key(body.code.strip())))
    now = _utcnow()
    if (
        not code_row
        or code_row.used_at is not None
        or code_row.client_id != client.client_id
        or code_row.redirect_uri != body.redirect_uri
    ):
        raise HTTPException(status_code=400, detail="Código de autorización inválido o ya utilizado.")

    exp = code_row.expires_at
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    if exp < now:
        raise HTTPException(status_code=400, detail="Código de autorización expirado.")

    if code_row.code_challenge and not verify_pkce_s256(body.code_verifier, code_row.code_challenge):
        raise HTTPException(status_code=400, detail="Verificación PKCE inválida.")

    code_row.used_at = now
    user = db.get(PortalUser, code_row.user_id)
    org = db.get(Organization, code_row.organization_id)
    if not user or not org:
        raise HTTPException(status_code=400, detail="Usuario u organización no disponibles.")

    origin_domain = normalize_domain(code_row.origin_domain)
    origin_label = str(code_row.origin_label or org.name or origin_domain)
    key_name = origin_label if origin_label else (origin_domain or "Conexión OAuth")
    if origin_domain and origin_domain not in key_name.lower():
        key_name = f"{key_name} ({origin_domain})"

    raw_key, key_prefix, key_hash = generate_api_key("live")
    api_key = ApiKey(
        name=key_name[:120],
        owner_label=org.name[:120],
        environment="prod",
        key_prefix=key_prefix,
        key_hash=key_hash,
        allowed_models_json='["*"]',
        billing_mode=org.billing_mode or "postpaid",
        rpm_limit=120,
        is_active=True,
        notes=f"Conectado vía {client.name} por {user.email}",
        organization_id=org.id,
        created_by_user_id=user.id,
        created_by_email=user.email,
        created_by_name=user.name,
        origin_type="eva_oauth" if client.is_first_party else "external_oauth",
        origin_domain=origin_domain,
        oauth_client_id=client.client_id,
    )
    db.add(api_key)
    db.flush()

    if code_row.action_mode == "rotate" and code_row.existing_key_id:
        old_key = db.get(ApiKey, code_row.existing_key_id)
        if old_key and old_key.organization_id == org.id and old_key.id != api_key.id:
            old_key.is_active = False
            old_key.replaced_by_key_id = api_key.id

    db.commit()
    base_url = settings.public_base_url.rstrip("/")
    return {
        "ok": True,
        "access_token": raw_key,
        "token_type": "Bearer",
        "key_id": api_key.id,
        "key_prefix": key_prefix,
        "action_mode": code_row.action_mode,
        "organization": {
            "id": org.id,
            "name": org.name,
            "tenant_domain": org.tenant_domain or origin_domain,
            "billing_mode": org.billing_mode or "postpaid",
        },
        "authorized_by": {"email": user.email, "name": user.name},
        "service_url": f"{base_url}/v1",
        "portal_url": f"{base_url}/portal",
    }


# ───────────────────────────────────────────────────────────────────────────
# CLIENT PORTAL (/portal) — STRICTLY SCOPED TO USER'S ORGANIZATION
# ───────────────────────────────────────────────────────────────────────────


@router.get("/portal/sso", include_in_schema=False)
def portal_sso_entrypoint(request: Request, token: str = Query(...), db: Session = Depends(get_db)):
    settings = get_settings()
    claims = verify_ariana_sso_token(token, settings.ariana_sso_secret)
    if not claims:
        return RedirectResponse(url="/portal/login?error=sso_expired", status_code=302)

    user, org = _upsert_eva_sso_identity(
        db,
        email=str(claims["email"]),
        name=str(claims.get("name") or claims["email"]),
        tenant_domain=str(claims.get("tenant_domain") or ""),
        org_name=str(claims.get("org_name") or claims.get("tenant_domain") or "Mi Organización"),
        role=str(claims.get("role") or "owner"),
    )
    resp = RedirectResponse(url="/portal", status_code=302)
    set_portal_session_cookie(resp, user_id=user.id, org_id=org.id, secure=_is_secure_request(request))
    return resp


@router.get("/portal/login", response_class=HTMLResponse, include_in_schema=False)
def portal_login_page(request: Request, db: Session = Depends(get_db)):
    if get_optional_portal_context(request, db):
        return RedirectResponse(url="/portal", status_code=302)
    cfg = _get_platform_settings(db)
    return TEMPLATES.TemplateResponse(
        request=request,
        name="portal_login.html",
        context={
            "service_name": "Ariana LLM",
            "allow_public_registration": cfg["allow_public_registration"],
        },
    )


@router.get("/portal", response_class=HTMLResponse, include_in_schema=False)
def portal_page(request: Request, db: Session = Depends(get_db)):
    portal_ctx = get_optional_portal_context(request, db)
    if not portal_ctx:
        return RedirectResponse(url="/portal/login", status_code=302)
    settings = get_settings()
    return TEMPLATES.TemplateResponse(
        request=request,
        name="portal.html",
        context={
            "service_name": "Ariana LLM",
            "public_base_url": settings.public_base_url.rstrip("/"),
            "user": portal_ctx["user"],
            "org": portal_ctx["org"],
            "orgs": portal_ctx["orgs"],
        },
    )


@router.post("/portal/api/login")
def portal_api_login(request: Request, body: PortalLoginBody, db: Session = Depends(get_db)):
    clean_email = body.email.strip().lower()
    user = db.scalar(select(PortalUser).where(PortalUser.email == clean_email, PortalUser.is_active.is_(True)))
    if user and not user.password_hash:
        raise HTTPException(
            status_code=401,
            detail="Esta cuenta se conectó desde EVA (SSO) y aún no tiene contraseña directa. Entra desde EVA → Integraciones y define una contraseña opcional dentro del Portal.",
        )
    if not user or not user.password_hash or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Correo o contraseña incorrectos.")
    orgs = list_user_orgs(db, user.id)
    if not orgs:
        raise HTTPException(status_code=403, detail="Tu usuario no tiene una organización activa.")
    user.last_login_at = _utcnow()
    db.commit()
    resp = JSONResponse({"ok": True, "user": {"id": user.id, "email": user.email, "name": user.name}, "org": orgs[0]})
    set_portal_session_cookie(resp, user_id=user.id, org_id=orgs[0]["id"], secure=_is_secure_request(request))
    return resp


@router.post("/portal/api/password")
def portal_set_password(body: PortalPasswordBody, ctx: dict = Depends(require_portal_api), db: Session = Depends(get_db)):
    user = db.get(PortalUser, int(ctx["user"]["id"]))
    if not user:
        raise HTTPException(status_code=404, detail="Usuario no encontrado.")
    user.password_hash = hash_password(body.new_password)
    if user.auth_provider == "ariana_sso":
        user.auth_provider = "both"
    db.commit()
    return {"ok": True, "message": "Contraseña de acceso directo actualizada correctamente."}


@router.post("/portal/api/register")
def portal_api_register(request: Request, body: PortalRegisterBody, db: Session = Depends(get_db)):
    cfg = _get_platform_settings(db)
    if not cfg["allow_public_registration"]:
        raise HTTPException(
            status_code=403,
            detail="El registro público de cuentas independientes está desactivado por el administrador.",
        )

    clean_email = body.email.strip().lower()
    if "@" not in clean_email:
        raise HTTPException(status_code=400, detail="Correo electrónico inválido.")
    if db.scalar(select(PortalUser).where(PortalUser.email == clean_email)):
        raise HTTPException(status_code=400, detail="Ya existe una cuenta registrada con ese correo.")

    user = PortalUser(
        email=clean_email,
        name=body.name.strip()[:120],
        password_hash=hash_password(body.password),
        auth_provider="local",
        is_active=True,
        last_login_at=_utcnow(),
    )
    db.add(user)
    db.flush()

    base_slug = _slugify(body.org_name)
    slug = base_slug
    suffix = 1
    while db.scalar(select(Organization).where(Organization.slug == slug)):
        suffix += 1
        slug = f"{base_slug}-{suffix}"

    org = Organization(
        slug=slug,
        name=body.org_name.strip()[:120],
        account_type="independent",
        tenant_domain="",
        billing_mode=cfg["default_independent_billing_mode"],
        is_active=True,
    )
    db.add(org)
    db.flush()
    db.add(OrganizationMember(organization_id=org.id, user_id=user.id, role="owner"))
    db.commit()

    resp = JSONResponse(
        {"ok": True, "user": {"id": user.id, "email": user.email, "name": user.name}, "org": {"id": org.id, "name": org.name}},
        status_code=201,
    )
    set_portal_session_cookie(resp, user_id=user.id, org_id=org.id, secure=_is_secure_request(request))
    return resp


@router.post("/portal/api/logout")
def portal_api_logout():
    resp = JSONResponse({"ok": True})
    clear_portal_session_cookie(resp)
    return resp


@router.post("/portal/api/switch-org")
def portal_switch_org(request: Request, body: SwitchOrgBody, ctx: dict = Depends(require_portal_api)):
    target = next((o for o in ctx["orgs"] if o["id"] == int(body.organization_id)), None)
    if not target:
        raise HTTPException(status_code=403, detail="No perteneces a esa organización.")
    resp = JSONResponse({"ok": True, "org": target})
    set_portal_session_cookie(
        resp,
        user_id=int(ctx["user"]["id"]),
        org_id=int(target["id"]),
        secure=_is_secure_request(request),
    )
    return resp


@router.get("/portal/api/me")
def portal_api_me(ctx: dict = Depends(require_portal_api)):
    return {"ok": True, "user": ctx["user"], "org": ctx["org"], "orgs": ctx["orgs"]}


def _parse_date_range(date_from: str | None, date_to: str | None, days: int = 30) -> tuple[datetime, datetime, str, str]:
    now = _utcnow()
    start_dt: datetime | None = None
    end_dt: datetime | None = None
    if date_from:
        try:
            start_dt = datetime.strptime(date_from.strip()[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            start_dt = None
    if date_to:
        try:
            end_dt = (
                datetime.strptime(date_to.strip()[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
                + timedelta(days=1)
                - timedelta(microseconds=1)
            )
        except ValueError:
            end_dt = None
    if start_dt is None:
        start_dt = (now - timedelta(days=max(1, days) - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    if end_dt is None:
        end_dt = now
    if end_dt < start_dt:
        start_dt, end_dt = end_dt.replace(hour=0, minute=0, second=0, microsecond=0), start_dt.replace(
            hour=23, minute=59, second=59, microsecond=999999
        )
    return start_dt, end_dt, start_dt.strftime("%Y-%m-%d"), end_dt.strftime("%Y-%m-%d")


def _resolve_org_key_ids(db: Session, org_id: int, key_id: int | None = None) -> tuple[list[ApiKey], list[int]]:
    keys = db.scalars(select(ApiKey).where(ApiKey.organization_id == org_id).order_by(ApiKey.id.desc())).all()
    if key_id is not None and key_id > 0:
        filtered = [k.id for k in keys if k.id == int(key_id)]
        return keys, filtered
    return keys, [k.id for k in keys]


@router.get("/portal/api/dashboard")
def portal_api_dashboard(
    days: int = 30,
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    model: str | None = Query(default=None),
    key_id: int | None = Query(default=None),
    ctx: dict = Depends(require_portal_api),
    db: Session = Depends(get_db),
):
    org_id = int(ctx["org"]["id"])
    start_dt, end_dt, from_ymd, to_ymd = _parse_date_range(date_from, date_to, days=days)
    all_keys, target_key_ids = _resolve_org_key_ids(db, org_id, key_id)
    all_org_key_ids = [k.id for k in all_keys]
    clean_model = (model or "").strip()

    available_models: list[str] = []
    if all_org_key_ids:
        used_models = db.scalars(
            select(UsageLog.model_alias)
            .where(UsageLog.api_key_id.in_(all_org_key_ids))
            .distinct()
            .order_by(UsageLog.model_alias.asc())
        ).all()
        available_models = [str(m) for m in used_models if m]

    if not target_key_ids:
        return {
            "ok": True,
            "org": ctx["org"],
            "period": {"date_from": from_ymd, "date_to": to_ymd, "model": clean_model or "all", "key_id": key_id},
            "available_models": available_models,
            "by_model": [],
            "dashboard": {
                "days": days,
                "keys_total": len(all_keys),
                "keys_active": sum(1 for k in all_keys if k.is_active),
                "requests": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "total_cost_usd": 0.0,
            },
        }

    conds = [
        UsageLog.api_key_id.in_(target_key_ids),
        UsageLog.created_at >= start_dt,
        UsageLog.created_at <= end_dt,
    ]
    if clean_model and clean_model.lower() != "all":
        conds.append(UsageLog.model_alias == clean_model)

    agg = db.execute(
        select(
            func.count(UsageLog.id),
            func.coalesce(func.sum(UsageLog.prompt_tokens), 0),
            func.coalesce(func.sum(UsageLog.completion_tokens), 0),
            func.coalesce(func.sum(UsageLog.total_tokens), 0),
            func.coalesce(func.sum(UsageLog.cost_usd), 0),
        ).where(*conds)
    ).one()

    total_cost = float(agg[4] or 0.0)
    by_model_rows = db.execute(
        select(
            UsageLog.model_alias,
            func.count(UsageLog.id),
            func.coalesce(func.sum(UsageLog.prompt_tokens), 0),
            func.coalesce(func.sum(UsageLog.completion_tokens), 0),
            func.coalesce(func.sum(UsageLog.total_tokens), 0),
            func.coalesce(func.sum(UsageLog.cost_usd), 0),
        )
        .where(*conds)
        .group_by(UsageLog.model_alias)
        .order_by(func.sum(UsageLog.cost_usd).desc(), func.count(UsageLog.id).desc())
    ).all()

    by_model = []
    for row in by_model_rows:
        m_cost = float(row[5] or 0.0)
        by_model.append(
            {
                "model_alias": row[0] or "-",
                "requests": int(row[1] or 0),
                "prompt_tokens": int(row[2] or 0),
                "completion_tokens": int(row[3] or 0),
                "total_tokens": int(row[4] or 0),
                "cost_usd": round(m_cost, 6),
                "share_pct": round((m_cost / total_cost) * 100.0, 1) if total_cost > 0 else 0.0,
            }
        )

    return {
        "ok": True,
        "org": ctx["org"],
        "period": {"date_from": from_ymd, "date_to": to_ymd, "model": clean_model or "all", "key_id": key_id},
        "available_models": available_models,
        "by_model": by_model,
        "dashboard": {
            "days": days,
            "keys_total": len(all_keys),
            "keys_active": sum(1 for k in all_keys if k.is_active),
            "requests": int(agg[0] or 0),
            "prompt_tokens": int(agg[1] or 0),
            "completion_tokens": int(agg[2] or 0),
            "total_tokens": int(agg[3] or 0),
            "total_cost_usd": round(total_cost, 6),
        },
    }


@router.get("/portal/api/keys")
def portal_api_keys(ctx: dict = Depends(require_portal_api), db: Session = Depends(get_db)):
    org_id = int(ctx["org"]["id"])
    keys = db.scalars(select(ApiKey).where(ApiKey.organization_id == org_id).order_by(ApiKey.id.desc())).all()
    usage_rows = (
        db.execute(
            select(
                UsageLog.api_key_id,
                func.count(UsageLog.id),
                func.coalesce(func.sum(UsageLog.total_tokens), 0),
                func.coalesce(func.sum(UsageLog.cost_usd), 0),
            )
            .where(UsageLog.api_key_id.in_([k.id for k in keys]))
            .group_by(UsageLog.api_key_id)
        ).all()
        if keys
        else []
    )
    usage_map = {int(r[0]): (int(r[1]), int(r[2]), float(r[3])) for r in usage_rows}
    items = []
    for k in keys:
        reqs, toks, cost = usage_map.get(k.id, (0, 0, 0.0))
        items.append(
            {
                "id": k.id,
                "name": k.name,
                "key_prefix": k.key_prefix,
                "billing_mode": k.billing_mode,
                "is_active": k.is_active,
                "created_by_email": k.created_by_email,
                "created_by_name": k.created_by_name,
                "origin_type": k.origin_type,
                "origin_domain": k.origin_domain,
                "total_requests": reqs,
                "total_tokens": toks,
                "total_cost_usd": round(cost, 6),
                "created_at": k.created_at.isoformat() if k.created_at else None,
                "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
            }
        )
    return {"ok": True, "items": items}


@router.post("/portal/api/keys/{key_id}/toggle")
def portal_api_toggle_key(key_id: int, ctx: dict = Depends(require_portal_api), db: Session = Depends(get_db)):
    if ctx["org"].get("member_role") == "viewer":
        raise HTTPException(status_code=403, detail="Tu rol es solo lectura.")
    key = db.scalar(select(ApiKey).where(ApiKey.id == key_id, ApiKey.organization_id == int(ctx["org"]["id"])))
    if not key:
        raise HTTPException(status_code=404, detail="API Key no encontrada en tu organización.")
    key.is_active = not key.is_active
    db.commit()
    return {"ok": True, "item": {"id": key.id, "is_active": key.is_active}}


@router.get("/portal/api/logs")
def portal_api_logs(
    limit: int = 100,
    days: int = 30,
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    model: str | None = Query(default=None),
    key_id: int | None = Query(default=None),
    ctx: dict = Depends(require_portal_api),
    db: Session = Depends(get_db),
):
    org_id = int(ctx["org"]["id"])
    start_dt, end_dt, _f, _t = _parse_date_range(date_from, date_to, days=days)
    _all_keys, target_key_ids = _resolve_org_key_ids(db, org_id, key_id)
    if not target_key_ids:
        return {"ok": True, "items": []}

    conds = [
        UsageLog.api_key_id.in_(target_key_ids),
        UsageLog.created_at >= start_dt,
        UsageLog.created_at <= end_dt,
    ]
    clean_model = (model or "").strip()
    if clean_model and clean_model.lower() != "all":
        conds.append(UsageLog.model_alias == clean_model)

    rows = db.execute(
        select(UsageLog, ApiKey.name, ApiKey.origin_domain)
        .join(ApiKey, ApiKey.id == UsageLog.api_key_id)
        .where(*conds)
        .order_by(UsageLog.id.desc())
        .limit(max(1, min(limit, 500)))
    ).all()
    items = []
    for log, key_name, origin_domain in rows:
        items.append(
            {
                "id": log.id,
                "created_at": log.created_at.isoformat() if log.created_at else "",
                "model_alias": log.model_alias,
                "endpoint": log.endpoint,
                "prompt_tokens": log.prompt_tokens,
                "completion_tokens": log.completion_tokens,
                "total_tokens": log.total_tokens,
                "cost_usd": float(log.cost_usd or 0),
                "total_ms": log.total_ms,
                "status_code": log.status_code,
                "key_name": key_name,
                "origin_domain": origin_domain,
            }
        )
    return {"ok": True, "items": items}


@router.get("/portal/api/export.csv")
def portal_export_csv(
    days: int = 30,
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    model: str | None = Query(default=None),
    key_id: int | None = Query(default=None),
    ctx: dict = Depends(require_portal_api),
    db: Session = Depends(get_db),
):
    org_id = int(ctx["org"]["id"])
    start_dt, end_dt, from_ymd, to_ymd = _parse_date_range(date_from, date_to, days=days)
    _all_keys, target_key_ids = _resolve_org_key_ids(db, org_id, key_id)
    rows = []
    if target_key_ids:
        conds = [
            UsageLog.api_key_id.in_(target_key_ids),
            UsageLog.created_at >= start_dt,
            UsageLog.created_at <= end_dt,
        ]
        clean_model = (model or "").strip()
        if clean_model and clean_model.lower() != "all":
            conds.append(UsageLog.model_alias == clean_model)
        rows = db.execute(
            select(UsageLog, ApiKey.name, ApiKey.origin_domain)
            .join(ApiKey, ApiKey.id == UsageLog.api_key_id)
            .where(*conds)
            .order_by(UsageLog.id.desc())
            .limit(5000)
        ).all()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["fecha_utc", "conexion", "origen", "modelo", "prompt_tokens", "completion_tokens", "total_tokens", "costo_usd", "latencia_ms", "http"])
    for log, key_name, origin_domain in rows:
        writer.writerow([
            log.created_at.isoformat() if log.created_at else "",
            key_name,
            origin_domain,
            log.model_alias,
            log.prompt_tokens,
            log.completion_tokens,
            log.total_tokens,
            f"{float(log.cost_usd or 0):.6f}",
            log.total_ms,
            log.status_code,
        ])
    buf.seek(0)
    filename = f"ariana_llm_consumo_{from_ymd}_{to_ymd}.csv"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ───────────────────────────────────────────────────────────────────────────
# SUPERADMIN ENDPOINTS (/admin/api/*) — SETTINGS, ORGS & OAUTH APPS
# ───────────────────────────────────────────────────────────────────────────


@router.get("/admin/api/platform-settings")
def admin_get_platform_settings(_admin: AdminUser = Depends(require_admin), db: Session = Depends(get_db)):
    return {"ok": True, "settings": _get_platform_settings(db)}


@router.put("/admin/api/platform-settings")
def admin_update_platform_settings(
    body: PlatformSettingsBody,
    _admin: AdminUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    updates = body.model_dump(exclude_none=True)
    if "allow_public_registration" in updates:
        row = db.get(PlatformSetting, "allow_public_registration") or PlatformSetting(key="allow_public_registration", value="0")
        row.value = "1" if updates["allow_public_registration"] else "0"
        db.add(row)
    for field in ("default_eva_billing_mode", "default_independent_billing_mode"):
        if field in updates and updates[field] in ("postpaid", "prepaid", "demo"):
            row = db.get(PlatformSetting, field) or PlatformSetting(key=field, value="postpaid")
            row.value = str(updates[field])
            db.add(row)
    db.commit()
    return {"ok": True, "settings": _get_platform_settings(db)}


@router.get("/admin/api/organizations")
def admin_list_organizations(_admin: AdminUser = Depends(require_admin), db: Session = Depends(get_db)):
    orgs = db.scalars(select(Organization).order_by(Organization.id.desc())).all()
    items = []
    for o in orgs:
        m_cnt = db.scalar(select(func.count(OrganizationMember.id)).where(OrganizationMember.organization_id == o.id)) or 0
        k_cnt = db.scalar(select(func.count(ApiKey.id)).where(ApiKey.organization_id == o.id)) or 0
        ka_cnt = db.scalar(select(func.count(ApiKey.id)).where(ApiKey.organization_id == o.id, ApiKey.is_active.is_(True))) or 0
        items.append(
            {
                "id": o.id,
                "slug": o.slug,
                "name": o.name,
                "account_type": o.account_type,
                "tenant_domain": o.tenant_domain,
                "billing_mode": o.billing_mode,
                "members_count": int(m_cnt),
                "keys_count": int(k_cnt),
                "active_keys_count": int(ka_cnt),
            }
        )
    return {"ok": True, "items": items}


@router.get("/admin/api/oauth-clients")
def admin_list_oauth_clients(_admin: AdminUser = Depends(require_admin), db: Session = Depends(get_db)):
    apps = db.scalars(select(OAuthClient).order_by(OAuthClient.is_first_party.desc(), OAuthClient.id.asc())).all()
    return {
        "ok": True,
        "items": [
            {
                "id": a.id,
                "client_id": a.client_id,
                "name": a.name,
                "description": a.description,
                "allowed_redirect_patterns": a.allowed_redirect_patterns,
                "is_first_party": a.is_first_party,
                "is_active": a.is_active,
            }
            for a in apps
        ],
    }


@router.post("/admin/api/oauth-clients")
def admin_create_oauth_client(
    body: CreateOAuthClientBody,
    _admin: AdminUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    cid = (body.client_id or f"app_{secrets.token_hex(6)}").strip()
    if db.scalar(select(OAuthClient).where(OAuthClient.client_id == cid)):
        raise HTTPException(status_code=400, detail=f"Ya existe una app OAuth con client_id '{cid}'.")
    raw_secret = f"ak_sec_{secrets.token_urlsafe(24)}"
    app_row = OAuthClient(
        client_id=cid,
        client_secret_hash=hash_api_key(raw_secret),
        name=body.name.strip(),
        description=body.description.strip(),
        allowed_redirect_patterns=body.allowed_redirect_patterns.strip(),
        is_first_party=False,
        is_active=True,
    )
    db.add(app_row)
    db.commit()
    db.refresh(app_row)
    return {
        "ok": True,
        "item": {
            "id": app_row.id,
            "client_id": app_row.client_id,
            "client_secret": raw_secret,
            "name": app_row.name,
            "allowed_redirect_patterns": app_row.allowed_redirect_patterns,
        },
    }


@router.delete("/admin/api/oauth-clients/{client_pk}")
def admin_delete_oauth_client(client_pk: int, _admin: AdminUser = Depends(require_admin), db: Session = Depends(get_db)):
    row = db.get(OAuthClient, client_pk)
    if not row or row.is_first_party:
        raise HTTPException(status_code=400, detail="No se puede eliminar esta aplicación OAuth.")
    db.delete(row)
    db.commit()
    return {"ok": True}
