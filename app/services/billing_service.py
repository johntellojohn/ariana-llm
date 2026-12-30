"""Immutable historical pricing engine, usage accounting, and client billing statements."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import (
    ApiKey,
    BillingLedger,
    ModelCatalog,
    ModelPriceHistory,
    UsageLog,
    utcnow,
)

ONE_MILLION = Decimal("1000000")
Q8 = Decimal("0.00000001")


def to_decimal(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value.quantize(Q8, rounding=ROUND_HALF_UP)
    if value is None or value == "":
        return Decimal("0").quantize(Q8)
    return Decimal(str(value)).quantize(Q8, rounding=ROUND_HALF_UP)


def compute_cost_usd(
    prompt_tokens: int,
    completion_tokens: int,
    input_price_per_1m: Decimal | float | str,
    output_price_per_1m: Decimal | float | str,
) -> Decimal:
    p_tok = Decimal(max(0, int(prompt_tokens)))
    c_tok = Decimal(max(0, int(completion_tokens)))
    p_rate = to_decimal(input_price_per_1m)
    c_rate = to_decimal(output_price_per_1m)
    cost = (p_tok * p_rate + c_tok * c_rate) / ONE_MILLION
    return cost.quantize(Q8, rounding=ROUND_HALF_UP)


def get_active_price_version(db: Session, model: ModelCatalog) -> ModelPriceHistory:
    active = db.scalar(
        select(ModelPriceHistory)
        .where(
            ModelPriceHistory.model_id == model.id,
            ModelPriceHistory.effective_to.is_(None),
        )
        .order_by(ModelPriceHistory.version.desc())
        .limit(1)
    )
    if active is not None:
        return active

    # Defensive self-heal if a model was inserted without price history
    created = ModelPriceHistory(
        model_id=model.id,
        version=1,
        input_price_per_1m=to_decimal(model.current_input_price_per_1m),
        output_price_per_1m=to_decimal(model.current_output_price_per_1m),
        effective_from=utcnow(),
        effective_to=None,
        change_note="Tarifa inicial regenerada",
        changed_by="system",
    )
    db.add(created)
    db.flush()
    return created


def update_model_price(
    db: Session,
    model: ModelCatalog,
    new_input_price_per_1m: Decimal | float | str,
    new_output_price_per_1m: Decimal | float | str,
    change_note: str = "Actualización de tarifa",
    changed_by: str = "admin",
) -> ModelPriceHistory:
    """Close current active tariff and create a new version without altering past consumption."""
    in_dec = to_decimal(new_input_price_per_1m)
    out_dec = to_decimal(new_output_price_per_1m)
    now = utcnow()

    current = db.scalar(
        select(ModelPriceHistory)
        .where(
            ModelPriceHistory.model_id == model.id,
            ModelPriceHistory.effective_to.is_(None),
        )
        .order_by(ModelPriceHistory.version.desc())
        .limit(1)
    )

    next_version = 1
    if current is not None:
        if (
            to_decimal(current.input_price_per_1m) == in_dec
            and to_decimal(current.output_price_per_1m) == out_dec
        ):
            return current
        current.effective_to = now
        next_version = int(current.version) + 1

    new_record = ModelPriceHistory(
        model_id=model.id,
        version=next_version,
        input_price_per_1m=in_dec,
        output_price_per_1m=out_dec,
        effective_from=now,
        effective_to=None,
        change_note=(change_note or "Actualización de tarifa").strip()[:255],
        changed_by=changed_by,
    )
    model.current_input_price_per_1m = in_dec
    model.current_output_price_per_1m = out_dec
    model.updated_at = now
    db.add(new_record)
    db.flush()
    return new_record


def record_usage_and_charge(
    db: Session,
    *,
    request_id: str,
    api_key: ApiKey | None,
    model: ModelCatalog | None,
    model_alias: str,
    backend_model: str,
    node_id: int | None,
    endpoint: str,
    prompt_tokens: int,
    completion_tokens: int,
    ttft_ms: int | None,
    total_ms: int,
    status_code: int = 200,
    error_message: str | None = None,
    client_ip: str | None = None,
) -> UsageLog:
    price_version: ModelPriceHistory | None = None
    in_rate = Decimal("0").quantize(Q8)
    out_rate = Decimal("0").quantize(Q8)
    cost_usd = Decimal("0").quantize(Q8)

    if model is not None:
        price_version = get_active_price_version(db, model)
        in_rate = to_decimal(price_version.input_price_per_1m)
        out_rate = to_decimal(price_version.output_price_per_1m)
        if status_code < 400:
            cost_usd = compute_cost_usd(prompt_tokens, completion_tokens, in_rate, out_rate)

    tps: Decimal | None = None
    if completion_tokens > 0 and total_ms > 0:
        tps = (Decimal(completion_tokens) / (Decimal(total_ms) / Decimal("1000"))).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )

    log = UsageLog(
        request_id=request_id,
        api_key_id=api_key.id if api_key else None,
        model_id=model.id if model else None,
        model_alias=model_alias,
        backend_model=backend_model,
        node_id=node_id,
        endpoint=endpoint,
        prompt_tokens=max(0, int(prompt_tokens)),
        completion_tokens=max(0, int(completion_tokens)),
        total_tokens=max(0, int(prompt_tokens)) + max(0, int(completion_tokens)),
        price_version_id=price_version.id if price_version else None,
        applied_input_price_per_1m=in_rate,
        applied_output_price_per_1m=out_rate,
        cost_usd=cost_usd,
        ttft_ms=ttft_ms,
        total_ms=max(0, int(total_ms)),
        tokens_per_sec=tps,
        status_code=status_code,
        error_message=error_message,
        client_ip=client_ip,
    )
    db.add(log)

    if api_key is not None:
        api_key.last_used_at = utcnow()
        if api_key.billing_mode == "prepaid" and cost_usd > Decimal("0"):
            api_key.credit_balance_usd = (to_decimal(api_key.credit_balance_usd) - cost_usd).quantize(
                Q8, rounding=ROUND_HALF_UP
            )

    db.commit()
    db.refresh(log)
    return log


def add_ledger_entry(
    db: Session,
    api_key: ApiKey,
    entry_type: str,
    amount_usd: Decimal | float | str,
    note: str = "",
    reference: str | None = None,
    created_by: str = "admin",
) -> BillingLedger:
    amt = to_decimal(amount_usd)
    entry = BillingLedger(
        api_key_id=api_key.id,
        entry_type=entry_type,
        amount_usd=amt,
        note=(note or "").strip()[:255],
        reference=(reference or "").strip()[:120] or None,
        created_by=created_by,
    )
    db.add(entry)
    if entry_type in ("credit_topup", "adjustment") and api_key.billing_mode == "prepaid":
        api_key.credit_balance_usd = (to_decimal(api_key.credit_balance_usd) + amt).quantize(
            Q8, rounding=ROUND_HALF_UP
        )
    db.commit()
    db.refresh(entry)
    return entry


def get_key_billing_statement(
    db: Session,
    api_key: ApiKey,
    start_dt: datetime | None = None,
    end_dt: datetime | None = None,
    model_alias: str | None = None,
) -> dict[str, Any]:
    """Compute lifetime totals, amount due / credit balance, and historical-price breakdown."""
    # Lifetime totals for exact "cuánto consumí y cuánto debo"
    lifetime_consumed = to_decimal(
        db.scalar(select(func.coalesce(func.sum(UsageLog.cost_usd), 0)).where(UsageLog.api_key_id == api_key.id))
    )
    lifetime_payments = to_decimal(
        db.scalar(
            select(func.coalesce(func.sum(BillingLedger.amount_usd), 0)).where(
                BillingLedger.api_key_id == api_key.id,
                BillingLedger.entry_type == "payment_received",
            )
        )
    )
    lifetime_topups = to_decimal(
        db.scalar(
            select(func.coalesce(func.sum(BillingLedger.amount_usd), 0)).where(
                BillingLedger.api_key_id == api_key.id,
                BillingLedger.entry_type == "credit_topup",
            )
        )
    )

    # Period filters
    filters = [UsageLog.api_key_id == api_key.id]
    if start_dt is not None:
        filters.append(UsageLog.created_at >= start_dt)
    if end_dt is not None:
        filters.append(UsageLog.created_at <= end_dt)
    if model_alias:
        filters.append(UsageLog.model_alias == model_alias)

    period_row = db.execute(
        select(
            func.count(UsageLog.id),
            func.coalesce(func.sum(UsageLog.prompt_tokens), 0),
            func.coalesce(func.sum(UsageLog.completion_tokens), 0),
            func.coalesce(func.sum(UsageLog.total_tokens), 0),
            func.coalesce(func.sum(UsageLog.cost_usd), 0),
        ).where(*filters)
    ).one()

    # Breakdown grouped by model + frozen historical tariff version
    breakdown_rows = db.execute(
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

    breakdown = [
        {
            "model_alias": row.model_alias,
            "price_version_id": row.price_version_id,
            "applied_input_price_per_1m": float(to_decimal(row.applied_input_price_per_1m)),
            "applied_output_price_per_1m": float(to_decimal(row.applied_output_price_per_1m)),
            "requests": int(row.requests),
            "prompt_tokens": int(row.prompt_tokens),
            "completion_tokens": int(row.completion_tokens),
            "total_tokens": int(row.prompt_tokens) + int(row.completion_tokens),
            "cost_usd": float(to_decimal(row.cost_usd)),
            "first_seen": row.first_seen.isoformat() if row.first_seen else None,
            "last_seen": row.last_seen.isoformat() if row.last_seen else None,
        }
        for row in breakdown_rows
    ]

    amount_due = max(Decimal("0").quantize(Q8), (lifetime_consumed - lifetime_payments).quantize(Q8))
    return {
        "api_key_id": api_key.id,
        "name": api_key.name,
        "owner_label": api_key.owner_label,
        "environment": api_key.environment,
        "billing_mode": api_key.billing_mode,
        "currency": "USD",
        "period": {
            "requests": int(period_row[0] or 0),
            "prompt_tokens": int(period_row[1] or 0),
            "completion_tokens": int(period_row[2] or 0),
            "total_tokens": int(period_row[3] or 0),
            "cost_usd": float(to_decimal(period_row[4])),
        },
        "lifetime": {
            "total_consumed_usd": float(lifetime_consumed),
            "total_payments_usd": float(lifetime_payments),
            "total_topups_usd": float(lifetime_topups),
            "amount_due_usd": float(amount_due) if api_key.billing_mode == "postpaid" else 0.0,
            "credit_balance_usd": float(to_decimal(api_key.credit_balance_usd))
            if api_key.billing_mode == "prepaid"
            else 0.0,
            "monthly_limit_usd": float(to_decimal(api_key.monthly_limit_usd))
            if api_key.monthly_limit_usd is not None
            else None,
        },
        "tariff_breakdown": breakdown,
    }
