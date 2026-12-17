# Ariana LLM (`ariana-llm`)

Plataforma propia **Proveedor LLM Marca Blanca** (100% compatible con la API de OpenAI) construida en Python FastAPI sobre **Ollama / vLLM** con:

- **API OpenAI-compatible** (`/v1/models`, `/v1/chat/completions` con streaming SSE, tool calling y visión/OCR, `/v1/embeddings` y `/v1/me/usage`).
- **Consola web estilo OpenAI Platform** con marca **Ariana LLM** (`/login`, `/app`, `/docs`).
- **Tarifas versionadas inmutables (`model_price_history`) + costo congelado por petición (`usage_logs`)**: cambiar el precio de un modelo jamás altera consumos ni deudas pasadas.
- **Un token independiente por demo, cliente o proyecto** con modos **Post-pago** (*cuánto consumí y cuánto debo*) y **Pre-pago** (*balance de créditos USD*), límites RPM y control de modelos permitidos.
- **Arquitectura multi-nodo GPU** y captura `opt-in` de muestras con exportación **JSONL** para futuro fine-tuning (QLoRA / Unsloth).
- **Doble despliegue listo para producción en puerto SSL `:233`**: Windows nativo (RTX 5070 Ti + Ollama) y Docker + Nginx SSL.

Consulta el diseño completo y roadmap en [ARCHITECTURE_AND_PLAN.md](./ARCHITECTURE_AND_PLAN.md).

---

## Instalación rápida en Windows (PC RTX + Ollama)

1. Clona el repositorio en tu servidor Windows (ej. `C:\servicios\ariana-llm`):
   ```powershell
   git clone https://github.com/johntellojohn/ariana-llm.git C:\servicios\ariana-llm
   cd C:\servicios\ariana-llm
   ```
2. Ejecuta el instalador nativo (crea `.venv` liviano sin CUDA en Python y genera `.env` en puerto `233`):
   ```powershell
   .\scripts\setup-windows.ps1 -Port 233
   ```
3. Edita `.env` y cambia `ADMIN_BOOTSTRAP_PASSWORD` (y verifica `PUBLIC_BASE_URL`).
4. Copia tus certificados SSL (`fullchain.pem` y `key.pem`) dentro de `.\nginx\certs\` (puedes reutilizar los mismos de `ariana-vozlab`).
5. Inicia el servidor:
   ```powershell
   .\scripts\start-windows.ps1
   ```
6. Abre `https://TU_DOMINIO:233/login` e inicia sesión.

---

## Instalación rápida con Docker + Nginx SSL (`:233`)

```bash
cp .env.example .env
# Edita .env (ADMIN_BOOTSTRAP_PASSWORD y OLLAMA_BASE_URL)
# Coloca fullchain.pem y key.pem en ./nginx/certs/
docker compose -f docker-compose.yml -f docker-compose.ssl.yml up -d --build
```

---

## Descargar modelos recomendados en Ollama (RTX 5070 Ti 16 GB)

```powershell
ollama pull qwen3:8b        # ariana-fast (~5 GB VRAM)
ollama pull qwen2.5:14b     # ariana-pro (~9 GB VRAM)
ollama pull qwen2.5vl:7b    # ariana-vision (~6 GB VRAM, bajo demanda)
ollama pull bge-m3          # ariana-embed (~1.2 GB VRAM)
```

---

## Pruebas automatizadas

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```
