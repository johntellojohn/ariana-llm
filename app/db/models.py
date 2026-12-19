"""SQLAlchemy ORM models for Ariana LLM Platform."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AdminUser(Base):
    __tablename__ = "admin_users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(80), unique=True, nullable=False, index=True)
    email: Mapped[str] = mapped_column(String(160), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(32), default="owner", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class InferenceNode(Base):
    __tablename__ = "inference_nodes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    engine: Mapped[str] = mapped_column(String(32), default="ollama", nullable=False)  # ollama | vllm | openai_compat
    base_url: Mapped[str] = mapped_column(String(255), nullable=False)
    auth_token_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    gpu_label: Mapped[str] = mapped_column(String(120), default="NVIDIA RTX 5070 Ti", nullable=False)
    vram_gb: Mapped[int] = mapped_column(Integer, default=16, nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    models: Mapped[list["ModelCatalog"]] = relationship(back_populates="node")


class ModelCatalog(Base):
    __tablename__ = "model_catalog"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    alias: Mapped[str] = mapped_column(String(100), unique=True, nullable=False, index=True)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    tier: Mapped[str] = mapped_column(String(32), default="pro", nullable=False)  # fast | pro | vision | embed | reason | coder | ultra | custom
    tier_label: Mapped[str] = mapped_column(String(80), default="Nivel 2 — Profesional", nullable=False)
    reference_equivalent: Mapped[str] = mapped_column(String(180), default="", nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    node_id: Mapped[int] = mapped_column(ForeignKey("inference_nodes.id"), nullable=False)
    backend_model: Mapped[str] = mapped_column(String(140), nullable=False)
    capabilities_json: Mapped[str] = mapped_column(Text, default='["chat","streaming","tools"]', nullable=False)
    context_window: Mapped[int] = mapped_column(Integer, default=16384, nullable=False)
    vram_estimate_gb: Mapped[Decimal] = mapped_column(Numeric(6, 2), default=Decimal("5.00"), nullable=False)
    keep_alive: Mapped[str] = mapped_column(String(32), default="10m", nullable=False)
    default_temperature: Mapped[Decimal] = mapped_column(Numeric(4, 2), default=Decimal("0.40"), nullable=False)
    current_input_price_per_1m: Mapped[Decimal] = mapped_column(Numeric(18, 8), default=Decimal("0.15000000"), nullable=False)
    current_output_price_per_1m: Mapped[Decimal] = mapped_column(Numeric(18, 8), default=Decimal("0.45000000"), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), default="USD", nullable=False)
    is_public: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    node: Mapped["InferenceNode"] = relationship(back_populates="models")
    price_history: Mapped[list["ModelPriceHistory"]] = relationship(
        back_populates="model",
        cascade="all, delete-orphan",
        order_by="ModelPriceHistory.version.desc()",
    )


class ModelPriceHistory(Base):
    __tablename__ = "model_price_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    model_id: Mapped[int] = mapped_column(ForeignKey("model_catalog.id"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    input_price_per_1m: Mapped[Decimal] = mapped_column(Numeric(18, 8), nullable=False)
    output_price_per_1m: Mapped[Decimal] = mapped_column(Numeric(18, 8), nullable=False)
    effective_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    effective_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    change_note: Mapped[str] = mapped_column(String(255), default="Tarifa inicial", nullable=False)
    changed_by: Mapped[str] = mapped_column(String(80), default="system", nullable=False)

    model: Mapped["ModelCatalog"] = relationship(back_populates="price_history")

    __table_args__ = (Index("ix_price_history_model_active", "model_id", "effective_to"),)


class ApiKey(Base):
    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    owner_label: Mapped[str] = mapped_column(String(120), default="Interno", nullable=False)
    environment: Mapped[str] = mapped_column(String(24), default="demo", nullable=False)  # prod | demo | internal
    key_prefix: Mapped[str] = mapped_column(String(32), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    allowed_models_json: Mapped[str] = mapped_column(Text, default='["*"]', nullable=False)
    billing_mode: Mapped[str] = mapped_column(String(20), default="postpaid", nullable=False)  # postpaid | prepaid
    credit_balance_usd: Mapped[Decimal] = mapped_column(Numeric(18, 8), default=Decimal("0.00000000"), nullable=False)
    monthly_limit_usd: Mapped[Decimal | None] = mapped_column(Numeric(18, 8), nullable=True)
    rpm_limit: Mapped[int] = mapped_column(Integer, default=60, nullable=False)
    capture_dataset_opt_in: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    organization_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    created_by_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_by_email: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    created_by_name: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    origin_type: Mapped[str] = mapped_column(String(32), default="manual", nullable=False)
    origin_domain: Mapped[str] = mapped_column(String(180), default="", nullable=False, index=True)
    oauth_client_id: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    replaced_by_key_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UsageLog(Base):
    __tablename__ = "usage_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    api_key_id: Mapped[int | None] = mapped_column(ForeignKey("api_keys.id"), nullable=True)
    model_id: Mapped[int | None] = mapped_column(ForeignKey("model_catalog.id"), nullable=True)
    model_alias: Mapped[str] = mapped_column(String(100), nullable=False)
    backend_model: Mapped[str] = mapped_column(String(140), nullable=False)
    node_id: Mapped[int | None] = mapped_column(ForeignKey("inference_nodes.id"), nullable=True)
    endpoint: Mapped[str] = mapped_column(String(80), default="/v1/chat/completions", nullable=False)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    price_version_id: Mapped[int | None] = mapped_column(ForeignKey("model_price_history.id"), nullable=True)
    applied_input_price_per_1m: Mapped[Decimal] = mapped_column(Numeric(18, 8), default=Decimal("0"), nullable=False)
    applied_output_price_per_1m: Mapped[Decimal] = mapped_column(Numeric(18, 8), default=Decimal("0"), nullable=False)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(18, 8), default=Decimal("0"), nullable=False)
    ttft_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    tokens_per_sec: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    status_code: Mapped[int] = mapped_column(Integer, default=200, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    client_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    __table_args__ = (
        Index("ix_usage_logs_key_created", "api_key_id", "created_at"),
        Index("ix_usage_logs_model_created", "model_id", "created_at"),
        Index("ix_usage_logs_created", "created_at"),
    )


class BillingLedger(Base):
    __tablename__ = "billing_ledger"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    api_key_id: Mapped[int] = mapped_column(ForeignKey("api_keys.id"), nullable=False, index=True)
    entry_type: Mapped[str] = mapped_column(String(32), nullable=False)  # credit_topup | payment_received | adjustment
    amount_usd: Mapped[Decimal] = mapped_column(Numeric(18, 8), nullable=False)
    note: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_by: Mapped[str] = mapped_column(String(80), default="admin", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class DatasetSample(Base):
    __tablename__ = "dataset_samples"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    api_key_id: Mapped[int | None] = mapped_column(ForeignKey("api_keys.id"), nullable=True)
    model_alias: Mapped[str] = mapped_column(String(100), nullable=False)
    vertical_tag: Mapped[str] = mapped_column(String(64), default="general", nullable=False)
    messages_json: Mapped[str] = mapped_column(Text, nullable=False)
    tools_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    assistant_response_json: Mapped[str] = mapped_column(Text, nullable=False)
    quality_rating: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)  # pending | approved | rejected
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class PlatformSetting(Base):
    __tablename__ = "platform_settings"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class Organization(Base):
    __tablename__ = "organizations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(String(80), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(140), nullable=False)
    account_type: Mapped[str] = mapped_column(String(24), default="eva_tenant", nullable=False)  # eva_tenant | independent
    tenant_domain: Mapped[str] = mapped_column(String(180), default="", nullable=False, index=True)
    billing_mode: Mapped[str] = mapped_column(String(20), default="postpaid", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class PortalUser(Base):
    __tablename__ = "portal_users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(160), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(140), nullable=False)
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    auth_provider: Mapped[str] = mapped_column(String(24), default="ariana_sso", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class OrganizationMember(Base):
    __tablename__ = "organization_members"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("portal_users.id", ondelete="CASCADE"), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(24), default="owner", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    __table_args__ = (Index("ix_org_member_unique", "organization_id", "user_id", unique=True),)


class OAuthClient(Base):
    __tablename__ = "oauth_clients"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    client_id: Mapped[str] = mapped_column(String(80), unique=True, nullable=False, index=True)
    client_secret_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(140), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    allowed_redirect_patterns: Mapped[str] = mapped_column(Text, nullable=False)
    is_first_party: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class OAuthAuthCode(Base):
    __tablename__ = "oauth_auth_codes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    client_id: Mapped[str] = mapped_column(String(80), nullable=False)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False)
    organization_id: Mapped[int] = mapped_column(Integer, nullable=False)
    redirect_uri: Mapped[str] = mapped_column(Text, nullable=False)
    origin_domain: Mapped[str] = mapped_column(String(180), default="", nullable=False)
    origin_label: Mapped[str] = mapped_column(String(140), default="", nullable=False)
    action_mode: Mapped[str] = mapped_column(String(16), default="create", nullable=False)
    existing_key_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    scopes_json: Mapped[str] = mapped_column(Text, default='["chat","vision","embeddings"]', nullable=False)
    code_challenge: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
