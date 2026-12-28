"""OpenAI-compatible public API (/v1/models, /v1/chat/completions, /v1/embeddings, /v1/me/usage)."""

from __future__ import annotations

import json
import time
import uuid
from datetime import datetime
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.auth.api_key_auth import (
    authenticate_api_key,
    enforce_billing_allowance,
    is_model_allowed,
)
from app.db.database import get_db, get_session_factory
from app.db.models import ApiKey, ModelCatalog
from app.services.billing_service import (
    get_active_price_version,
    get_key_billing_statement,
    record_usage_and_charge,
    to_decimal,
)
from app.services.dataset_service import capture_sample_if_enabled
from app.services.ollama_client import (
    run_chat_completion,
    run_embeddings,
    stream_chat_completion,
)

router = APIRouter(prefix="/v1", tags=["openai-compat"])


def _openai_error(status_code: int, message: str, err_type: str, code: str) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"error": {"message": message, "type": err_type, "code": code}},
    )


def _resolve_model(db: Session, alias: str, api_key: ApiKey) -> ModelCatalog:
    clean_alias = (alias or "").strip()
    if not clean_alias:
        raise _openai_error(
            status.HTTP_400_BAD_REQUEST,
            "El campo 'model' es obligatorio.",
            "invalid_request_error",
            "missing_model",
        )

    model = db.scalar(
        select(ModelCatalog)
        .options(joinedload(ModelCatalog.node))
        .where(ModelCatalog.alias == clean_alias, ModelCatalog.is_active.is_(True))
    )
    if model is None:
        raise _openai_error(
            status.HTTP_404_NOT_FOUND,
            f"El modelo '{clean_alias}' no existe o está inactivo en Ariana LLM.",
            "invalid_request_error",
            "model_not_found",
        )
    if not is_model_allowed(api_key, model.alias):
        raise _openai_error(
            status.HTTP_403_FORBIDDEN,
            f"Tu API Key no tiene permiso para usar el modelo '{model.alias}'.",
            "permission_error",
            "model_not_allowed",
        )
    if model.node is None or not model.node.is_active:
        raise _openai_error(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            f"El nodo de inferencia asignado a '{model.alias}' no está activo.",
            "service_unavailable",
            "node_inactive",
        )
    return model


@router.get("/models")
def list_models(
    api_key: ApiKey = Depends(authenticate_api_key),
    db: Session = Depends(get_db),
):
    models = db.scalars(
        select(ModelCatalog)
        .where(ModelCatalog.is_active.is_(True))
        .order_by(ModelCatalog.sort_order.asc(), ModelCatalog.alias.asc())
    ).all()

    data = []
    for m in models:
        if not is_model_allowed(api_key, m.alias):
            continue
        data.append(
            {
                "id": m.alias,
                "object": "model",
                "created": int(m.created_at.timestamp()) if m.created_at else int(time.time()),
                "owned_by": "ariana-llm",
                "ariana_meta": {
                    "display_name": m.display_name,
                    "tier": m.tier,
                    "tier_label": m.tier_label,
                    "reference_equivalent": m.reference_equivalent,
                    "capabilities": json.loads(m.capabilities_json or "[]"),
                    "context_window": m.context_window,
                    "input_price_per_1m_usd": float(to_decimal(m.current_input_price_per_1m)),
                    "output_price_per_1m_usd": float(to_decimal(m.current_output_price_per_1m)),
                },
            }
        )
    return {"object": "list", "data": data}


@router.post("/chat/completions")
async def chat_completions(
    request: Request,
    api_key: ApiKey = Depends(authenticate_api_key),
    db: Session = Depends(get_db),
):
    try:
        body: dict[str, Any] = await request.json()
    except Exception:
        raise _openai_error(400, "Cuerpo JSON inválido.", "invalid_request_error", "invalid_json")

    enforce_billing_allowance(db, api_key)
    model = _resolve_model(db, str(body.get("model", "")), api_key)
    if not isinstance(body.get("messages"), list) or len(body["messages"]) == 0:
        raise _openai_error(400, "El campo 'messages' debe ser una lista no vacía.", "invalid_request_error", "invalid_messages")

    request_id = uuid.uuid4().hex[:24]
    client_ip = request.client.host if request.client else None
    is_stream = bool(body.get("stream", False))
    price_ver = get_active_price_version(db, model)

    if is_stream:
        api_key_id = api_key.id
        model_id = model.id
        model_alias = model.alias
        backend_model = model.backend_model
        node = model.node
        node_id = node.id
        messages_snapshot = body.get("messages") or []
        tools_snapshot = body.get("tools")

        async def sse_generator():
            metrics: dict[str, Any] = {}
            status_code = 200
            err_msg: str | None = None
            try:
                async for chunk in stream_chat_completion(node, model, body, request_id, metrics):
                    yield chunk
            except httpx.TimeoutException as exc:
                status_code = 504
                err_msg = f"{type(exc).__name__}: timeout esperando respuesta del motor de inferencia"
                err_payload = {
                    "error": {
                        "message": "El modelo tardó más de lo permitido generando la respuesta (timeout). Para documentos largos reduce max_tokens o divide el texto.",
                        "type": "upstream_timeout",
                        "code": "upstream_timeout",
                    }
                }
                yield f"data: {json.dumps(err_payload, ensure_ascii=False)}\n\n"
                yield "data: [DONE]\n\n"
            except Exception as exc:
                status_code = 502
                detail = str(exc).strip()
                err_msg = (f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__)[:500]
                err_payload = {
                    "error": {
                        "message": f"Error al comunicarse con el nodo de inferencia: {err_msg}",
                        "type": "upstream_error",
                        "code": "inference_error",
                    }
                }
                yield f"data: {json.dumps(err_payload, ensure_ascii=False)}\n\n"
                yield "data: [DONE]\n\n"
            finally:
                session = get_session_factory()()
                try:
                    k_obj = session.get(ApiKey, api_key_id)
                    m_obj = session.get(ModelCatalog, model_id)
                    record_usage_and_charge(
                        session,
                        request_id=request_id,
                        api_key=k_obj,
                        model=m_obj,
                        model_alias=model_alias,
                        backend_model=backend_model,
                        node_id=node_id,
                        endpoint="/v1/chat/completions",
                        prompt_tokens=int(metrics.get("prompt_tokens") or 0),
                        completion_tokens=int(metrics.get("completion_tokens") or 0),
                        ttft_ms=metrics.get("ttft_ms"),
                        total_ms=int(metrics.get("total_ms") or 0),
                        status_code=status_code,
                        error_message=err_msg,
                        client_ip=client_ip,
                    )
                    if status_code == 200 and k_obj and k_obj.capture_dataset_opt_in:
                        assistant_msg: dict[str, Any] = {
                            "role": "assistant",
                            "content": metrics.get("assistant_text") or "",
                        }
                        if metrics.get("tool_calls"):
                            assistant_msg["tool_calls"] = metrics["tool_calls"]
                        capture_sample_if_enabled(
                            session,
                            api_key=k_obj,
                            model_alias=model_alias,
                            messages=messages_snapshot,
                            tools=tools_snapshot,
                            assistant_message=assistant_msg,
                        )
                finally:
                    session.close()

        return StreamingResponse(
            sse_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                "X-Ariana-Request-Id": request_id,
                "X-Ariana-Price-Version": str(price_ver.version),
            },
        )

    # Non-streaming response
    started = time.perf_counter()
    try:
        result = await run_chat_completion(model.node, model, body, request_id)
    except httpx.HTTPStatusError as exc:
        elapsed = int((time.perf_counter() - started) * 1000)
        msg = f"HTTP {exc.response.status_code}: {exc.response.text[:300]}"
        record_usage_and_charge(
            db,
            request_id=request_id,
            api_key=api_key,
            model=model,
            model_alias=model.alias,
            backend_model=model.backend_model,
            node_id=model.node_id,
            endpoint="/v1/chat/completions",
            prompt_tokens=0,
            completion_tokens=0,
            ttft_ms=None,
            total_ms=elapsed,
            status_code=502,
            error_message=msg,
            client_ip=client_ip,
        )
        raise _openai_error(502, f"Error del motor de inferencia ({msg})", "upstream_error", "inference_error")
    except httpx.TimeoutException as exc:
        elapsed = int((time.perf_counter() - started) * 1000)
        err_msg = f"{type(exc).__name__}: timeout tras {elapsed}ms esperando inferencia"
        record_usage_and_charge(
            db,
            request_id=request_id,
            api_key=api_key,
            model=model,
            model_alias=model.alias,
            backend_model=model.backend_model,
            node_id=model.node_id,
            endpoint="/v1/chat/completions",
            prompt_tokens=0,
            completion_tokens=0,
            ttft_ms=None,
            total_ms=elapsed,
            status_code=504,
            error_message=err_msg,
            client_ip=client_ip,
        )
        raise _openai_error(
            504,
            "El modelo tardó más de lo permitido generando la respuesta (timeout). Para documentos largos usa stream=true o limita max_tokens.",
            "upstream_timeout",
            "upstream_timeout",
        )
    except Exception as exc:
        elapsed = int((time.perf_counter() - started) * 1000)
        detail = str(exc).strip()
        err_msg = (f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__)[:400]
        record_usage_and_charge(
            db,
            request_id=request_id,
            api_key=api_key,
            model=model,
            model_alias=model.alias,
            backend_model=model.backend_model,
            node_id=model.node_id,
            endpoint="/v1/chat/completions",
            prompt_tokens=0,
            completion_tokens=0,
            ttft_ms=None,
            total_ms=elapsed,
            status_code=502,
            error_message=err_msg,
            client_ip=client_ip,
        )
        raise _openai_error(502, f"No se pudo conectar al nodo de inferencia: {err_msg}", "upstream_error", "node_unreachable")

    log = record_usage_and_charge(
        db,
        request_id=request_id,
        api_key=api_key,
        model=model,
        model_alias=model.alias,
        backend_model=model.backend_model,
        node_id=model.node_id,
        endpoint="/v1/chat/completions",
        prompt_tokens=result.prompt_tokens,
        completion_tokens=result.completion_tokens,
        ttft_ms=result.ttft_ms,
        total_ms=result.total_ms,
        status_code=200,
        client_ip=client_ip,
    )

    if api_key.capture_dataset_opt_in:
        choices = result.response_payload.get("choices") or []
        if choices and isinstance(choices[0], dict) and choices[0].get("message"):
            capture_sample_if_enabled(
                db,
                api_key=api_key,
                model_alias=model.alias,
                messages=body.get("messages") or [],
                tools=body.get("tools"),
                assistant_message=choices[0]["message"],
            )

    return JSONResponse(
        content=result.response_payload,
        headers={
            "X-Ariana-Request-Id": request_id,
            "X-Ariana-Cost-USD": f"{float(to_decimal(log.cost_usd)):.8f}",
            "X-Ariana-Price-Version": str(price_ver.version),
        },
    )


@router.post("/embeddings")
async def create_embeddings(
    request: Request,
    api_key: ApiKey = Depends(authenticate_api_key),
    db: Session = Depends(get_db),
):
    try:
        body: dict[str, Any] = await request.json()
    except Exception:
        raise _openai_error(400, "Cuerpo JSON inválido.", "invalid_request_error", "invalid_json")

    enforce_billing_allowance(db, api_key)
    model = _resolve_model(db, str(body.get("model", "")), api_key)
    raw_input = body.get("input")
    if isinstance(raw_input, str):
        inputs = [raw_input]
    elif isinstance(raw_input, list) and all(isinstance(x, str) for x in raw_input) and len(raw_input) > 0:
        inputs = raw_input
    else:
        raise _openai_error(400, "El campo 'input' debe ser texto o lista de textos.", "invalid_request_error", "invalid_input")

    request_id = uuid.uuid4().hex[:24]
    client_ip = request.client.host if request.client else None
    price_ver = get_active_price_version(db, model)
    started = time.perf_counter()

    try:
        resp_data, prompt_tokens, total_ms = await run_embeddings(model.node, model, inputs)
    except Exception as exc:
        elapsed = int((time.perf_counter() - started) * 1000)
        record_usage_and_charge(
            db,
            request_id=request_id,
            api_key=api_key,
            model=model,
            model_alias=model.alias,
            backend_model=model.backend_model,
            node_id=model.node_id,
            endpoint="/v1/embeddings",
            prompt_tokens=0,
            completion_tokens=0,
            ttft_ms=None,
            total_ms=elapsed,
            status_code=502,
            error_message=str(exc)[:400],
            client_ip=client_ip,
        )
        raise _openai_error(502, f"Error al generar embeddings: {exc}", "upstream_error", "embedding_error")

    log = record_usage_and_charge(
        db,
        request_id=request_id,
        api_key=api_key,
        model=model,
        model_alias=model.alias,
        backend_model=model.backend_model,
        node_id=model.node_id,
        endpoint="/v1/embeddings",
        prompt_tokens=prompt_tokens,
        completion_tokens=0,
        ttft_ms=total_ms,
        total_ms=total_ms,
        status_code=200,
        client_ip=client_ip,
    )

    return JSONResponse(
        content=resp_data,
        headers={
            "X-Ariana-Request-Id": request_id,
            "X-Ariana-Cost-USD": f"{float(to_decimal(log.cost_usd)):.8f}",
            "X-Ariana-Price-Version": str(price_ver.version),
        },
    )


@router.get("/me/usage")
def my_usage(
    start_date: str | None = Query(default=None, description="ISO date YYYY-MM-DD"),
    end_date: str | None = Query(default=None, description="ISO date YYYY-MM-DD"),
    api_key: ApiKey = Depends(authenticate_api_key),
    db: Session = Depends(get_db),
):
    start_dt = _parse_date(start_date, end_of_day=False) if start_date else None
    end_dt = _parse_date(end_date, end_of_day=True) if end_date else None
    return get_key_billing_statement(db, api_key, start_dt=start_dt, end_dt=end_dt)


def _parse_date(value: str, end_of_day: bool = False) -> datetime:
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if len(value) == 10 and end_of_day:
            dt = dt.replace(hour=23, minute=59, second=59, microsecond=999999)
        return dt
    except Exception:
        raise _openai_error(400, f"Fecha inválida: {value}. Usa formato YYYY-MM-DD.", "invalid_request_error", "invalid_date")
