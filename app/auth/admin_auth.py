"""Admin session authentication via signed HttpOnly cookies."""

from __future__ import annotations

from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import sign_session_token, verify_session_token
from app.db.database import get_db
from app.db.models import AdminUser

SESSION_COOKIE_NAME = "ariana_llm_session"


def set_admin_session_cookie(response: Response, user: AdminUser, secure: bool = False) -> str:
    token = sign_session_token({"uid": user.id, "username": user.username, "role": user.role})
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=secure,
        max_age=7 * 24 * 3600,
        path="/",
    )
    return token


def clear_admin_session_cookie(response: Response) -> None:
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")


def get_optional_admin(request: Request, db: Session = Depends(get_db)) -> AdminUser | None:
    raw = request.cookies.get(SESSION_COOKIE_NAME)
    payload = verify_session_token(raw)
    if not payload or "uid" not in payload:
        return None
    user = db.scalar(select(AdminUser).where(AdminUser.id == int(payload["uid"]), AdminUser.is_active.is_(True)))
    return user


def require_admin(admin: AdminUser | None = Depends(get_optional_admin)) -> AdminUser:
    if admin is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sesión de administrador requerida.",
        )
    return admin
