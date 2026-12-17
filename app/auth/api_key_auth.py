"""Bearer API key authentication, model ACL, RPM throttling, and balance/budget enforcement."""

from __future__ import annotations

import json
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from decimal import Decimal

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import hash_api_key
from app.db.database import get_db
from app.db.models import ApiKey, UsageLog

_rpm_lock = threading.Lock()
_rpm_buckets: dict[int, deque[float]] = defaultdict(deque)


def reset_rpm_buckets() -> None:
    with _rpm_lock:
        _rpm_buckets.clear()


def _check_rpm(key_id: int, limit: int) -> None:
    if limit <= 0:
        return
    now = time.monotonic()
    cutoff = now - 60.0
    with _rpm_lock:
        bucket = _rpm_buckets[key_id]
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= limit:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail={
                    "error": {
                        "message": f"Límite de velocidad excedido ({limit} solicitudes/minuto).",
                        "type": "rate_limit_exceeded",
                        "code": "rate_limit_exceeded",
                    }
                },
            )
        bucket.append(now)


def _openai_error(status_code: int, message: str, err_type: str, code: str) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"error": {"message": message, "type": err_type, "code": code}},
    )


def parse_allowed_models(api_key: ApiKey) -> list[str]:
    try:
        items = json.loads(api_key.allowed_models_json or '["*"]')
        if isinstance(items, list):
            return [str(x).strip() for x in items if str(x).strip()]
    except Exception:
        pass
    return ["*"]


def is_model_allowed(api_key: ApiKey, model_alias: str) -> bool:
    allowed = parse_allowed_models(api_key)
    return "*" in allowed or model_alias in allowed


def enforce_billing_allowance(db: Session, api_key: ApiKey) -> None:
    if api_key.billing_mode == "prepaid":
        balance = Decimal(str(api_key.credit_balance_usd or 0))
        if balance <= Decimal("0"):
            raise _openai_error(
                status.HTTP_402_PAYMENT_REQUIRED,
                "Saldo de créditos agotado para esta API Key. Recarga saldo en Ariana LLM.",
                "insufficient_quota",
                "insufficient_quota",
            )
        return

    # Postpaid optional monthly hard limit
    if api_key.monthly_limit_usd is not None:
        limit = Decimal(str(api_key.monthly_limit_usd))
        if limit >= Decimal("0"):
            month_start = datetime.now(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            spent = db.scalar(
                select(func.coalesce(func.sum(UsageLog.cost_usd), 0)).where(
                    UsageLog.api_key_id == api_key.id,
                    UsageLog.created_at >= month_start,
                )
            )
            spent_dec = Decimal(str(spent or 0))
            if spent_dec >= limit:
                raise _openai_error(
                    status.HTTP_402_PAYMENT_REQUIRED,
                    f"Límite mensual alcanzado (${spent_dec:.4f} / ${limit:.4f} USD) para esta API Key.",
                    "insufficient_quota",
                    "monthly_limit_exceeded",
                )


def authenticate_api_key(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> ApiKey:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise _openai_error(
            status.HTTP_401_UNAUTHORIZED,
            "Falta el encabezado Authorization: Bearer <API_KEY>.",
            "authentication_error",
            "missing_api_key",
        )
    raw_key = authorization.split(" ", 1)[1].strip()
    if not raw_key:
        raise _openai_error(
            status.HTTP_401_UNAUTHORIZED,
            "API Key vacía.",
            "authentication_error",
            "invalid_api_key",
        )

    key_hash = hash_api_key(raw_key)
    api_key = db.scalar(select(ApiKey).where(ApiKey.key_hash == key_hash))
    if api_key is None:
        raise _openai_error(
            status.HTTP_401_UNAUTHORIZED,
            "API Key inválida.",
            "authentication_error",
            "invalid_api_key",
        )
    if not api_key.is_active:
        raise _openai_error(
            status.HTTP_403_FORBIDDEN,
            "Esta API Key se encuentra pausada o revocada.",
            "permission_error",
            "api_key_inactive",
        )

    _check_rpm(api_key.id, int(api_key.rpm_limit or 0))
    return api_key
