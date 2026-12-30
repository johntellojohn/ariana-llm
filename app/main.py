"""FastAPI entrypoint for Ariana LLM Platform."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import __version__
from app.api.admin_api import router as admin_router
from app.api.health import router as health_router
from app.api.oauth_portal_api import router as oauth_portal_router
from app.api.openai_compat import router as openai_router
from app.auth.admin_auth import get_optional_admin
from app.config import get_settings
from app.db.database import get_db, get_session_factory, init_db
from app.db.models import AdminUser, ModelCatalog
from app.db.seed import run_seed

WEB_DIR = Path(__file__).resolve().parent / "web"
templates = Jinja2Templates(directory=str(WEB_DIR / "templates"))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    db = get_session_factory()()
    try:
        run_seed(db)
    finally:
        db.close()
    yield


app = FastAPI(
    title="Ariana LLM Platform",
    version=__version__,
    docs_url="/swagger",
    redoc_url="/redoc",
    lifespan=lifespan,
)

app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")

app.include_router(health_router)
app.include_router(openai_router)
app.include_router(admin_router)
app.include_router(oauth_portal_router)


_SPEED_LABELS = {
    1: "Metódica",
    2: "Profunda",
    3: "Equilibrada",
    4: "Rápida",
    5: "Instantánea",
}


def _infer_model_category(alias: str, tier: str) -> str:
    a = (alias or "").strip().lower()
    t = (tier or "").strip().lower()
    if "ocr-es" in a or ("ocr" in a and ("es" in a or "instruct" in a or "direct" in a)):
        return "ocr-es"
    if "ocr" in a:
        return "ocr-pro"
    if "vision" in a or t == "vision" or "vl" in a:
        return "vision"
    if "embed" in a or t == "embed" or "rag" in a:
        return "embed"
    if "reason" in a or t == "reason" or "think" in a or "r1" in a:
        return "reason"
    if "code" in a or "coder" in a or t == "coder" or "dev" in a:
        return "coder"
    if "fast" in a or t == "fast" or "mini" in a or "lite" in a:
        return "fast"
    return "general"


def _infer_model_power(category: str, tier_label: str, rate_out: float) -> int:
    tl = (tier_label or "").lower()
    if category == "embed":
        return 2
    if category in ("ocr-pro", "reason", "coder") or "2+" in tl or "especial" in tl or "nivel 3" in tl:
        return 5
    if rate_out >= 0.65:
        return 5
    if "nivel 1" in tl or category == "fast" or rate_out <= 0.28:
        return 2
    if "nivel 2" in tl or category in ("general", "vision", "ocr-es") or rate_out >= 0.45:
        return 4
    return 3


def _infer_model_speed(category: str, power: int) -> int:
    if category in ("embed", "fast"):
        return 5
    if category in ("general", "vision", "ocr-es"):
        return 4
    if category in ("coder", "ocr-pro"):
        return 3
    if category == "reason":
        return 2
    return max(1, min(5, 6 - power))


def _serialize_public_model(m: ModelCatalog) -> dict[str, Any]:
    """Serialize a model strictly without internal infrastructure fields."""
    rate_in = float(m.current_input_price_per_1m or 0)
    rate_out = float(m.current_output_price_per_1m or 0)
    category = _infer_model_category(m.alias, m.tier)
    power = _infer_model_power(category, m.tier_label, rate_out)
    speed = _infer_model_speed(category, power)
    purpose = (m.description or "").strip() or (m.reference_equivalent or "").strip()
    return {
        "code": m.alias,
        "name": m.display_name,
        "tier": (m.tier_label or "").replace("—", "·").strip() or "Profesional",
        "category": category,
        "purpose": purpose,
        "power": power,
        "speed": speed,
        "speed_label": _SPEED_LABELS.get(speed, "Rápida"),
        "rate_in": round(rate_in, 6),
        "rate_out": round(rate_out, 6),
        "accent_hex": None,
    }


def _build_public_models_payload(db: Session) -> dict[str, Any]:
    settings = get_settings()
    models = db.scalars(
        select(ModelCatalog)
        .where(ModelCatalog.is_active.is_(True))
        .order_by(
            ModelCatalog.sort_order.asc(),
            ModelCatalog.current_output_price_per_1m.asc(),
            ModelCatalog.alias.asc(),
        )
    ).all()
    return {
        "public_base_url": settings.public_base_url,
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "models": [_serialize_public_model(m) for m in models],
    }


@app.get("/api/public/models")
def public_models(db: Session = Depends(get_db)):
    return _build_public_models_payload(db)


@app.get("/", include_in_schema=False)
def root_redirect(admin: AdminUser | None = Depends(get_optional_admin)):
    if admin is not None:
        return RedirectResponse(url="/app", status_code=302)
    return RedirectResponse(url="/login", status_code=302)


@app.get("/login", response_class=HTMLResponse, include_in_schema=False)
def login_page(
    request: Request,
    admin: AdminUser | None = Depends(get_optional_admin),
    db: Session = Depends(get_db),
):
    if admin is not None:
        return RedirectResponse(url="/app", status_code=302)
    settings = get_settings()
    payload = _build_public_models_payload(db)
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={
            "public_base_url": settings.public_base_url,
            "version": __version__,
            "initial_models": payload["models"],
        },
    )


@app.get("/app", response_class=HTMLResponse, include_in_schema=False)
def console_page(request: Request, admin: AdminUser | None = Depends(get_optional_admin)):
    if admin is None:
        return RedirectResponse(url="/login", status_code=302)
    settings = get_settings()
    return templates.TemplateResponse(
        request=request,
        name="console.html",
        context={
            "admin": admin,
            "public_base_url": settings.public_base_url,
            "host_port": settings.host_port,
            "version": __version__,
        },
    )


@app.get("/docs", response_class=HTMLResponse, include_in_schema=False)
def api_docs_page(request: Request, admin: AdminUser | None = Depends(get_optional_admin)):
    settings = get_settings()
    return templates.TemplateResponse(
        request=request,
        name="docs.html",
        context={
            "is_authenticated": admin is not None,
            "public_base_url": settings.public_base_url,
            "host_port": settings.host_port,
            "version": __version__,
        },
    )
