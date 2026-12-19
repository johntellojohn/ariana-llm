"""FastAPI entrypoint for Ariana LLM Platform."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app import __version__
from app.api.admin_api import router as admin_router
from app.api.health import router as health_router
from app.api.oauth_portal_api import router as oauth_portal_router
from app.api.openai_compat import router as openai_router
from app.auth.admin_auth import get_optional_admin
from app.config import get_settings
from app.db.database import get_session_factory, init_db
from app.db.models import AdminUser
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


@app.get("/", include_in_schema=False)
def root_redirect(admin: AdminUser | None = Depends(get_optional_admin)):
    if admin is not None:
        return RedirectResponse(url="/app", status_code=302)
    return RedirectResponse(url="/login", status_code=302)


@app.get("/login", response_class=HTMLResponse, include_in_schema=False)
def login_page(request: Request, admin: AdminUser | None = Depends(get_optional_admin)):
    if admin is not None:
        return RedirectResponse(url="/app", status_code=302)
    settings = get_settings()
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={"public_base_url": settings.public_base_url, "version": __version__},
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
