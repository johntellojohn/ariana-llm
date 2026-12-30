"""Admin REST API for Ariana LLM console (auth, dashboard, models, historical pricing, keys, billing, nodes, playground, datasets)."""

from __future__ import annotations

import csv
import io
import json
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session, joinedload

from app.auth.admin_auth import (
    clear_admin_session_cookie,
    require_admin,
    set_admin_session_cookie,
)
from app.auth.api_key_auth import parse_allowed_models
from app.config import (
    encrypt_secret,
    generate_api_key,
    get_settings,
    hash_password,
    verify_password,
)
from app.db.database import get_db
from app.db.models import (
    AdminUser,
    ApiKey,
    BillingLedger,
    DatasetSample,
    InferenceNode,
    ModelCatalog,
    ModelPriceHistory,
    UsageLog,
    utcnow,
)
from app.services.billing_service import (
    add_ledger_entry,
    compute_cost_usd,
    get_active_price_version,
    get_key_billing_statement,
    to_decimal,
    update_model_price,
)
from app.services.dataset_service import export_samples_jsonl
from app.services.gpu_monitor import read_gpu_stats
from app.services.ollama_client import (
    check_node_health,
    list_ollama_running,
    list_ollama_tags,
    pull_ollama_model,
    run_chat_completion,
)

router = APIRouter(tags=["admin"])


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

class LoginRequest(BaseModel):
    identifier: str = Field(min_length=1)
    password: str = Field(min_length=1)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1)
    new_password: str = Field(min_length=8)


class NodeCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    engine: str = Field(default="ollama")
    base_url: str = Field(min_length=4, max_length=255)
    auth_token: str | None = None
    gpu_label: str = Field(default="NVIDIA GPU")
    vram_gb: int = Field(default=16, ge=1)
    priority: int = Field(default=10, ge=1)
    is_active: bool = True
    notes: str | None = None


class NodeUpdateRequest(BaseModel):
    name: str | None = None
    engine: str | None = None
    base_url: str | None = None
    auth_token: str | None = None
    gpu_label: str | None = None
    vram_gb: int | None = None
    priority: int | None = None
    is_active: bool | None = None
    notes: str | None = None


class PullModelRequest(BaseModel):
    model_name: str = Field(min_length=1, max_length=140)


class ModelCreateRequest(BaseModel):
    alias: str = Field(min_length=2, max_length=100)
    display_name: str = Field(min_length=2, max_length=120)
    tier: str = Field(default="pro")
    tier_label: str = Field(default="Nivel 2 — Profesional")
    reference_equivalent: str = Field(default="")
    description: str = Field(default="")
    node_id: int
    backend_model: str = Field(min_length=1, max_length=140)
    capabilities: list[str] = Field(default_factory=lambda: ["chat", "streaming", "tools"])
    context_window: int = Field(default=16384, ge=512)
    vram_estimate_gb: float = Field(default=5.0, ge=0.1)
    keep_alive: str = Field(default="10m")
    default_temperature: float = Field(default=0.35, ge=0.0, le=2.0)
    input_price_per_1m: float = Field(default=0.15, ge=0.0)
    output_price_per_1m: float = Field(default=0.45, ge=0.0)
    is_public: bool = True
    is_active: bool = True
    sort_order: int = 50
    price_note: str = Field(default="Tarifa inicial")


class ModelUpdateRequest(BaseModel):
    display_name: str | None = None
    tier: str | None = None
    tier_label: str | None = None
    reference_equivalent: str | None = None
    description: str | None = None
    node_id: int | None = None
    backend_model: str | None = None
    capabilities: list[str] | None = None
    context_window: int | None = None
    vram_estimate_gb: float | None = None
    keep_alive: str | None = None
    default_temperature: float | None = None
    input_price_per_1m: float | None = None
    output_price_per_1m: float | None = None
    price_note: str | None = None
    is_public: bool | None = None
    is_active: bool | None = None
    sort_order: int | None = None


class PriceUpdateRequest(BaseModel):
    input_price_per_1m: float = Field(ge=0.0)
    output_price_per_1m: float = Field(ge=0.0)
    change_note: str = Field(default="Actualización de tarifa", min_length=1, max_length=255)


class ApiKeyCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    owner_label: str = Field(default="Interno", min_length=1, max_length=120)
    environment: str = Field(default="demo")  # prod | demo | internal
    allowed_models: list[str] = Field(default_factory=lambda: ["*"])
    billing_mode: str = Field(default="postpaid")  # postpaid | prepaid
    initial_credit_usd: float = Field(default=0.0, ge=0.0)
    monthly_limit_usd: float | None = Field(default=None, ge=0.0)
    rpm_limit: int = Field(default=60, ge=0)
    capture_dataset_opt_in: bool = False
    notes: str | None = None


class ApiKeyUpdateRequest(BaseModel):
    name: str | None = None
    owner_label: str | None = None
    environment: str | None = None
    allowed_models: list[str] | None = None
    billing_mode: str | None = None
    monthly_limit_usd: float | None = None
    clear_monthly_limit: bool = False
    rpm_limit: int | None = None
    capture_dataset_opt_in: bool | None = None
    is_active: bool | None = None
    notes: str | None = None


class LedgerEntryRequest(BaseModel):
    api_key_id: int
    entry_type: str = Field(pattern="^(credit_topup|payment_received|adjustment)$")
    amount_usd: float
    note: str = Field(default="", max_length=255)
    reference: str | None = Field(default=None, max_length=120)


class PlaygroundRequest(BaseModel):
    model: str
    system_prompt: str = ""
    messages: list[dict[str, Any]]
    temperature: float | None = None
    max_tokens: int | None = None


class DatasetUpdateRequest(BaseModel):
    quality_rating: str = Field(pattern="^(pending|approved|rejected)$")
    vertical_tag: str | None = None


# ---------------------------------------------------------------------------
# Serializers
# ---------------------------------------------------------------------------

def _matches_ollama_name(backend_model: str, names: set[str]) -> bool:
    if not names:
        return False
    if backend_model in names or f"{backend_model}:latest" in names:
        return True
    if backend_model.endswith(":latest") and backend_model[:-7] in names:
        return True
    return False


def _serialize_model(m: ModelCatalog, installed_names: set[str] | None = None, running_names: set[str] | None = None) -> dict[str, Any]:
    installed_names = installed_names or set()
    running_names = running_names or set()
    active_price = next((p for p in (m.price_history or []) if p.effective_to is None), None)
    return {
        "id": m.id,
        "alias": m.alias,
        "display_name": m.display_name,
        "tier": m.tier,
        "tier_label": m.tier_label,
        "reference_equivalent": m.reference_equivalent,
        "description": m.description,
        "node_id": m.node_id,
        "node_name": m.node.name if m.node else None,
        "backend_model": m.backend_model,
        "capabilities": json.loads(m.capabilities_json or "[]"),
        "context_window": m.context_window,
        "vram_estimate_gb": float(m.vram_estimate_gb or 0),
        "keep_alive": m.keep_alive,
        "default_temperature": float(m.default_temperature or 0.35),
        "current_input_price_per_1m": float(to_decimal(m.current_input_price_per_1m)),
        "current_output_price_per_1m": float(to_decimal(m.current_output_price_per_1m)),
        "active_price_version": active_price.version if active_price else 1,
        "currency": m.currency,
        "is_public": m.is_public,
        "is_active": m.is_active,
        "sort_order": m.sort_order,
        "is_installed_on_node": _matches_ollama_name(m.backend_model, installed_names) if installed_names else None,
        "is_loaded_in_vram": _matches_ollama_name(m.backend_model, running_names),
        "price_history": [
            {
                "id": p.id,
                "version": p.version,
                "input_price_per_1m": float(to_decimal(p.input_price_per_1m)),
                "output_price_per_1m": float(to_decimal(p.output_price_per_1m)),
                "effective_from": p.effective_from.isoformat() if p.effective_from else None,
                "effective_to": p.effective_to.isoformat() if p.effective_to else None,
                "change_note": p.change_note,
                "changed_by": p.changed_by,
                "is_current": p.effective_to is None,
            }
            for p in (m.price_history or [])
        ],
    }


def _parse_iso_date(
    raw: str | None,
    end_of_day: bool = False,
    tz_offset_min: int | None = None,
) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if len(raw) == 10 and end_of_day:
            dt = dt.replace(hour=23, minute=59, second=59, microsecond=999999)
        if dt.tzinfo is None:
            if tz_offset_min is not None:
                local_tz = timezone(-timedelta(minutes=tz_offset_min))
                dt = dt.replace(tzinfo=local_tz).astimezone(timezone.utc)
            else:
                dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        return dt
    except Exception:
        raise HTTPException(status_code=400, detail=f"Fecha inválida: {raw}")


def _to_local_date_str(dt: datetime, tz_offset_min: int | None = None) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    if tz_offset_min is not None:
        local_tz = timezone(-timedelta(minutes=tz_offset_min))
        dt = dt.astimezone(local_tz)
    return dt.strftime("%Y-%m-%d")


def _can_delete_key(db: Session, key_obj: ApiKey) -> tuple[bool, str | None]:
    usage_count = int(db.scalar(select(func.count(UsageLog.id)).where(UsageLog.api_key_id == key_obj.id)) or 0)
    if usage_count > 0:
        return False, f"Tiene {usage_count} petición(es) registrada(s) en consumo/auditoría."
    ledger_count = int(db.scalar(select(func.count(BillingLedger.id)).where(BillingLedger.api_key_id == key_obj.id)) or 0)
    if ledger_count > 0:
        return False, f"Tiene {ledger_count} movimiento(s) contable(s) registrados."
    dataset_count = int(db.scalar(select(func.count(DatasetSample.id)).where(DatasetSample.api_key_id == key_obj.id)) or 0)
    if dataset_count > 0:
        return False, f"Tiene {dataset_count} muestra(s) capturada(s) para ML."
    if to_decimal(key_obj.credit_balance_usd) != Decimal("0"):
        return False, "Tiene saldo de crédito distinto de cero."
    return True, None


# ---------------------------------------------------------------------------
# Public Catalog (for /docs before login)
# ---------------------------------------------------------------------------

@router.get("/api/public/catalog")
def public_catalog(db: Session = Depends(get_db)):
    settings = get_settings()
    models = db.scalars(
        select(ModelCatalog)
        .options(joinedload(ModelCatalog.node), joinedload(ModelCatalog.price_history))
        .where(ModelCatalog.is_active.is_(True), ModelCatalog.is_public.is_(True))
        .order_by(ModelCatalog.sort_order.asc(), ModelCatalog.alias.asc())
    ).unique().all()

    return {
        "brand": "Ariana LLM",
        "public_base_url": settings.public_base_url,
        "api_base_url": f"{settings.public_base_url}/v1",
        "host_port": settings.host_port,
        "models": [
            {
                "alias": m.alias,
                "display_name": m.display_name,
                "tier": m.tier,
                "tier_label": m.tier_label,
                "reference_equivalent": m.reference_equivalent,
                "description": m.description,
                "capabilities": json.loads(m.capabilities_json or "[]"),
                "context_window": m.context_window,
                "vram_estimate_gb": float(m.vram_estimate_gb or 0),
                "input_price_per_1m": float(to_decimal(m.current_input_price_per_1m)),
                "output_price_per_1m": float(to_decimal(m.current_output_price_per_1m)),
                "currency": m.currency,
            }
            for m in models
        ],
    }


# ---------------------------------------------------------------------------
# Admin Auth
# ---------------------------------------------------------------------------

@router.post("/api/admin/auth/login")
def admin_login(payload: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    ident = payload.identifier.strip().lower()
    user = db.scalar(
        select(AdminUser).where(
            (func.lower(AdminUser.username) == ident) | (func.lower(AdminUser.email) == ident),
            AdminUser.is_active.is_(True),
        )
    )
    if user is None or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Credenciales incorrectas.")

    user.last_login_at = utcnow()
    db.commit()

    is_https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    set_admin_session_cookie(response, user, secure=is_https)
    return {
        "ok": True,
        "user": {
            "id": user.id,
            "username": user.username,
            "email": user.email,
            "role": user.role,
        },
    }


@router.post("/api/admin/auth/logout")
def admin_logout(response: Response):
    clear_admin_session_cookie(response)
    return {"ok": True}


@router.get("/api/admin/auth/me")
def admin_me(admin: AdminUser = Depends(require_admin)):
    settings = get_settings()
    return {
        "user": {
            "id": admin.id,
            "username": admin.username,
            "email": admin.email,
            "role": admin.role,
            "last_login_at": admin.last_login_at.isoformat() if admin.last_login_at else None,
        },
        "public_base_url": settings.public_base_url,
        "host_port": settings.host_port,
    }


@router.post("/api/admin/auth/password")
def change_password(
    payload: ChangePasswordRequest,
    admin: AdminUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    if not verify_password(payload.current_password, admin.password_hash):
        raise HTTPException(status_code=400, detail="La contraseña actual no coincide.")
    admin.password_hash = hash_password(payload.new_password)
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------------------------
# Dashboard & Telemetry
# ---------------------------------------------------------------------------

@router.get("/api/admin/dashboard")
async def get_dashboard(
    days: int = Query(default=7, ge=1, le=90),
    api_key_id: int | None = Query(default=None),
    admin: AdminUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    now = utcnow()
    since = now - timedelta(days=days)

    all_keys = db.scalars(select(ApiKey).order_by(ApiKey.is_active.desc(), ApiKey.created_at.desc())).all()
    selected_key_obj: ApiKey | None = None
    if api_key_id is not None:
        selected_key_obj = next((k for k in all_keys if k.id == api_key_id), None)
        if selected_key_obj is None:
            raise HTTPException(status_code=404, detail="API Key no encontrada.")

    usage_filters = [UsageLog.created_at >= since]
    if selected_key_obj is not None:
        usage_filters.append(UsageLog.api_key_id == selected_key_obj.id)

    agg = db.execute(
        select(
            func.count(UsageLog.id),
            func.coalesce(func.sum(UsageLog.prompt_tokens), 0),
            func.coalesce(func.sum(UsageLog.completion_tokens), 0),
            func.coalesce(func.sum(UsageLog.total_tokens), 0),
            func.coalesce(func.sum(UsageLog.cost_usd), 0),
            func.avg(UsageLog.ttft_ms),
            func.avg(UsageLog.tokens_per_sec),
        ).where(*usage_filters)
    ).one()

    # Daily chart buckets
    recent_logs = db.scalars(
        select(UsageLog).where(*usage_filters).order_by(UsageLog.created_at.asc())
    ).all()

    buckets: dict[str, dict[str, Any]] = {}
    for offset in range(days - 1, -1, -1):
        day_str = (now - timedelta(days=offset)).strftime("%Y-%m-%d")
        buckets[day_str] = {"date": day_str, "requests": 0, "tokens": 0, "cost_usd": Decimal("0")}

    for item in recent_logs:
        key_day = item.created_at.strftime("%Y-%m-%d")
        if key_day in buckets:
            buckets[key_day]["requests"] += 1
            buckets[key_day]["tokens"] += int(item.total_tokens or 0)
            buckets[key_day]["cost_usd"] += to_decimal(item.cost_usd)

    series = [
        {
            "date": b["date"],
            "requests": b["requests"],
            "tokens": b["tokens"],
            "cost_usd": float(to_decimal(b["cost_usd"])),
        }
        for b in buckets.values()
    ]

    # Portfolio billing totals (global or scoped to selected API key)
    target_keys = [selected_key_obj] if selected_key_obj is not None else all_keys
    total_due = Decimal("0")
    total_credit = Decimal("0")
    active_keys = sum(1 for k in all_keys if k.is_active)
    for k in target_keys:
        stmt = get_key_billing_statement(db, k)
        total_due += to_decimal(stmt["lifetime"]["amount_due_usd"])
        total_credit += to_decimal(stmt["lifetime"]["credit_balance_usd"])

    keys_options = [
        {
            "id": k.id,
            "name": k.name,
            "owner_label": k.owner_label,
            "environment": k.environment,
            "is_active": k.is_active,
            "billing_mode": k.billing_mode,
        }
        for k in all_keys
    ]
    selected_key_data = (
        {
            "id": selected_key_obj.id,
            "name": selected_key_obj.name,
            "owner_label": selected_key_obj.owner_label,
            "environment": selected_key_obj.environment,
            "is_active": selected_key_obj.is_active,
            "billing_mode": selected_key_obj.billing_mode,
        }
        if selected_key_obj is not None
        else None
    )

    # Live GPU + Ollama ps
    gpu_stats = read_gpu_stats()
    nodes = db.scalars(select(InferenceNode).where(InferenceNode.is_active.is_(True))).all()
    running_models: list[dict[str, Any]] = []
    installed_names: set[str] = set()
    running_names: set[str] = set()
    nodes_online = 0

    for node in nodes:
        if node.engine == "ollama":
            try:
                tags = await list_ollama_tags(node)
                nodes_online += 1
                for t in tags:
                    if t.get("name"):
                        installed_names.add(t["name"])
                ps_items = await list_ollama_running(node)
                for p in ps_items:
                    if p.get("name"):
                        running_names.add(p["name"])
                    running_models.append({"node": node.name, **p})
            except Exception:
                pass
        else:
            st = await check_node_health(node)
            if st.get("online"):
                nodes_online += 1

    models = db.scalars(
        select(ModelCatalog)
        .options(joinedload(ModelCatalog.node), joinedload(ModelCatalog.price_history))
        .where(ModelCatalog.is_active.is_(True))
        .order_by(ModelCatalog.sort_order.asc(), ModelCatalog.alias.asc())
    ).unique().all()

    return {
        "days": days,
        "selected_key": selected_key_data,
        "keys_options": keys_options,
        "kpis": {
            "total_requests": int(agg[0] or 0),
            "prompt_tokens": int(agg[1] or 0),
            "completion_tokens": int(agg[2] or 0),
            "total_tokens": int(agg[3] or 0),
            "period_spend_usd": float(to_decimal(agg[4])),
            "avg_ttft_ms": round(float(agg[5]), 1) if agg[5] is not None else None,
            "avg_tokens_per_sec": round(float(agg[6]), 2) if agg[6] is not None else None,
            "active_keys": active_keys,
            "total_keys": len(all_keys),
            "total_amount_due_usd": float(to_decimal(total_due)),
            "total_credit_balance_usd": float(to_decimal(total_credit)),
            "nodes_online": nodes_online,
            "nodes_total": len(nodes),
        },
        "series": series,
        "gpu": gpu_stats,
        "running_models": running_models,
        "recommended_models": [_serialize_model(m, installed_names, running_names) for m in models],
    }


# ---------------------------------------------------------------------------
# Inference Nodes & Ollama Management
# ---------------------------------------------------------------------------

@router.get("/api/admin/nodes")
async def list_nodes(admin: AdminUser = Depends(require_admin), db: Session = Depends(get_db)):
    nodes = db.scalars(select(InferenceNode).order_by(InferenceNode.priority.asc(), InferenceNode.id.asc())).all()
    results = []
    for n in nodes:
        health = await check_node_health(n)
        installed: list[dict[str, Any]] = []
        running: list[dict[str, Any]] = []
        if n.engine == "ollama" and health.get("online"):
            try:
                installed = await list_ollama_tags(n)
                running = await list_ollama_running(n)
            except Exception:
                pass
        results.append(
            {
                "id": n.id,
                "name": n.name,
                "engine": n.engine,
                "base_url": n.base_url,
                "has_auth_token": bool(n.auth_token_enc),
                "gpu_label": n.gpu_label,
                "vram_gb": n.vram_gb,
                "priority": n.priority,
                "is_active": n.is_active,
                "notes": n.notes,
                "health": health,
                "installed_models": installed,
                "running_models": running,
            }
        )
    return {"nodes": results, "gpu": read_gpu_stats()}


@router.post("/api/admin/nodes", status_code=201)
def create_node(payload: NodeCreateRequest, admin: AdminUser = Depends(require_admin), db: Session = Depends(get_db)):
    exists = db.scalar(select(InferenceNode).where(InferenceNode.name == payload.name.strip()))
    if exists:
        raise HTTPException(status_code=409, detail="Ya existe un nodo con ese nombre.")
    node = InferenceNode(
        name=payload.name.strip(),
        engine=payload.engine.strip(),
        base_url=payload.base_url.strip().rstrip("/"),
        auth_token_enc=encrypt_secret(payload.auth_token) if payload.auth_token else None,
        gpu_label=payload.gpu_label.strip(),
        vram_gb=payload.vram_gb,
        priority=payload.priority,
        is_active=payload.is_active,
        notes=payload.notes,
    )
    db.add(node)
    db.commit()
    db.refresh(node)
    return {"id": node.id, "name": node.name}


@router.patch("/api/admin/nodes/{node_id}")
def update_node(node_id: int, payload: NodeUpdateRequest, admin: AdminUser = Depends(require_admin), db: Session = Depends(get_db)):
    node = db.get(InferenceNode, node_id)
    if node is None:
        raise HTTPException(status_code=404, detail="Nodo no encontrado.")
    for field in ("name", "engine", "gpu_label", "vram_gb", "priority", "is_active", "notes"):
        val = getattr(payload, field)
        if val is not None:
            setattr(node, field, val.strip() if isinstance(val, str) else val)
    if payload.base_url is not None:
        node.base_url = payload.base_url.strip().rstrip("/")
    if payload.auth_token is not None:
        node.auth_token_enc = encrypt_secret(payload.auth_token) if payload.auth_token else None
    db.commit()
    return {"ok": True, "id": node.id}


@router.post("/api/admin/nodes/{node_id}/pull")
async def pull_model_on_node(
    node_id: int,
    payload: PullModelRequest,
    admin: AdminUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    node = db.get(InferenceNode, node_id)
    if node is None:
        raise HTTPException(status_code=404, detail="Nodo no encontrado.")
    try:
        res = await pull_ollama_model(node, payload.model_name.strip())
        return {"ok": True, "result": res}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"No se pudo descargar el modelo: {exc}")


# ---------------------------------------------------------------------------
# Models & Versioned Historical Pricing
# ---------------------------------------------------------------------------

@router.get("/api/admin/models")
async def admin_list_models(admin: AdminUser = Depends(require_admin), db: Session = Depends(get_db)):
    models = db.scalars(
        select(ModelCatalog)
        .options(joinedload(ModelCatalog.node), joinedload(ModelCatalog.price_history))
        .order_by(ModelCatalog.sort_order.asc(), ModelCatalog.alias.asc())
    ).unique().all()

    installed_names: set[str] = set()
    running_names: set[str] = set()
    seen_nodes: set[int] = set()
    for m in models:
        if m.node and m.node.id not in seen_nodes and m.node.engine == "ollama":
            seen_nodes.add(m.node.id)
            try:
                for t in await list_ollama_tags(m.node):
                    if t.get("name"):
                        installed_names.add(t["name"])
                for p in await list_ollama_running(m.node):
                    if p.get("name"):
                        running_names.add(p["name"])
            except Exception:
                pass

    return {"models": [_serialize_model(m, installed_names, running_names) for m in models]}


@router.post("/api/admin/models", status_code=201)
def admin_create_model(
    payload: ModelCreateRequest,
    admin: AdminUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    alias = payload.alias.strip().lower()
    if db.scalar(select(ModelCatalog).where(ModelCatalog.alias == alias)):
        raise HTTPException(status_code=409, detail=f"Ya existe un modelo con alias '{alias}'.")
    if db.get(InferenceNode, payload.node_id) is None:
        raise HTTPException(status_code=404, detail="El nodo de inferencia no existe.")

    in_dec = to_decimal(payload.input_price_per_1m)
    out_dec = to_decimal(payload.output_price_per_1m)
    model = ModelCatalog(
        alias=alias,
        display_name=payload.display_name.strip(),
        tier=payload.tier.strip(),
        tier_label=payload.tier_label.strip(),
        reference_equivalent=payload.reference_equivalent.strip(),
        description=payload.description.strip(),
        node_id=payload.node_id,
        backend_model=payload.backend_model.strip(),
        capabilities_json=json.dumps(payload.capabilities),
        context_window=payload.context_window,
        vram_estimate_gb=Decimal(str(payload.vram_estimate_gb)),
        keep_alive=payload.keep_alive.strip() or "10m",
        default_temperature=Decimal(str(payload.default_temperature)),
        current_input_price_per_1m=in_dec,
        current_output_price_per_1m=out_dec,
        is_public=payload.is_public,
        is_active=payload.is_active,
        sort_order=payload.sort_order,
    )
    db.add(model)
    db.flush()

    db.add(
        ModelPriceHistory(
            model_id=model.id,
            version=1,
            input_price_per_1m=in_dec,
            output_price_per_1m=out_dec,
            effective_from=utcnow(),
            effective_to=None,
            change_note=payload.price_note.strip() or "Tarifa inicial",
            changed_by=admin.username,
        )
    )
    db.commit()
    db.refresh(model)
    return _serialize_model(model)


@router.patch("/api/admin/models/{model_id}")
def admin_update_model(
    model_id: int,
    payload: ModelUpdateRequest,
    admin: AdminUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    model = db.scalar(
        select(ModelCatalog)
        .options(joinedload(ModelCatalog.node), joinedload(ModelCatalog.price_history))
        .where(ModelCatalog.id == model_id)
    )
    if model is None:
        raise HTTPException(status_code=404, detail="Modelo no encontrado.")

    for field in (
        "display_name",
        "tier",
        "tier_label",
        "reference_equivalent",
        "description",
        "node_id",
        "backend_model",
        "context_window",
        "keep_alive",
        "is_public",
        "is_active",
        "sort_order",
    ):
        val = getattr(payload, field)
        if val is not None:
            setattr(model, field, val.strip() if isinstance(val, str) else val)

    if payload.capabilities is not None:
        model.capabilities_json = json.dumps(payload.capabilities)
    if payload.vram_estimate_gb is not None:
        model.vram_estimate_gb = Decimal(str(payload.vram_estimate_gb))
    if payload.default_temperature is not None:
        model.default_temperature = Decimal(str(payload.default_temperature))

    if payload.input_price_per_1m is not None or payload.output_price_per_1m is not None:
        new_in = payload.input_price_per_1m if payload.input_price_per_1m is not None else model.current_input_price_per_1m
        new_out = payload.output_price_per_1m if payload.output_price_per_1m is not None else model.current_output_price_per_1m
        update_model_price(
            db,
            model,
            new_in,
            new_out,
            change_note=payload.price_note or "Actualización de tarifa desde panel",
            changed_by=admin.username,
        )

    db.commit()
    db.refresh(model)
    return _serialize_model(model)


@router.post("/api/admin/models/{model_id}/price")
def admin_update_model_price(
    model_id: int,
    payload: PriceUpdateRequest,
    admin: AdminUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    model = db.scalar(
        select(ModelCatalog)
        .options(joinedload(ModelCatalog.node), joinedload(ModelCatalog.price_history))
        .where(ModelCatalog.id == model_id)
    )
    if model is None:
        raise HTTPException(status_code=404, detail="Modelo no encontrado.")

    ver = update_model_price(
        db,
        model,
        payload.input_price_per_1m,
        payload.output_price_per_1m,
        change_note=payload.change_note,
        changed_by=admin.username,
    )
    db.commit()
    db.refresh(model)
    return {
        "ok": True,
        "new_version": ver.version,
        "model": _serialize_model(model),
    }


@router.get("/api/admin/models/{model_id}/price-history")
def admin_model_price_history(
    model_id: int,
    admin: AdminUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    model = db.get(ModelCatalog, model_id)
    if model is None:
        raise HTTPException(status_code=404, detail="Modelo no encontrado.")
    rows = db.scalars(
        select(ModelPriceHistory)
        .where(ModelPriceHistory.model_id == model_id)
        .order_by(ModelPriceHistory.version.desc())
    ).all()
    return {
        "model_alias": model.alias,
        "history": [
            {
                "id": p.id,
                "version": p.version,
                "input_price_per_1m": float(to_decimal(p.input_price_per_1m)),
                "output_price_per_1m": float(to_decimal(p.output_price_per_1m)),
                "effective_from": p.effective_from.isoformat() if p.effective_from else None,
                "effective_to": p.effective_to.isoformat() if p.effective_to else None,
                "change_note": p.change_note,
                "changed_by": p.changed_by,
                "is_current": p.effective_to is None,
            }
            for p in rows
        ],
    }


# ---------------------------------------------------------------------------
# API Keys (One per Demo / Client / App)
# ---------------------------------------------------------------------------

@router.get("/api/admin/keys")
def admin_list_keys(admin: AdminUser = Depends(require_admin), db: Session = Depends(get_db)):
    keys = db.scalars(select(ApiKey).order_by(ApiKey.created_at.desc())).all()
    usage_counts = {
        k_id: int(cnt)
        for k_id, cnt in db.execute(
            select(UsageLog.api_key_id, func.count(UsageLog.id)).group_by(UsageLog.api_key_id)
        ).all()
        if k_id is not None
    }
    ledger_counts = {
        k_id: int(cnt)
        for k_id, cnt in db.execute(
            select(BillingLedger.api_key_id, func.count(BillingLedger.id)).group_by(BillingLedger.api_key_id)
        ).all()
        if k_id is not None
    }
    dataset_counts = {
        k_id: int(cnt)
        for k_id, cnt in db.execute(
            select(DatasetSample.api_key_id, func.count(DatasetSample.id)).group_by(DatasetSample.api_key_id)
        ).all()
        if k_id is not None
    }

    items = []
    for k in keys:
        stmt = get_key_billing_statement(db, k)
        u_cnt = usage_counts.get(k.id, 0)
        l_cnt = ledger_counts.get(k.id, 0)
        d_cnt = dataset_counts.get(k.id, 0)
        can_delete = (
            u_cnt == 0
            and l_cnt == 0
            and d_cnt == 0
            and to_decimal(k.credit_balance_usd) == Decimal("0")
        )
        items.append(
            {
                "id": k.id,
                "name": k.name,
                "owner_label": k.owner_label,
                "environment": k.environment,
                "key_prefix": k.key_prefix,
                "allowed_models": parse_allowed_models(k),
                "billing_mode": k.billing_mode,
                "credit_balance_usd": float(to_decimal(k.credit_balance_usd)),
                "monthly_limit_usd": float(to_decimal(k.monthly_limit_usd)) if k.monthly_limit_usd is not None else None,
                "rpm_limit": k.rpm_limit,
                "capture_dataset_opt_in": k.capture_dataset_opt_in,
                "is_active": k.is_active,
                "notes": k.notes,
                "created_at": k.created_at.isoformat() if k.created_at else None,
                "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
                "total_requests": stmt["period"]["requests"],
                "total_tokens": stmt["period"]["total_tokens"],
                "total_consumed_usd": stmt["lifetime"]["total_consumed_usd"],
                "total_payments_usd": stmt["lifetime"]["total_payments_usd"],
                "amount_due_usd": stmt["lifetime"]["amount_due_usd"],
                "ledger_count": l_cnt,
                "dataset_count": d_cnt,
                "can_delete": can_delete,
            }
        )
    return {"keys": items}


@router.post("/api/admin/keys", status_code=201)
def admin_create_key(
    payload: ApiKeyCreateRequest,
    admin: AdminUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    raw_key, prefix, key_hash = generate_api_key(payload.environment)
    init_credit = to_decimal(payload.initial_credit_usd)
    monthly_limit = to_decimal(payload.monthly_limit_usd) if payload.monthly_limit_usd is not None else None

    key_obj = ApiKey(
        name=payload.name.strip(),
        owner_label=payload.owner_label.strip(),
        environment=payload.environment.strip(),
        key_prefix=prefix,
        key_hash=key_hash,
        allowed_models_json=json.dumps(payload.allowed_models or ["*"]),
        billing_mode=payload.billing_mode.strip(),
        credit_balance_usd=init_credit if payload.billing_mode == "prepaid" else Decimal("0"),
        monthly_limit_usd=monthly_limit,
        rpm_limit=payload.rpm_limit,
        capture_dataset_opt_in=payload.capture_dataset_opt_in,
        is_active=True,
        notes=payload.notes,
    )
    db.add(key_obj)
    db.flush()

    if payload.billing_mode == "prepaid" and init_credit > Decimal("0"):
        db.add(
            BillingLedger(
                api_key_id=key_obj.id,
                entry_type="credit_topup",
                amount_usd=init_credit,
                note="Saldo inicial al crear API Key",
                created_by=admin.username,
            )
        )

    db.commit()
    db.refresh(key_obj)
    return {
        "id": key_obj.id,
        "name": key_obj.name,
        "owner_label": key_obj.owner_label,
        "key_prefix": key_obj.key_prefix,
        "api_key": raw_key,  # Shown ONCE upon creation
    }


@router.patch("/api/admin/keys/{key_id}")
def admin_update_key(
    key_id: int,
    payload: ApiKeyUpdateRequest,
    admin: AdminUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    key_obj = db.get(ApiKey, key_id)
    if key_obj is None:
        raise HTTPException(status_code=404, detail="API Key no encontrada.")
    for field in ("name", "owner_label", "environment", "billing_mode", "rpm_limit", "capture_dataset_opt_in", "is_active", "notes"):
        val = getattr(payload, field)
        if val is not None:
            setattr(key_obj, field, val.strip() if isinstance(val, str) else val)
    if payload.allowed_models is not None:
        key_obj.allowed_models_json = json.dumps(payload.allowed_models or ["*"])
    if payload.clear_monthly_limit:
        key_obj.monthly_limit_usd = None
    elif payload.monthly_limit_usd is not None:
        key_obj.monthly_limit_usd = to_decimal(payload.monthly_limit_usd)

    db.commit()
    return {"ok": True, "id": key_obj.id}


@router.delete("/api/admin/keys/{key_id}")
def admin_revoke_or_delete_key(
    key_id: int,
    permanent: bool = Query(default=False),
    admin: AdminUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    key_obj = db.get(ApiKey, key_id)
    if key_obj is None:
        raise HTTPException(status_code=404, detail="API Key no encontrada.")
    if permanent:
        can_del, reason = _can_delete_key(db, key_obj)
        if not can_del:
            raise HTTPException(
                status_code=409,
                detail=f"No se puede eliminar esta API Key: {reason} Usa 'Pausar' en su lugar.",
            )
        db.delete(key_obj)
        db.commit()
        return {"ok": True, "id": key_id, "deleted": True}

    key_obj.is_active = False
    db.commit()
    return {"ok": True, "id": key_obj.id, "is_active": False, "deleted": False}


# ---------------------------------------------------------------------------
# Billing Statements, Payments & CSV Export
# ---------------------------------------------------------------------------

@router.get("/api/admin/billing/statement")
def admin_billing_statement(
    api_key_id: int | None = Query(default=None),
    model_alias: str | None = Query(default=None),
    billing_mode: str | None = Query(default=None),
    environment: str | None = Query(default=None),
    key_status: str | None = Query(default=None),
    start_date: str | None = Query(default=None),
    end_date: str | None = Query(default=None),
    tz_offset_min: int | None = Query(default=None, ge=-840, le=840),
    admin: AdminUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    model_filter = (model_alias or "").strip() or None
    mode_filter = (billing_mode or "").strip().lower() or None
    env_filter = (environment or "").strip().lower() or None
    status_filter = (key_status or "").strip().lower() or None

    start_dt = _parse_iso_date(start_date, end_of_day=False, tz_offset_min=tz_offset_min)
    end_dt = _parse_iso_date(end_date, end_of_day=True, tz_offset_min=tz_offset_min)

    today_str = _to_local_date_str(utcnow(), tz_offset_min)
    if start_date and end_date:
        applied_range = {
            "start_date": start_date[:10],
            "end_date": end_date[:10],
            "is_all_time": False,
        }
    else:
        bounds_stmt = select(func.min(UsageLog.created_at), func.max(UsageLog.created_at))
        if api_key_id is not None:
            bounds_stmt = bounds_stmt.where(UsageLog.api_key_id == api_key_id)
        if model_filter:
            bounds_stmt = bounds_stmt.where(UsageLog.model_alias == model_filter)
        min_dt, max_dt = db.execute(bounds_stmt).one()
        eff_start = start_date[:10] if start_date else (_to_local_date_str(min_dt, tz_offset_min) if min_dt else today_str)
        max_str = _to_local_date_str(max_dt, tz_offset_min) if max_dt else today_str
        eff_end = end_date[:10] if end_date else max(max_str, today_str)
        applied_range = {
            "start_date": eff_start,
            "end_date": eff_end,
            "is_all_time": (start_date is None and end_date is None),
        }

    if api_key_id is not None:
        key_obj = db.get(ApiKey, api_key_id)
        if key_obj is None:
            raise HTTPException(status_code=404, detail="API Key no encontrada.")
        statement = get_key_billing_statement(
            db, key_obj, start_dt=start_dt, end_dt=end_dt, model_alias=model_filter
        )
        ledger = db.scalars(
            select(BillingLedger)
            .where(BillingLedger.api_key_id == key_obj.id)
            .order_by(BillingLedger.created_at.desc())
            .limit(100)
        ).all()
        statement["ledger"] = [
            {
                "id": e.id,
                "entry_type": e.entry_type,
                "amount_usd": float(to_decimal(e.amount_usd)),
                "note": e.note,
                "reference": e.reference,
                "created_by": e.created_by,
                "created_at": e.created_at.isoformat() if e.created_at else None,
            }
            for e in ledger
        ]
        return {"scope": "key", "applied_range": applied_range, "statement": statement}

    # Global overview across filtered keys
    keys_stmt = select(ApiKey).order_by(ApiKey.created_at.desc())
    if mode_filter in ("postpaid", "prepaid"):
        keys_stmt = keys_stmt.where(ApiKey.billing_mode == mode_filter)
    if env_filter in ("prod", "demo", "internal"):
        keys_stmt = keys_stmt.where(ApiKey.environment == env_filter)
    if status_filter == "active":
        keys_stmt = keys_stmt.where(ApiKey.is_active.is_(True))
    elif status_filter == "paused":
        keys_stmt = keys_stmt.where(ApiKey.is_active.is_(False))
    keys = db.scalars(keys_stmt).all()
    filtered_key_ids = [k.id for k in keys]
    has_key_filters = bool(mode_filter or env_filter or status_filter)

    statements = [
        get_key_billing_statement(db, k, start_dt=start_dt, end_dt=end_dt, model_alias=model_filter)
        for k in keys
    ]
    total_period_cost = sum((Decimal(str(s["period"]["cost_usd"])) for s in statements), Decimal("0"))
    total_due = sum((Decimal(str(s["lifetime"]["amount_due_usd"])) for s in statements), Decimal("0"))
    total_consumed = sum((Decimal(str(s["lifetime"]["total_consumed_usd"])) for s in statements), Decimal("0"))
    total_payments = sum((Decimal(str(s["lifetime"]["total_payments_usd"])) for s in statements), Decimal("0"))
    total_credit = sum((Decimal(str(s["lifetime"]["credit_balance_usd"])) for s in statements), Decimal("0"))

    # Global tariff breakdown
    filters = []
    if start_dt:
        filters.append(UsageLog.created_at >= start_dt)
    if end_dt:
        filters.append(UsageLog.created_at <= end_dt)
    if model_filter:
        filters.append(UsageLog.model_alias == model_filter)
    if has_key_filters:
        if filtered_key_ids:
            filters.append(UsageLog.api_key_id.in_(filtered_key_ids))
        else:
            filters.append(UsageLog.api_key_id == -1)

    global_rows = db.execute(
        select(
            UsageLog.model_alias,
            UsageLog.price_version_id,
            UsageLog.applied_input_price_per_1m,
            UsageLog.applied_output_price_per_1m,
            func.count(UsageLog.id).label("requests"),
            func.coalesce(func.sum(UsageLog.prompt_tokens), 0).label("prompt_tokens"),
            func.coalesce(func.sum(UsageLog.completion_tokens), 0).label("completion_tokens"),
            func.coalesce(func.sum(UsageLog.cost_usd), 0).label("cost_usd"),
            func.min(UsageLog.created_at).label("first_seen"),
            func.max(UsageLog.created_at).label("last_seen"),
        )
        .where(*filters)
        .group_by(
            UsageLog.model_alias,
            UsageLog.price_version_id,
            UsageLog.applied_input_price_per_1m,
            UsageLog.applied_output_price_per_1m,
        )
        .order_by(UsageLog.model_alias.asc(), func.min(UsageLog.created_at).asc())
    ).all()

    return {
        "scope": "global",
        "applied_range": applied_range,
        "summary": {
            "period_cost_usd": float(to_decimal(total_period_cost)),
            "lifetime_consumed_usd": float(to_decimal(total_consumed)),
            "lifetime_payments_usd": float(to_decimal(total_payments)),
            "total_amount_due_usd": float(to_decimal(total_due)),
            "total_credit_balance_usd": float(to_decimal(total_credit)),
        },
        "tariff_breakdown": [
            {
                "model_alias": r.model_alias,
                "price_version_id": r.price_version_id,
                "applied_input_price_per_1m": float(to_decimal(r.applied_input_price_per_1m)),
                "applied_output_price_per_1m": float(to_decimal(r.applied_output_price_per_1m)),
                "requests": int(r.requests),
                "prompt_tokens": int(r.prompt_tokens),
                "completion_tokens": int(r.completion_tokens),
                "total_tokens": int(r.prompt_tokens) + int(r.completion_tokens),
                "cost_usd": float(to_decimal(r.cost_usd)),
                "first_seen": r.first_seen.isoformat() if r.first_seen else None,
                "last_seen": r.last_seen.isoformat() if r.last_seen else None,
            }
            for r in global_rows
        ],
        "keys": statements,
    }


@router.post("/api/admin/billing/ledger", status_code=201)
def admin_add_ledger(
    payload: LedgerEntryRequest,
    admin: AdminUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    key_obj = db.get(ApiKey, payload.api_key_id)
    if key_obj is None:
        raise HTTPException(status_code=404, detail="API Key no encontrada.")
    entry = add_ledger_entry(
        db,
        key_obj,
        entry_type=payload.entry_type,
        amount_usd=payload.amount_usd,
        note=payload.note,
        reference=payload.reference,
        created_by=admin.username,
    )
    return {
        "ok": True,
        "id": entry.id,
        "credit_balance_usd": float(to_decimal(key_obj.credit_balance_usd)),
    }


@router.get("/api/admin/billing/export.csv")
def admin_export_billing_csv(
    api_key_id: int | None = Query(default=None),
    model_alias: str | None = Query(default=None),
    billing_mode: str | None = Query(default=None),
    environment: str | None = Query(default=None),
    key_status: str | None = Query(default=None),
    start_date: str | None = Query(default=None),
    end_date: str | None = Query(default=None),
    tz_offset_min: int | None = Query(default=None, ge=-840, le=840),
    admin: AdminUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    model_filter = (model_alias or "").strip() or None
    mode_filter = (billing_mode or "").strip().lower() or None
    env_filter = (environment or "").strip().lower() or None
    status_filter = (key_status or "").strip().lower() or None

    start_dt = _parse_iso_date(start_date, end_of_day=False, tz_offset_min=tz_offset_min)
    end_dt = _parse_iso_date(end_date, end_of_day=True, tz_offset_min=tz_offset_min)

    stmt = select(UsageLog).order_by(UsageLog.created_at.desc())
    if api_key_id is not None:
        stmt = stmt.where(UsageLog.api_key_id == api_key_id)
    if model_filter:
        stmt = stmt.where(UsageLog.model_alias == model_filter)
    if start_dt is not None:
        stmt = stmt.where(UsageLog.created_at >= start_dt)
    if end_dt is not None:
        stmt = stmt.where(UsageLog.created_at <= end_dt)
    if (mode_filter or env_filter or status_filter) and api_key_id is None:
        keys_stmt = select(ApiKey.id)
        if mode_filter in ("postpaid", "prepaid"):
            keys_stmt = keys_stmt.where(ApiKey.billing_mode == mode_filter)
        if env_filter in ("prod", "demo", "internal"):
            keys_stmt = keys_stmt.where(ApiKey.environment == env_filter)
        if status_filter == "active":
            keys_stmt = keys_stmt.where(ApiKey.is_active.is_(True))
        elif status_filter == "paused":
            keys_stmt = keys_stmt.where(ApiKey.is_active.is_(False))
        matching_ids = list(db.scalars(keys_stmt).all())
        stmt = stmt.where(UsageLog.api_key_id.in_(matching_ids) if matching_ids else (UsageLog.api_key_id == -1))

    key_names = {k.id: f"{k.name} ({k.owner_label})" for k in db.scalars(select(ApiKey)).all()}

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "fecha_utc",
            "request_id",
            "api_key",
            "modelo_alias",
            "modelo_backend",
            "endpoint",
            "prompt_tokens",
            "completion_tokens",
            "total_tokens",
            "tarifa_version_id",
            "tarifa_input_1m_usd",
            "tarifa_output_1m_usd",
            "costo_usd",
            "total_ms",
            "status_code",
        ]
    )
    for row in db.scalars(stmt.limit(10000)).all():
        writer.writerow(
            [
                row.created_at.isoformat() if row.created_at else "",
                row.request_id,
                key_names.get(row.api_key_id, f"key#{row.api_key_id}"),
                row.model_alias,
                row.backend_model,
                row.endpoint,
                row.prompt_tokens,
                row.completion_tokens,
                row.total_tokens,
                row.price_version_id or "",
                f"{float(to_decimal(row.applied_input_price_per_1m)):.6f}",
                f"{float(to_decimal(row.applied_output_price_per_1m)):.6f}",
                f"{float(to_decimal(row.cost_usd)):.8f}",
                row.total_ms,
                row.status_code,
            ]
        )

    return PlainTextResponse(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="ariana_llm_consumo.csv"'},
    )


# ---------------------------------------------------------------------------
# Logs & Playground
# ---------------------------------------------------------------------------

@router.get("/api/admin/logs")
def admin_list_logs(
    page: int = Query(default=1, ge=1),
    page_size: int | None = Query(default=None, ge=1, le=500),
    limit: int | None = Query(default=None, ge=1, le=500),
    api_key_id: int | None = Query(default=None),
    model_alias: str | None = Query(default=None),
    admin: AdminUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    eff_page_size = page_size if page_size is not None else (limit if limit is not None else 25)

    filters = []
    if api_key_id is not None:
        filters.append(UsageLog.api_key_id == api_key_id)
    if model_alias:
        filters.append(UsageLog.model_alias == model_alias.strip())

    total = int(db.scalar(select(func.count(UsageLog.id)).where(*filters)) or 0)
    total_pages = max(1, (total + eff_page_size - 1) // eff_page_size)
    eff_page = min(page, total_pages)

    stmt = (
        select(UsageLog)
        .where(*filters)
        .order_by(desc(UsageLog.created_at), desc(UsageLog.id))
        .offset((eff_page - 1) * eff_page_size)
        .limit(eff_page_size)
    )
    rows = db.scalars(stmt).all()
    key_map = {k.id: {"name": k.name, "owner": k.owner_label} for k in db.scalars(select(ApiKey)).all()}

    return {
        "logs": [
            {
                "id": r.id,
                "request_id": r.request_id,
                "api_key_id": r.api_key_id,
                "api_key_name": key_map.get(r.api_key_id, {}).get("name", "—"),
                "owner_label": key_map.get(r.api_key_id, {}).get("owner", "—"),
                "model_alias": r.model_alias,
                "backend_model": r.backend_model,
                "endpoint": r.endpoint,
                "prompt_tokens": r.prompt_tokens,
                "completion_tokens": r.completion_tokens,
                "total_tokens": r.total_tokens,
                "price_version_id": r.price_version_id,
                "applied_input_price_per_1m": float(to_decimal(r.applied_input_price_per_1m)),
                "applied_output_price_per_1m": float(to_decimal(r.applied_output_price_per_1m)),
                "cost_usd": float(to_decimal(r.cost_usd)),
                "ttft_ms": r.ttft_ms,
                "total_ms": r.total_ms,
                "tokens_per_sec": float(r.tokens_per_sec) if r.tokens_per_sec is not None else None,
                "status_code": r.status_code,
                "error_message": r.error_message,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ],
        "pagination": {
            "page": eff_page,
            "page_size": eff_page_size,
            "total": total,
            "total_pages": total_pages,
            "has_prev": eff_page > 1,
            "has_next": eff_page < total_pages,
        },
    }


@router.post("/api/admin/playground/chat")
async def admin_playground_chat(
    payload: PlaygroundRequest,
    admin: AdminUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    model = db.scalar(
        select(ModelCatalog)
        .options(joinedload(ModelCatalog.node))
        .where(ModelCatalog.alias == payload.model.strip())
    )
    if model is None or model.node is None:
        raise HTTPException(status_code=404, detail="Modelo o nodo no encontrado.")

    messages = list(payload.messages)
    if payload.system_prompt.strip():
        messages = [{"role": "system", "content": payload.system_prompt.strip()}, *messages]

    req_body: dict[str, Any] = {"model": model.alias, "messages": messages}
    if payload.temperature is not None:
        req_body["temperature"] = payload.temperature
    if payload.max_tokens is not None:
        req_body["max_tokens"] = payload.max_tokens

    try:
        res = await run_chat_completion(model.node, model, req_body, request_id=f"pg_{uuid.uuid4().hex[:12]}")
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Error ejecutando modelo en {model.node.name}: {exc}")

    pv = get_active_price_version(db, model)
    estimated_cost = compute_cost_usd(
        res.prompt_tokens, res.completion_tokens, pv.input_price_per_1m, pv.output_price_per_1m
    )
    return {
        "response": res.response_payload,
        "metrics": {
            "prompt_tokens": res.prompt_tokens,
            "completion_tokens": res.completion_tokens,
            "total_tokens": res.prompt_tokens + res.completion_tokens,
            "total_ms": res.total_ms,
            "estimated_cost_usd": float(estimated_cost),
            "price_version": pv.version,
        },
    }


# ---------------------------------------------------------------------------
# Machine Learning & Fine-Tuning Datasets
# ---------------------------------------------------------------------------

@router.get("/api/admin/datasets")
def admin_list_datasets(
    rating: str | None = Query(default=None),
    admin: AdminUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    stmt = select(DatasetSample).order_by(desc(DatasetSample.created_at))
    if rating:
        stmt = stmt.where(DatasetSample.quality_rating == rating)
    samples = db.scalars(stmt.limit(200)).all()
    return {
        "samples": [
            {
                "id": s.id,
                "api_key_id": s.api_key_id,
                "model_alias": s.model_alias,
                "vertical_tag": s.vertical_tag,
                "messages": json.loads(s.messages_json),
                "assistant_response": json.loads(s.assistant_response_json),
                "quality_rating": s.quality_rating,
                "created_at": s.created_at.isoformat() if s.created_at else None,
            }
            for s in samples
        ]
    }


@router.patch("/api/admin/datasets/{sample_id}")
def admin_update_dataset(
    sample_id: int,
    payload: DatasetUpdateRequest,
    admin: AdminUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    sample = db.get(DatasetSample, sample_id)
    if sample is None:
        raise HTTPException(status_code=404, detail="Muestra no encontrada.")
    sample.quality_rating = payload.quality_rating
    if payload.vertical_tag is not None:
        sample.vertical_tag = payload.vertical_tag.strip()[:64] or "general"
    db.commit()
    return {"ok": True, "id": sample.id}


@router.get("/api/admin/datasets/export.jsonl")
def admin_export_datasets(
    only_approved: bool = Query(default=True),
    vertical_tag: str | None = Query(default=None),
    admin: AdminUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    content = export_samples_jsonl(db, only_approved=only_approved, vertical_tag=vertical_tag)
    return PlainTextResponse(
        content=content,
        media_type="application/jsonl",
        headers={"Content-Disposition": 'attachment; filename="ariana_llm_finetune.jsonl"'},
    )
