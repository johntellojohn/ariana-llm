"""Portal client session auth, Ariana SSO HMAC verification and PKCE helpers for Ariana LLM."""

from __future__ import annotations

import base64
import fnmatch
import hashlib
import hmac
import json
import re
import secrets
import time
from typing import Any

from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import sign_session_token, verify_session_token
from app.db.database import get_db
from app.db.models import Organization, OrganizationMember, PortalUser

PORTAL_COOKIE_NAME = "ariana_llm_portal_session"


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64url_decode(raw: str) -> bytes:
    padding = "=" * (-len(raw) % 4)
    return base64.urlsafe_b64decode((raw + padding).encode("ascii"))


def verify_pkce_s256(code_verifier: str, code_challenge: str) -> bool:
    if not code_verifier or not code_challenge:
        return False
    computed = _b64url_encode(hashlib.sha256(code_verifier.encode("ascii")).digest())
    return hmac.compare_digest(computed, code_challenge.strip())


def sign_ariana_sso_token(payload: dict[str, Any], secret: str, ttl_seconds: int = 120) -> str:
    body = dict(payload)
    body.setdefault("iss", "eva_crm")
    body["exp"] = int(time.time()) + max(15, int(ttl_seconds))
    body.setdefault("nonce", secrets.token_hex(8))
    b64 = _b64url_encode(json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    sig = _b64url_encode(hmac.new(secret.encode("utf-8"), b64.encode("ascii"), hashlib.sha256).digest())
    return f"{b64}.{sig}"


def verify_ariana_sso_token(token: str | None, secret: str) -> dict[str, Any] | None:
    if not token or not secret or "." not in token:
        return None
    try:
        b64, sig = token.strip().split(".", 1)
        expected = _b64url_encode(hmac.new(secret.encode("utf-8"), b64.encode("ascii"), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expected):
            return None
        data = json.loads(_b64url_decode(b64).decode("utf-8"))
        if not isinstance(data, dict):
            return None
        if int(data.get("exp") or 0) <= int(time.time()):
            return None
        email = str(data.get("email") or "").strip().lower()
        if not email or "@" not in email:
            return None
        return data
    except Exception:
        return None


def normalize_domain(raw: str | None) -> str:
    val = (raw or "").strip().lower()
    val = re.sub(r"^https?://", "", val)
    return val.split("/", 1)[0].strip()[:180]


def redirect_uri_matches_patterns(redirect_uri: str, patterns_raw: str) -> bool:
    uri = (redirect_uri or "").strip()
    if not uri or not (uri.startswith("https://") or uri.startswith("http://")):
        return False
    patterns = [p.strip() for p in re.split(r"[\n,]+", patterns_raw or "") if p.strip()]
    return any(fnmatch.fnmatch(uri, pat) for pat in patterns)


def set_portal_session_cookie(response: Response, *, user_id: int, org_id: int, secure: bool = False) -> str:
    token = sign_session_token({"puid": int(user_id), "poid": int(org_id), "scope": "portal"})
    response.set_cookie(
        key=PORTAL_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=secure,
        max_age=7 * 24 * 3600,
        path="/",
    )
    return token


def clear_portal_session_cookie(response: Response) -> None:
    response.delete_cookie(key=PORTAL_COOKIE_NAME, path="/")


def list_user_orgs(db: Session, user_id: int) -> list[dict[str, Any]]:
    rows = db.execute(
        select(Organization, OrganizationMember.role)
        .join(OrganizationMember, OrganizationMember.organization_id == Organization.id)
        .where(OrganizationMember.user_id == int(user_id), Organization.is_active.is_(True))
        .order_by(Organization.id.asc())
    ).all()
    out = []
    for org, role in rows:
        out.append(
            {
                "id": org.id,
                "slug": org.slug,
                "name": org.name,
                "account_type": org.account_type,
                "tenant_domain": org.tenant_domain,
                "billing_mode": org.billing_mode,
                "member_role": role,
            }
        )
    return out


def get_optional_portal_context(request: Request, db: Session = Depends(get_db)) -> dict[str, Any] | None:
    raw = request.cookies.get(PORTAL_COOKIE_NAME)
    payload = verify_session_token(raw)
    if not payload or payload.get("scope") != "portal" or "puid" not in payload:
        return None
    user = db.scalar(select(PortalUser).where(PortalUser.id == int(payload["puid"]), PortalUser.is_active.is_(True)))
    if not user:
        return None
    orgs = list_user_orgs(db, user.id)
    if not orgs:
        return None
    oid = int(payload.get("poid") or 0)
    active_org = next((o for o in orgs if o["id"] == oid), orgs[0])
    return {
        "user": {
            "id": user.id,
            "email": user.email,
            "name": user.name,
            "auth_provider": user.auth_provider,
        },
        "org": active_org,
        "orgs": orgs,
    }


def require_portal_api(ctx: dict[str, Any] | None = Depends(get_optional_portal_context)) -> dict[str, Any]:
    if not ctx:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Sesión de portal requerida.")
    return ctx
