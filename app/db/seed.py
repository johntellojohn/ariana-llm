"""Idempotent bootstrap seed for admin user, local Ollama node, and Ariana model catalog."""

from __future__ import annotations

import json
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings, hash_password
from app.db.models import AdminUser, InferenceNode, ModelCatalog, ModelPriceHistory, utcnow

INITIAL_MODELS: list[dict] = [
    {
        "alias": "ariana-fast",
        "display_name": "Ariana Fast",
        "tier": "fast",
        "tier_label": "Nivel 1 — Veloz",
        "reference_equivalent": "Ref. tipo GPT-4o-mini / DeepSeek Chat ligero",
        "description": "Ultra rápido para WhatsApp de alto volumen, clasificación, ruteo y llamadas de voz en tiempo real con Ariana VozLab.",
        "backend_model": "qwen3:8b",
        "capabilities": ["chat", "streaming", "tools", "json"],
        "context_window": 16384,
        "vram_estimate_gb": Decimal("5.00"),
        "keep_alive": "24h",
        "default_temperature": Decimal("0.35"),
        "input_price": Decimal("0.08000000"),
        "output_price": Decimal("0.24000000"),
        "is_public": True,
        "sort_order": 10,
    },
    {
        "alias": "ariana-pro",
        "display_name": "Ariana Pro",
        "tier": "pro",
        "tier_label": "Nivel 2 — Profesional",
        "reference_equivalent": "Ref. entre GPT-4o-mini alto y GPT-4o en español y tool calling",
        "description": "Modelo principal para agentes de EVA con instrucciones complejas, agendamiento de citas y ejecución precisa de herramientas.",
        "backend_model": "qwen2.5:14b",
        "capabilities": ["chat", "streaming", "tools", "json"],
        "context_window": 12288,
        "vram_estimate_gb": Decimal("9.50"),
        "keep_alive": "5m",
        "default_temperature": Decimal("0.35"),
        "input_price": Decimal("0.18000000"),
        "output_price": Decimal("0.54000000"),
        "is_public": True,
        "sort_order": 20,
    },
    {
        "alias": "ariana-vision",
        "display_name": "Ariana Vision",
        "tier": "vision",
        "tier_label": "Nivel 2 — Visión & OCR",
        "reference_equivalent": "Ref. tipo GPT-4o-mini Visión / OCR",
        "description": "Lectura de comprobantes de pago, facturas, recetas médicas, cédulas y documentos escaneados en español.",
        "backend_model": "qwen2.5vl:7b",
        "capabilities": ["chat", "streaming", "vision", "json"],
        "context_window": 8192,
        "vram_estimate_gb": Decimal("6.00"),
        "keep_alive": "3m",
        "default_temperature": Decimal("0.20"),
        "input_price": Decimal("0.22000000"),
        "output_price": Decimal("0.60000000"),
        "is_public": True,
        "sort_order": 30,
    },
    {
        "alias": "ariana-ocr-es",
        "display_name": "Ariana OCR Español",
        "tier": "vision",
        "tier_label": "Nivel 2+ — Visión & OCR Directo",
        "reference_equivalent": "Ref. tipo GPT-4o Visión rápido (OCR directo en español)",
        "description": "Motor OCR/Visión Qwen3-VL 8B Instruct sin pensamiento oculto: lectura rápida (~2-3s) y precisa en español de comprobantes bancarios, cédulas, facturas y documentos.",
        "backend_model": "qwen3-vl:8b-instruct",
        "capabilities": ["chat", "streaming", "vision", "ocr", "json"],
        "context_window": 8192,
        "vram_estimate_gb": Decimal("6.00"),
        "keep_alive": "3m",
        "default_temperature": Decimal("0.00"),
        "input_price": Decimal("0.24000000"),
        "output_price": Decimal("0.65000000"),
        "is_public": True,
        "sort_order": 33,
    },
    {
        "alias": "ariana-ocr",
        "display_name": "Ariana OCR Pro (Razonamiento)",
        "tier": "vision",
        "tier_label": "Nivel 2+ — Visión & OCR Profundo",
        "reference_equivalent": "Ref. tipo GPT-4o Visión con razonamiento (CIE-10 y documentos médicos)",
        "description": "Motor OCR/Visión Qwen3-VL 8B con razonamiento visual profundo para documentos médicos complejos, códigos CIE-10 difíciles y tablas escaneadas.",
        "backend_model": "qwen3-vl:8b",
        "capabilities": ["chat", "streaming", "vision", "ocr", "json"],
        "context_window": 8192,
        "vram_estimate_gb": Decimal("6.20"),
        "keep_alive": "3m",
        "default_temperature": Decimal("0.00"),
        "input_price": Decimal("0.25000000"),
        "output_price": Decimal("0.70000000"),
        "is_public": True,
        "sort_order": 35,
    },
    {
        "alias": "ariana-embed",
        "display_name": "Ariana Embed",
        "tier": "embed",
        "tier_label": "Base — Vectores & RAG",
        "reference_equivalent": "Ref. tipo text-embedding-3-small/large multilingüe",
        "description": "Embeddings multilingües de alta precisión en español para búsqueda semántica y base de conocimiento RAG en EVA.",
        "backend_model": "bge-m3",
        "capabilities": ["embeddings"],
        "context_window": 8192,
        "vram_estimate_gb": Decimal("1.20"),
        "keep_alive": "30m",
        "default_temperature": Decimal("0.00"),
        "input_price": Decimal("0.02000000"),
        "output_price": Decimal("0.00000000"),
        "is_public": True,
        "sort_order": 40,
    },
    {
        "alias": "ariana-reason",
        "display_name": "Ariana Reason",
        "tier": "reason",
        "tier_label": "Especial — Razonamiento",
        "reference_equivalent": "Ref. tipo o3-mini / DeepSeek Reasoner compacto",
        "description": "Razonamiento paso a paso para análisis profundos, informes ejecutivos, auditorías y lógica compleja.",
        "backend_model": "deepseek-r1:14b",
        "capabilities": ["chat", "streaming", "reasoning"],
        "context_window": 16384,
        "vram_estimate_gb": Decimal("9.00"),
        "keep_alive": "3m",
        "default_temperature": Decimal("0.50"),
        "input_price": Decimal("0.30000000"),
        "output_price": Decimal("0.90000000"),
        "is_public": True,
        "sort_order": 50,
    },
    {
        "alias": "ariana-coder",
        "display_name": "Ariana Coder",
        "tier": "coder",
        "tier_label": "Especial — Ingeniería & SQL",
        "reference_equivalent": "Ref. asistente especializado en código y SQL",
        "description": "Especializado en generación de código, consultas SQL, revisión técnica y automatizaciones internas.",
        "backend_model": "qwen2.5-coder:14b",
        "capabilities": ["chat", "streaming", "code"],
        "context_window": 16384,
        "vram_estimate_gb": Decimal("9.00"),
        "keep_alive": "3m",
        "default_temperature": Decimal("0.20"),
        "input_price": Decimal("0.20000000"),
        "output_price": Decimal("0.60000000"),
        "is_public": False,
        "sort_order": 60,
    },
]


def run_seed(db: Session) -> None:
    settings = get_settings()

    # 1. Bootstrap admin user
    existing_admin = db.scalar(select(AdminUser).limit(1))
    if existing_admin is None:
        db.add(
            AdminUser(
                username=settings.admin_bootstrap_user,
                email=settings.admin_bootstrap_email,
                password_hash=hash_password(settings.admin_bootstrap_password),
                role="owner",
                is_active=True,
            )
        )
        db.flush()

    # 2. Default local Ollama inference node
    node = db.scalar(select(InferenceNode).order_by(InferenceNode.priority.asc(), InferenceNode.id.asc()).limit(1))
    if node is None:
        node = InferenceNode(
            name="rtx-5070ti-local",
            engine="ollama",
            base_url=settings.ollama_base_url,
            gpu_label="NVIDIA GeForce RTX 5070 Ti",
            vram_gb=16,
            priority=1,
            is_active=True,
            notes="Nodo principal Windows RTX 5070 Ti compartido con Ariana VozLab.",
        )
        db.add(node)
        db.flush()

    # 3. Starter Ariana model catalog + initial v1 price history (idempotent per alias so new models are added safely on upgrades)
    existing_aliases = set(db.scalars(select(ModelCatalog.alias)).all())
    now = utcnow()
    for spec in INITIAL_MODELS:
        if spec["alias"] in existing_aliases:
            continue
        model = ModelCatalog(
            alias=spec["alias"],
            display_name=spec["display_name"],
            tier=spec["tier"],
            tier_label=spec["tier_label"],
            reference_equivalent=spec["reference_equivalent"],
            description=spec["description"],
            node_id=node.id,
            backend_model=spec["backend_model"],
            capabilities_json=json.dumps(spec["capabilities"]),
            context_window=spec["context_window"],
            vram_estimate_gb=spec["vram_estimate_gb"],
            keep_alive=spec["keep_alive"],
            default_temperature=spec["default_temperature"],
            current_input_price_per_1m=spec["input_price"],
            current_output_price_per_1m=spec["output_price"],
            currency="USD",
            is_public=spec["is_public"],
            is_active=True,
            sort_order=spec["sort_order"],
        )
        db.add(model)
        db.flush()

        db.add(
            ModelPriceHistory(
                model_id=model.id,
                version=1,
                input_price_per_1m=spec["input_price"],
                output_price_per_1m=spec["output_price"],
                effective_from=now,
                effective_to=None,
                change_note="Tarifa inicial de lanzamiento",
                changed_by="system",
            )
        )

    db.commit()

    from app.api.oauth_portal_api import ensure_oauth_seed

    ensure_oauth_seed(db)
