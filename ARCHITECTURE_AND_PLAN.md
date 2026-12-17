# Ariana LLM (`ariana-llm`) — Arquitectura y Plan de Implementación

## 1. Visión y principio rector

**`ariana-llm`** es nuestra plataforma propia de **Proveedor LLM Marca Blanca** (100% compatible con la API de OpenAI), diseñada para:

1. **Servir modelos open-source locales (Ollama hoy; `vLLM` / multi-GPU mañana)** bajo alias propios de la marca **Ariana** (`ariana-fast`, `ariana-pro`, `ariana-vision`, `ariana-embed`, etc.).
2. **Ahorrar costos de tokens en EVA y `ariana-vozlab`** sin romper nada de lo actual:
   - `OPENAI` y `DEEPSEEK` siguen funcionando 100% intactos en EVA.
   - `ARIANA_LLM` se agrega como un proveedor configurable adicional al mismo nivel, seleccionable por agente, demo o empresa.
3. **Operar como un verdadero proveedor comercial (estilo OpenAI Platform):**
   - Un token independiente por cada **demo, cliente, empresa o aplicación**.
   - **Tarifas configurables por modelo según su fuerza/nivel** (precio por 1M tokens de entrada y salida).
   - **Historial inmutable de precios:** si un precio cambia hoy, todo el consumo anterior conserva para siempre el precio vigente en la fecha en que se consumió, permitiendo saber exactamente *"cuánto consumí y cuánto debo"*.
   - **Portabilidad total:** listo para desplegar donde se necesite mediante **Docker + Nginx SSL** o **Windows nativo + SSL** en el puerto configurado (`HOST_PORT=233`).
4. **Proyección a Machine Learning y modelos propios:**
   - Arquitectura desacoplada por **Nodos de Inferencia** (crecer de 1 × RTX 5070 Ti a múltiples GPUs/servidores sin cambiar API ni tokens).
   - Preparado desde el diseño para capturar datasets limpios (`opt-in`), exportarlos a JSONL (QLoRA / Unsloth) y registrar modelos propios especializados por vertical (`ariana-salud-v1`, `ariana-ventas-v1`, etc.).

---

## 2. Arquitectura técnica

```mermaid
flowchart LR
    EVA["EVA (Agentes Chat / Docs / RAG)"] -->|"HTTPS :233 /v1/* + Bearer Key"| GW
    VL["ariana-vozlab (:249 Llamadas)"] -->|"HTTPS/Local /v1/chat/completions"| GW
    Demos["Demos y Clientes Externos"] -->|"HTTPS :233 /v1/* + Bearer Key"| GW
    Admin["Consola Web Ariana LLM (/login, /app, /docs)"] --> GW

    subgraph HOST["ariana-llm (Python FastAPI + SQLAlchemy :3004 / SSL :233)"]
        GW["OpenAI-Compatible Gateway\n(Auth + Rate Limit + Streaming SSE + Tools)"]
        BILL["Motor de Tarifas Históricas y Contabilidad\n(Price Snapshot + Post-pago / Pre-pago)"]
        ROUTER["Router Multi-Nodo\n(Alias Ariana -> Nodo + Modelo Real)"]
        DB[("SQLite WAL / PostgreSQL\n./data/ariana_llm.db")]
        GW --> BILL --> DB
        GW --> ROUTER
    end

    ROUTER -->|"Nodo 1 (Hoy): 127.0.0.1:11434"| N1["RTX 5070 Ti 16 GB\nOllama Local"]
    ROUTER -.->|"Nodo 2 (Futuro): RTX 5090 / Multi-GPU"| N2["vLLM / Ollama Remoto\nModelos 32B / 70B / Propios"]
    ROUTER -.->|"Proxy Audio opcional (Fase 4)"| N3["ariana-vozlab Local\nFaster-Whisper STT / TTS"]
```

### Principios de infraestructura (consistentes con `ariana-vozlab` y `ariana-asterisk`)
- **Puerto público SSL asignado:** **`233`** (`HOST_PORT=233` → `https://sigcenter.ddns.net:233`).
- **Puerto interno de la app:** **`3004`** (`ariana-vozlab` usa `3003`).
- **`.env` minimalista:** únicamente variables de arranque, puerto, `DATA_DIR`, `DATABASE_URL` (opcional), `CONFIG_MASTER_KEY`, URL inicial de Ollama y credenciales bootstrap del administrador. Toda la operación (nodos, modelos, precios, API keys, límites y logs) se gestiona desde la consola web y persiste en `./data/`.
- **Doble modo de despliegue en el mismo repo:**
  - **Windows nativo (`DESKTOP-74SUS70`):** `.venv` liviano (sin PyTorch ni CUDA en Python; la GPU la maneja Ollama) + SSL nativo en `:233` reutilizando `fullchain.pem` y `key.pem` en `./nginx/certs/`.
  - **Docker + Nginx SSL:** `docker compose -f docker-compose.yml -f docker-compose.ssl.yml up -d --build` listo para cualquier servidor Linux/GPU.

---

## 3. Catálogo de modelos, equivalencias y escalabilidad GPU

El **Panel de Modelos** y la **Documentación API** mostrarán siempre el alias Ariana, nivel/fuerza, equivalencia de referencia, capacidades, VRAM estimada y tarifa vigente.

### Etapa 1 — Inicio actual (1 × RTX 5070 Ti 16 GB VRAM, compartida con `ariana-vozlab`)

| Alias Ariana | Nivel / Fuerza | Equivalencia de referencia | Modelo base (Ollama) | Capacidades | VRAM aprox. | Política VRAM (`keep_alive`) | Estado en `DESKTOP-74SUS70` |
|---|---|---|---|---|---|---|---|
| `ariana-fast` | Nivel 1 — Veloz | Ref. tipo `gpt-4o-mini` / `deepseek-chat` ligero | `qwen3:8b` *(o `qwen2.5:7b`)* | Chat, Streaming, Tools, JSON | ~5.0 GB | Residente (`30m` / `24h`) | Por descargar |
| `ariana-pro` | Nivel 2 — Profesional | Ref. entre `gpt-4o-mini` alto y `gpt-4o` en español y tools | `qwen2.5:14b` *(actualizable a `qwen3:14b`)* | Chat, Streaming, Tools, JSON | ~9.0 GB | Bajo demanda / Residente (`15m`) | **Instalado** |
| `ariana-vision` | Nivel 2 — Visión / OCR | Ref. tipo `gpt-4o-mini` Visión | `qwen2.5vl:7b` | Chat, Visión, OCR facturas/PDFs | ~6.0 GB | Bajo demanda (`3m`) | Por descargar |
| `ariana-embed` | Base — Embeddings | Ref. tipo `text-embedding-3-small/large` multilingüe | `bge-m3` | Embeddings RAG (español) | ~1.2 GB | Residente (`30m`) | Por descargar |
| `ariana-reason` | Especial — Razonamiento | Ref. tipo `o3-mini` / `deepseek-reasoner` compacto | `deepseek-r1:14b` | Razonamiento profundo, análisis | ~9.0 GB | Bajo demanda (`3m`) | **Instalado** |
| `ariana-coder` | Especial — Código *(interno)* | Ref. asistente de programación local | `qwen2.5-coder:14b` | Código, SQL, scripts | ~9.0 GB | Bajo demanda (`3m`) | **Instalado** |

> **Regla operativa de VRAM (16 GB compartidos con VozLab):** `ariana-vozlab` (Faster-Whisper `large-v3-turbo`) usa ~2.5–3.0 GB VRAM. Mantener `ariana-fast` (~5 GB) + `ariana-embed` (~1.2 GB) residentes deja margen seguro; los modelos de 9 GB (`ariana-pro`, `ariana-reason`) y visión (`ariana-vision`) se cargan bajo demanda con `keep_alive` corto para evitar saturación.

### Etapa 2 — Escalado a 32 GB VRAM (RTX 5090 32 GB o 2 × RTX 5070 Ti)

| Alias Ariana | Nivel / Fuerza | Equivalencia de referencia | Modelo base sugerido | VRAM aprox. |
|---|---|---|---|---|
| `ariana-ultra` | Nivel 3 — Alto Razonamiento | Ref. cercano a `gpt-4o` / `claude-3.5` en español y tools | `qwen3:32b` / `qwen2.5:32b` / `gemma3:27b` | ~19–22 GB |
| `ariana-vision-pro` | Nivel 3 — OCR Avanzado | Documentos densos, tablas médicas y formularios complejos | `qwen2.5vl:32b` / `gemma3:27b` | ~18–20 GB |

### Etapa 3 — Multi-GPU (48–96+ GB VRAM) + Modelos Propios (Machine Learning / Fine-Tuning)

| Alias Ariana | Nivel / Fuerza | Descripción |
|---|---|---|
| `ariana-max` | Nivel 4 — Flagship | Modelos 70B+ (`llama3.3:70b`, `qwen2.5:72b`) sobre nodo Linux con `vLLM` multi-GPU. |
| `ariana-salud-v1`, `ariana-ventas-v1`, ... | **Modelos Propios (Verticales)** | Modelos entrenados con QLoRA/Unsloth sobre datos propios curados y desplegados como modelos nativos del catálogo. |

---

## 4. Diseño de base de datos y contabilidad histórica inmutable

Implementado con **SQLAlchemy 2.0** sobre **SQLite en modo WAL** (`./data/ariana_llm.db`) y compatible 1:1 con **PostgreSQL** cambiando únicamente `DATABASE_URL` en `.env`.

### Tablas principales

1. **`admin_users`**
   - Usuarios de acceso a la consola web (`username`, `email`, `password_hash` PBKDF2/Argon2, `role`, `is_active`, `created_at`, `last_login_at`).
2. **`inference_nodes`** *(escalabilidad multi-GPU)*
   - `id`, `name` (ej. `rtx-5070ti-local`), `engine` (`ollama` | `vllm` | `openai_compat`), `base_url`, `auth_token_enc` (cifrado AES-256-GCM), `gpu_label`, `vram_gb`, `is_active`, `priority`.
3. **`model_catalog`** *(catálogo de modelos marca blanca)*
   - `id`, `alias` (único, ej. `ariana-pro`), `display_name`, `tier` (`fast` | `pro` | `vision` | `embed` | `reason` | `ultra` | `custom`), `reference_equivalent` (texto visible en panel y docs), `description`, `node_id`, `backend_model` (ej. `qwen2.5:14b`), `capabilities_json` (`chat`, `tools`, `vision`, `embeddings`, `streaming`), `context_window`, `keep_alive`, `default_temperature`, `is_public`, `is_active`, `sort_order`.
   - `current_input_price_per_1m` (Decimal/Numeric), `current_output_price_per_1m` (Decimal/Numeric), `currency` (`USD`).
4. **`model_price_history`** *(tarifas versionadas — NUNCA se borran ni sobrescriben)*
   - `id`, `model_id`, `version`, `input_price_per_1m`, `output_price_per_1m`, `effective_from`, `effective_to` (`NULL` si es la vigente), `change_note`, `changed_by`.
   - Al actualizar el precio de un modelo en el panel: se cierra el registro vigente (`effective_to = now()`) y se inserta una nueva versión con `effective_from = now()`.
5. **`api_keys`** *(tokens individuales por demo / cliente / sistema)*
   - `id`, `name` (ej. `EVA Producción`, `Demo Clínica Norte`), `owner_label` (cliente/empresa), `environment` (`prod` | `demo` | `internal`), `key_prefix` (ej. `ak_live_9f3a...`), `key_hash` (SHA-256; la clave completa solo se muestra una vez al crearse), `allowed_models_json` (`["*"]` o lista explícita), `billing_mode` (`postpaid` | `prepaid`), `credit_balance_usd`, `monthly_limit_usd`, `rpm_limit`, `is_active`, `capture_dataset_opt_in`, `expires_at`, `created_at`, `last_used_at`.
6. **`usage_logs`** *(libro mayor de consumo con precio congelado por petición)*
   - `id`, `request_id`, `api_key_id`, `model_id`, `model_alias`, `backend_model`, `node_id`, `endpoint` (`/v1/chat/completions`, `/v1/embeddings`, etc.), `prompt_tokens`, `completion_tokens`, `total_tokens`, `price_version_id`, **`applied_input_price_per_1m`**, **`applied_output_price_per_1m`**, **`cost_usd`**, `ttft_ms`, `total_ms`, `tokens_per_sec`, `status_code`, `error_message`, `client_ip`, `created_at`.
   - **Garantía contable:** cualquier reporte histórico suma `cost_usd` congelado y agrupa por `price_version_id` → los cambios futuros de tarifa jamás alteran deudas ni facturas pasadas.
7. **`billing_ledger`** *(pagos, recargas de crédito y cierres de cuenta)*
   - `id`, `api_key_id`, `entry_type` (`credit_topup` | `payment_received` | `adjustment`), `amount_usd`, `note`, `reference`, `created_by`, `created_at`.
   - Permite responder al instante: **Total consumido**, **Total pagado/abonado** y **Saldo pendiente / Crédito disponible**.
8. **`dataset_samples`** *(semilla para Machine Learning / Fine-Tuning propio)*
   - `id`, `api_key_id`, `model_alias`, `messages_json`, `tools_json`, `assistant_response_json`, `quality_rating` (`approved` | `rejected` | `pending`), `vertical_tag` (ej. `salud`, `ventas`, `agenda`), `created_at`.

---

## 5. API OpenAI-Compatible expuesta (`https://<host>:233`)

Todos los endpoints `/v1/*` validan `Authorization: Bearer ak_...`, permisos de modelo, RPM y límite/saldo de la API key:

| Método | Ruta | Descripción |
|---|---|---|
| `GET` | `/api/health` | Estado del servicio, BD y conectividad con nodos Ollama. |
| `GET` | `/v1/models` | Catálogo OpenAI-compatible de los modelos permitidos para ese token (incluye metadata `ariana_tier`, `reference_equivalent`, precios vigentes). |
| `POST` | `/v1/chat/completions` | Chat completo compatible con OpenAI: **streaming SSE**, **tool calling (`tools`, `tool_choice`)**, **visión (`image_url` base64/URL)** y `response_format` JSON. Devuelve `usage` estándar + headers `X-Ariana-Cost-USD`, `X-Ariana-Price-Version`. |
| `POST` | `/v1/embeddings` | Embeddings compatibles con OpenAI (`bge-m3` → `ariana-embed`). |
| `GET` | `/v1/me/usage` | Resumen del consumo y saldo/deuda del propio token autenticado (útil para que EVA o clientes muestren su consumo en tiempo real). |
| `POST` | `/v1/audio/transcriptions` | *(Fase 4)* Proxy autenticado/facturado hacia Faster-Whisper local de `ariana-vozlab`. |

---

## 6. Diseño de la plataforma web (estilo OpenAI Platform — Marca Ariana LLM)

1. **`/login` (Acceso limpio estilo OpenAI Platform):**
   - Tarjeta centrada con logotipo/identidad **Ariana LLM Platform**, login usuario/contraseña.
   - Tarjetas inferiores de acceso directo a **Documentación API**, **Referencia de Modelos y Tarifas** y **Guía rápida para EVA**.
2. **Consola principal (`/app`, tema oscuro profesional con navegación lateral):**
   - **Home (Dashboard):**
     - Selector de rango (`24h`, `7d`, `14d`, `30d`) + botón primario **`+ Create API key`**.
     - KPIs con mini-gráficas: **Total tokens**, **Total requests**, **Consumo del periodo (USD)**, **Por cobrar / Balance**, **Latencia promedio (TTFT / tok/s)** y **Estado GPU RTX en vivo** (`nvidia-smi` + modelos cargados en `ollama ps`).
     - Columna derecha: **Modelos disponibles** ordenados por fuerza/nivel con badge de estado en VRAM y precio por 1M tokens.
   - **Modelos y Tarifas:**
     - Tabla completa con alias Ariana, nivel/fuerza, **equivalencia de referencia**, nodo/motor Ollama, capacidades, VRAM, `keep_alive`, precio entrada/salida por 1M.
     - Modal para crear/editar modelo, cambiar tarifa (creando nueva versión histórica con nota) y ver el **timeline de precios históricos** de cada modelo.
     - Acciones directas de Ollama: listar modelos descargados, ver cargados en VRAM, probar carga y lanzar descarga (`ollama pull`) desde el panel.
   - **API Keys (Tokens por Demo / Cliente):**
     - Crear token para cada demo/cliente/tenant con nombre, propietario, entorno (`Prod` / `Demo` / `Interno`), modelos permitidos, modo (`Post-pago` o `Pre-pago`), presupuesto/saldo y límite RPM.
     - Tabla mostrando consumo acumulado, deuda/crédito actual, última actividad, pausa instantánea y revocación.
   - **Consumo y Facturación ("Cuánto consumí y cuánto debo"):**
     - Filtro por cliente/token, modelo y fechas.
     - Desglose exacto **agrupado por versión de tarifa histórica** (demostrando qué consumo se cobró al precio anterior y cuál al precio nuevo).
     - Registro de pagos recibidos / recargas de crédito y exportación a CSV.
   - **Logs & Auditoría:**
     - Registro detallado por petición: fecha, token/cliente, modelo, tokens in/out, tarifa aplicada, costo USD, TTFT, duración total, tok/s y estado HTTP/error.
   - **Playground:**
     - Chat interactivo para probar cualquier modelo del catálogo (con streaming en vivo, selector de temperatura/system prompt, prueba de imagen para `ariana-vision` y visualización inmediata de tokens + costo exacto de la respuesta).
   - **Entrenamiento & Datasets (Roadmap ML):**
     - Gestión de perfiles/Modelfiles especializados, revisión de muestras `opt-in` capturadas, etiquetado por vertical y exportación en formato **JSONL** listo para fine-tuning (Unsloth / QLoRA).
   - **Documentación API (`/docs`):**
     - Documentación integrada con marca Ariana: autenticación Bearer, tabla dinámica de modelos + equivalencias + tarifas actuales, y snippets listos para copiar (`curl`, Python `openai` SDK, Node.js `openai` SDK, PHP/Laravel EVA).
   - **Configuración & Nodos:**
     - Gestión de nodos de inferencia (Ollama local hoy; futuros nodos GPU/vLLM), cambio de contraseña admin y configuración de alertas.

---

## 7. Estructura del repositorio `ariana-llm`

```text
ariana-llm/
├── ARCHITECTURE_AND_PLAN.md      # Este documento
├── README.md                     # Guía rápida Docker + Windows + API
├── .env.example                  # Variables mínimas de servidor y bootstrap
├── .gitignore
├── Dockerfile                    # Python 3.12-slim liviano (sin CUDA pesado)
├── docker-compose.yml            # Servicio FastAPI (:3004) + volumen ./data
├── docker-compose.ssl.yml        # Nginx SSL proxy en HOST_PORT=233
├── requirements.txt              # Dependencias pinadas (FastAPI, SQLAlchemy, httpx, etc.)
├── docker/
│   └── nginx/
│       └── default.conf.template # Proxy HTTPS + streaming SSE sin buffering (proxy_buffering off)
├── nginx/
│   └── certs/                    # fullchain.pem / key.pem (no versionados en Git)
├── scripts/
│   ├── setup-windows.ps1         # Crea .venv liviano, carpetas y .env en Windows (:233)
│   └── start-windows.ps1         # Arranca app.run_server con SSL nativo
├── app/
│   ├── main.py                   # Entrypoint FastAPI (API /v1, Admin API, UI /login /app /docs)
│   ├── run_server.py             # Arranque Uvicorn con auto-detección SSL en Windows
│   ├── config.py                 # Lectura mínima de .env + cifrado AES-256-GCM
│   ├── db/
│   │   ├── database.py           # Engine SQLAlchemy (SQLite WAL / PostgreSQL)
│   │   ├── models.py             # Modelos ORM (nodes, catalog, price_history, api_keys, usage, ledger, datasets)
│   │   └── seed.py               # Seed idempotente: admin bootstrap, nodo Ollama local y catálogo inicial
│   ├── auth/
│   │   ├── admin_auth.py         # Sesiones/JWT cookie HttpOnly para consola web
│   │   └── api_key_auth.py       # Validación Bearer ak_..., permisos, rate limit RPM y saldo/presupuesto
│   ├── services/
│   │   ├── ollama_client.py      # Cliente async streaming + tools + vision + embeddings + ps/tags/pull
│   │   ├── gpu_monitor.py        # Lectura segura de nvidia-smi (VRAM, temp, utilización)
│   │   ├── billing_service.py    # Versionado de precios, cálculo congelado y estados de cuenta
│   │   └── dataset_service.py    # Captura opt-in y exportación JSONL para fine-tuning
│   ├── api/
│   │   ├── openai_compat.py      # /v1/models, /v1/chat/completions, /v1/embeddings, /v1/me/usage
│   │   ├── health.py             # /api/health
│   │   └── admin_api.py          # CRUD modelos, precios históricos, keys, facturación, logs, nodos, playground
│   └── web/
│       ├── templates/            # Login, Consola Ariana LLM y Documentación API
│       └── static/               # CSS tema oscuro estilo OpenAI Platform + JS modular
└── tests/                        # Pytest: contabilidad histórica, auth keys, OpenAI streaming/tools, cuotas
```

---

## 8. Integración limpia en EVA (`eva`)

Sin tocar ni romper `OPENAI` ni `DEEPSEEK`:
1. **Migración en `integracions`:** registrar integración `ARIANA_LLM` (URL `https://sigcenter.ddns.net:233/v1` + token Bearer generado en Ariana LLM).
2. **Migración en `llm_models`:** registrar los modelos de `ARIANA_LLM` (`ariana-fast`, `ariana-pro`, `ariana-vision`, `ariana-embed`, `ariana-reason`) vinculados a esa integración.
3. **`OpenAIIntegrationResolver.php`:** habilitar `ARIANA_LLM` en `isSupportedChatIntegration()` (el resolver ya normaliza `/v1/chat/completions` y `/v1/embeddings` automáticamente).
4. **`AiAgentLlmRuntimeResolver.php`:** reconocer `ARIANA_LLM` tanto en `forAgent()` (chat principal) como en `forDocumentAgent()` (visión/OCR cuando el modelo sea `ariana-vision`) y en embeddings.
5. **En `/agentes`:** permitir elegir `ARIANA_LLM` y sus modelos exactamente igual que OpenAI o DeepSeek.
6. **Opcional en `ariana-vozlab`:** apuntar su LLM de texto a `ariana-llm` (`ariana-fast`) para llamadas 100% locales con costo **\$0** en tokens.

---

## 9. Plan de implementación paso a paso

- [x] **Fase 1 — Base del repo, BD contable y Gateway OpenAI-compatible (`ariana-llm`):** *(Completada y validada con `pytest`)*
  - Scaffold completo del repo, `.env.example`, Docker + Nginx SSL (`:233`, con `proxy_buffering off` para SSE) y scripts nativos Windows (`setup-windows.ps1` / `start-windows.ps1`).
  - Esquema SQLAlchemy (`SQLite WAL` listo para PostgreSQL) con tarifas versionadas inmutables (`model_price_history`) y snapshot congelado (`usage_logs`).
  - Seed automático de nodo Ollama local + catálogo inicial (`ariana-fast`, `ariana-pro`, `ariana-vision`, `ariana-embed`, `ariana-reason`, `ariana-coder`).
  - Endpoints `/api/health`, `/v1/models`, `/v1/chat/completions` (streaming + tools + visión), `/v1/embeddings` y `/v1/me/usage`.
  - Suite inicial de pruebas `pytest` (auth de tokens, límites RPM/presupuesto, inmutabilidad de precios al cambiar tarifas, formato OpenAI).

- [x] **Fase 2 — Consola Web Ariana LLM (`/login`, `/app`, `/docs`):** *(Completada y validada)*
  - Login limpio estilo OpenAI Platform con marca **Ariana LLM**.
  - Dashboard completo (KPIs por rango `24h/7d/14d/30d`, monitor GPU RTX + `ollama ps`, modelos recomendados a la derecha).
  - Gestión de **Modelos y Tarifas** (con equivalencias, cambio de precios versionado, historial de tarifas y control de Ollama `list`/`ps`/`pull`).
  - Gestión de **API Keys** (uno por demo/cliente, permisos por modelo, post-pago/pre-pago, pausar/revocar).
  - Vista de **Consumo y Facturación** ("cuánto consumí y cuánto debo", desglose por precio histórico, registro de pagos/recargas, export CSV).
  - **Logs**, **Playground interactivo** y **Documentación API** integrada con ejemplos copiables.

- [x] **Fase 3 — Integración en EVA (`ARIANA_LLM`) + Despliegue real en RTX 5070 Ti:** *(Completada y respondiendo en vivo desde EVA)*
  - [x] Desplegado `ariana-llm` en `DESKTOP-74SUS70` (`C:\servicios\ariana-llm`, puerto `:233` SSL → `https://sigcenter.ddns.net:233`) con Ollama `1/1 online` y los 6 modelos descargados (`qwen3:8b`, `qwen2.5:14b`, `qwen2.5vl:7b`, `bge-m3`, `deepseek-r1:14b`, `qwen2.5-coder:14b`).
  - [x] Persistencia en segundo plano en Windows vía Task Scheduler (`ArianaLLMServer` + `ArianaOllamaServe` con `OLLAMA_MAX_LOADED_MODELS=2`, `OLLAMA_NUM_PARALLEL=2`, `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_KV_CACHE_TYPE=q8_0`) y optimización `think: false` en Qwen3 para chat rápido (`ef2de13`, `c62519c`).
  - [x] Fix visual de detección de tags `:latest` (`bge-m3:latest`) en el panel de modelos.
  - [x] Integración completa del proveedor `ARIANA_LLM` en `eva` (`2026_12_17_000001_insert_ariana_llm_integration_and_models.php`, `OpenAIIntegrationResolver`, `AiAgentLlmRuntimeResolver`, `AiAgentConfigurationService`, `AiAgentEmbeddingService`, `AiTokenUsageService` con saldo en vivo `/v1/me/usage`, `IntegracionesCuentasComponent`, fix anti-repetición de saludo en `AiAgentWorkspaceChatService` y `ArianaLlmIntegrationTest` `3 passed, 27 assertions`).
  - [x] Token `ak_live_...` creado en consola `:233`, conectado en EVA (`arianaoficial.sigcrm.pro`) y primer agente real (`ariana ia`) respondiendo desde la RTX 5070 Ti con embeddings y consumo registrado en SQLite (`128.7 tok/s`, 100% GPU).

- [ ] **Fase 4 — Validaciones avanzadas + Escalabilidad Multi-Nodo, ML y Audio API (Evolución):**
  - [ ] **Pruebas funcionales adicionales en EVA:** validar tool calling completo (agendar citas / procesos con `ariana-pro`), prueba de lectura de comprobante/factura con `ariana-vision`, y prueba comercial de cambio de tarifa `v1 → v2` en **Consumo y Facturación** + export CSV.
  - [ ] **VozLab + Ariana LLM ($0 total):** probar un agente de llamadas con `ARIANA_VOZLAB` + `ARIANA_LLM` (`ariana-fast`) para llamadas 100% locales sin costo de tokens.
  - [ ] **Multi-Nodo GPU:** registrar futuros servidores GPU (`RTX 5090` / Linux `vLLM`) desde **Nodos GPU** para alojar `ariana-ultra` (32B) y `ariana-max` (70B+) sin downtime.
  - [ ] **Machine Learning / Modelos Propios:** activar captura `opt-in` en tokens de prueba, curar ejemplos en **Entrenamiento & ML**, exportar JSONL para QLoRA (Unsloth) e importar modelos verticales propios (`ariana-salud-v1`, `ariana-ventas-v1`).
  - [ ] **Audio API unificada:** exponer `/v1/audio/transcriptions` en `ariana-llm` enrutado internamente al Faster-Whisper de `ariana-vozlab` (unificando facturación sin duplicar VRAM).

---

## 10. Estado actual / Handoff

### 10.1 Repositorios y commits actuales (`origin/main`)
1. **`ariana-llm`** (`https://github.com/johntellojohn/ariana-llm.git`, rama `main`, commit **`ef2de13`**):
   - Core FastAPI OpenAI-compatible, tarifas versionadas inmutables (`model_price_history` + `usage_logs`), consola web marca Ariana LLM (`/login`, `/app`, `/docs`), Docker + Nginx SSL `:233`, Windows nativo SSL `:233`, autostart Task Scheduler (`ArianaLLMServer` + `ArianaOllamaServe`), tuning VRAM (`OLLAMA_MAX_LOADED_MODELS=2`, `think: false` en Qwen3) y `8 passed` en `pytest`.
   - **Servidor activo:** Windows `DESKTOP-74SUS70` (`192.168.100.33`, **RTX 5070 Ti 16 GB VRAM**, 2.17 TB libres) en `C:\servicios\ariana-llm` → `https://sigcenter.ddns.net:233`.
   - **Modelos instalados en Ollama (`0.40.21`):** `qwen3:8b` (`ariana-fast`), `qwen2.5:14b` (`ariana-pro`), `qwen2.5vl:7b` (`ariana-vision`), `bge-m3` (`ariana-embed`), `deepseek-r1:14b` (`ariana-reason`), `qwen2.5-coder:14b` (`ariana-coder`).
2. **`eva`** (rama `main`, commit **`d5c3fe51a`**):
   - Integración `ARIANA_LLM` + migración `2026_12_17_000001` + resolvers + tarjeta en `/integraciones-cuentas` + selector en `/agentes` + consulta de saldo en vivo `/v1/me/usage` + fix anti-bucle de saludo (`ArianaLlmIntegrationTest`: `3 passed, 27 assertions`; `CentroCallsComponentTest`: `12 passed`).

### 10.2 Comandos útiles de operación en `DESKTOP-74SUS70`
- **Ver logs del servidor:** `powershell -Command "Get-Content C:\servicios\ariana-llm\logs\server.log -Tail 30"`
- **Ver logs de Ollama:** `powershell -Command "Get-Content C:\servicios\ariana-llm\logs\ollama.log -Tail 30"`
- **Ver modelos cargados en VRAM:** `ollama ps` y `nvidia-smi`
- **Actualizar código y reiniciar limpio:**
  ```powershell
  cd C:\servicios\ariana-llm
  git pull origin main
  powershell -ExecutionPolicy Bypass -File .\scripts\install-autostart-windows.ps1 -AlsoOllama
  ```
