"""End-to-end automated tests for Ariana LLM gateway, historical pricing, billing, streaming, tools, and datasets."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.services.ollama_client import (
    ChatCompletionResult,
    _convert_openai_messages_to_ollama,
)


def _mock_chat(content: str = "Hola desde Ariana LLM", prompt_tokens: int = 1000, completion_tokens: int = 500, tool_calls=None):
    async def _fake_run_chat(node, model, body, request_id):
        msg = {"role": "assistant", "content": content if not tool_calls else None}
        if tool_calls:
            msg["tool_calls"] = tool_calls
        return ChatCompletionResult(
            response_payload={
                "id": f"chatcmpl-{request_id}",
                "object": "chat.completion",
                "created": 1700000000,
                "model": model.alias,
                "choices": [{"index": 0, "message": msg, "finish_reason": "tool_calls" if tool_calls else "stop"}],
                "usage": {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": prompt_tokens + completion_tokens,
                },
            },
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            ttft_ms=120,
            total_ms=340,
        )

    return _fake_run_chat


def _mock_stream(chunks=("Hola ", "mundo"), prompt_tokens: int = 2000, completion_tokens: int = 1000):
    async def _fake_stream(node, model, body, request_id, metrics_out):
        for idx, text in enumerate(chunks):
            payload = {
                "id": f"chatcmpl-{request_id}",
                "object": "chat.completion.chunk",
                "created": 1700000000,
                "model": model.alias,
                "choices": [{"index": 0, "delta": {"role": "assistant", "content": text} if idx == 0 else {"content": text}, "finish_reason": None}],
            }
            yield f"data: {json.dumps(payload)}\n\n"
        final = {
            "id": f"chatcmpl-{request_id}",
            "object": "chat.completion.chunk",
            "created": 1700000000,
            "model": model.alias,
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
        }
        yield f"data: {json.dumps(final)}\n\n"
        yield "data: [DONE]\n\n"
        metrics_out.update(
            {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "ttft_ms": 95,
                "total_ms": 250,
                "assistant_text": "".join(chunks),
                "tool_calls": [],
            }
        )

    return _fake_stream


def test_web_pages_and_public_catalog(client: TestClient):
    r_root = client.get("/", follow_redirects=False)
    assert r_root.status_code == 302
    assert r_root.headers["location"] == "/login"

    r_login = client.get("/login")
    assert r_login.status_code == 200
    assert "Ariana LLM" in r_login.text

    r_docs = client.get("/docs")
    assert r_docs.status_code == 200
    assert "Documentación oficial" in r_docs.text

    r_pub = client.get("/api/public/catalog")
    assert r_pub.status_code == 200
    aliases = [m["alias"] for m in r_pub.json()["models"]]
    assert "ariana-fast" in aliases
    assert "ariana-pro" in aliases
    assert "ariana-vision" in aliases
    assert "ariana-embed" in aliases
    # ariana-coder is internal-only by default
    assert "ariana-coder" not in aliases


def test_admin_auth_and_password_change(admin_client: TestClient):
    me = admin_client.get("/api/admin/auth/me")
    assert me.status_code == 200
    assert me.json()["user"]["username"] == "admin"

    console = admin_client.get("/app")
    assert console.status_code == 200
    assert "ARIANA LLM" in console.text

    ch = admin_client.post(
        "/api/admin/auth/password",
        json={"current_password": "SecretPass123!", "new_password": "NewStrongPassword99!"},
    )
    assert ch.status_code == 200

    admin_client.post("/api/admin/auth/logout")
    bad = admin_client.post("/api/admin/auth/login", json={"identifier": "admin", "password": "SecretPass123!"})
    assert bad.status_code == 401
    good = admin_client.post("/api/admin/auth/login", json={"identifier": "admin", "password": "NewStrongPassword99!"})
    assert good.status_code == 200


def test_immutable_historical_pricing_and_billing_statement(admin_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    import app.api.openai_compat as compat_mod

    monkeypatch.setattr(compat_mod, "run_chat_completion", _mock_chat(prompt_tokens=1_000_000, completion_tokens=500_000))

    # Create a postpaid API key for a demo client
    key_res = admin_client.post(
        "/api/admin/keys",
        json={
            "name": "Demo Clínica Norte",
            "owner_label": "Clínica Norte",
            "environment": "demo",
            "billing_mode": "postpaid",
            "allowed_models": ["*"],
            "rpm_limit": 100,
        },
    )
    assert key_res.status_code == 201
    raw_key = key_res.json()["api_key"]
    key_id = key_res.json()["id"]
    assert raw_key.startswith("ak_demo_")

    # Find ariana-pro model id (initial v1 price: $0.18 in / $0.54 out per 1M)
    models = admin_client.get("/api/admin/models").json()["models"]
    pro = next(m for m in models if m["alias"] == "ariana-pro")
    pro_id = pro["id"]

    # Request 1 under tariff v1:
    # 1M input * $0.18 + 0.5M output * $0.54 = $0.18 + $0.27 = $0.45
    r1 = admin_client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={"model": "ariana-pro", "messages": [{"role": "user", "content": "Hola v1"}]},
    )
    assert r1.status_code == 200
    assert r1.headers["X-Ariana-Price-Version"] == "1"
    assert Decimal(r1.headers["X-Ariana-Cost-USD"]) == Decimal("0.45000000")

    # Change price of ariana-pro to v2: $0.50 in / $1.50 out per 1M
    p_upd = admin_client.post(
        f"/api/admin/models/{pro_id}/price",
        json={"input_price_per_1m": 0.50, "output_price_per_1m": 1.50, "change_note": "Subida Q1"},
    )
    assert p_upd.status_code == 200
    assert p_upd.json()["new_version"] == 2

    # Verify price history has v1 closed and v2 active
    hist = admin_client.get(f"/api/admin/models/{pro_id}/price-history").json()["history"]
    assert len(hist) == 2
    assert hist[0]["version"] == 2 and hist[0]["effective_to"] is None
    assert hist[1]["version"] == 1 and hist[1]["effective_to"] is not None

    # Request 2 under tariff v2:
    # 1M input * $0.50 + 0.5M output * $1.50 = $0.50 + $0.75 = $1.25
    r2 = admin_client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={"model": "ariana-pro", "messages": [{"role": "user", "content": "Hola v2"}]},
    )
    assert r2.status_code == 200
    assert r2.headers["X-Ariana-Price-Version"] == "2"
    assert Decimal(r2.headers["X-Ariana-Cost-USD"]) == Decimal("1.25000000")

    # Verify /v1/me/usage shows BOTH historical tariff rows untouched (total = $1.70)
    usage = admin_client.get("/v1/me/usage", headers={"Authorization": f"Bearer {raw_key}"}).json()
    assert pytest.approx(usage["lifetime"]["total_consumed_usd"], abs=1e-6) == 1.70
    assert pytest.approx(usage["lifetime"]["amount_due_usd"], abs=1e-6) == 1.70
    assert len(usage["tariff_breakdown"]) == 2
    costs = sorted(round(row["cost_usd"], 4) for row in usage["tariff_breakdown"])
    assert costs == [0.45, 1.25]

    # Record a $1.00 payment -> remaining amount due should be $0.70
    pay = admin_client.post(
        "/api/admin/billing/ledger",
        json={
            "api_key_id": key_id,
            "entry_type": "payment_received",
            "amount_usd": 1.00,
            "reference": "TRANSF-001",
            "note": "Abono parcial",
        },
    )
    assert pay.status_code == 201

    stmt = admin_client.get(f"/api/admin/billing/statement?api_key_id={key_id}").json()["statement"]
    assert pytest.approx(stmt["lifetime"]["total_payments_usd"], abs=1e-6) == 1.00
    assert pytest.approx(stmt["lifetime"]["amount_due_usd"], abs=1e-6) == 0.70

    # Export CSV works and includes frozen historical rates
    csv_res = admin_client.get(f"/api/admin/billing/export.csv?api_key_id={key_id}")
    assert csv_res.status_code == 200
    assert "0.180000" in csv_res.text
    assert "0.500000" in csv_res.text


def test_prepaid_credit_deduction_and_quota_block(admin_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    import app.api.openai_compat as compat_mod

    monkeypatch.setattr(compat_mod, "run_chat_completion", _mock_chat(prompt_tokens=1_000_000, completion_tokens=0))

    # Create prepaid key with $0.10 credit; ariana-pro costs $0.18 per 1M input
    key_res = admin_client.post(
        "/api/admin/keys",
        json={
            "name": "Cliente Prepago",
            "owner_label": "Acme",
            "environment": "prod",
            "billing_mode": "prepaid",
            "initial_credit_usd": 0.10,
            "allowed_models": ["ariana-pro"],
        },
    )
    raw_key = key_res.json()["api_key"]
    key_id = key_res.json()["id"]

    # Disallowed model -> 403
    r_forbid = admin_client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={"model": "ariana-fast", "messages": [{"role": "user", "content": "Hi"}]},
    )
    assert r_forbid.status_code == 403

    # First call succeeds ($0.10 - $0.18 = -$0.08)
    r_ok = admin_client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={"model": "ariana-pro", "messages": [{"role": "user", "content": "Hi"}]},
    )
    assert r_ok.status_code == 200

    # Second call blocked with HTTP 402 because balance <= 0
    r_blocked = admin_client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={"model": "ariana-pro", "messages": [{"role": "user", "content": "Hi again"}]},
    )
    assert r_blocked.status_code == 402

    # Top up $5.00 -> unblocks key
    topup = admin_client.post(
        "/api/admin/billing/ledger",
        json={"api_key_id": key_id, "entry_type": "credit_topup", "amount_usd": 5.00, "note": "Recarga"},
    )
    assert topup.status_code == 201
    r_unblocked = admin_client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={"model": "ariana-pro", "messages": [{"role": "user", "content": "Back!"}]},
    )
    assert r_unblocked.status_code == 200


def test_streaming_tool_calling_embeddings_and_dataset_export(admin_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    import app.api.openai_compat as compat_mod

    monkeypatch.setattr(compat_mod, "stream_chat_completion", _mock_stream(chunks=("Hola ", "EVA"), prompt_tokens=500, completion_tokens=200))

    async def _fake_embed(node, model, inputs):
        return (
            {
                "object": "list",
                "data": [{"object": "embedding", "index": i, "embedding": [0.1, 0.2, 0.3]} for i, _ in enumerate(inputs)],
                "model": model.alias,
                "usage": {"prompt_tokens": 42, "total_tokens": 42},
            },
            42,
            35,
        )

    monkeypatch.setattr(compat_mod, "run_embeddings", _fake_embed)

    key_res = admin_client.post(
        "/api/admin/keys",
        json={
            "name": "EVA Opt-In",
            "owner_label": "salud",
            "environment": "prod",
            "billing_mode": "postpaid",
            "capture_dataset_opt_in": True,
        },
    )
    raw_key = key_res.json()["api_key"]

    # /v1/models
    mlist = admin_client.get("/v1/models", headers={"Authorization": f"Bearer {raw_key}"})
    assert mlist.status_code == 200
    assert any(m["id"] == "ariana-pro" for m in mlist.json()["data"])

    # Streaming SSE chat completion
    r_stream = admin_client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={"model": "ariana-fast", "stream": True, "messages": [{"role": "user", "content": "Di hola"}]},
    )
    assert r_stream.status_code == 200
    assert "text/event-stream" in r_stream.headers["content-type"]
    assert "Hola " in r_stream.text
    assert "[DONE]" in r_stream.text

    # Embeddings
    r_emb = admin_client.post(
        "/v1/embeddings",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={"model": "ariana-embed", "input": ["texto medico"]},
    )
    assert r_emb.status_code == 200
    assert len(r_emb.json()["data"]) == 1

    # Opt-in ML dataset captured & exportable as JSONL
    ds = admin_client.get("/api/admin/datasets").json()["samples"]
    assert len(ds) == 1
    sample_id = ds[0]["id"]
    admin_client.patch(f"/api/admin/datasets/{sample_id}", json={"quality_rating": "approved", "vertical_tag": "salud"})

    jsonl = admin_client.get("/api/admin/datasets/export.jsonl?only_approved=true")
    assert jsonl.status_code == 200
    row = json.loads(jsonl.text.strip().splitlines()[0])
    assert row["messages"][-1]["role"] == "assistant"
    assert row["messages"][-1]["content"] == "Hola EVA"


def test_multimodal_vision_message_conversion():
    converted = _convert_openai_messages_to_ollama(
        [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Lee el monto de esta factura"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}},
                ],
            }
        ]
    )
    assert converted[0]["content"] == "Lee el monto de esta factura"
    assert converted[0]["images"] == ["iVBORw0KGgo="]


def test_rpm_rate_limiting_and_key_pause(admin_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    import app.api.openai_compat as compat_mod

    monkeypatch.setattr(compat_mod, "run_chat_completion", _mock_chat(prompt_tokens=10, completion_tokens=10))
    key_res = admin_client.post(
        "/api/admin/keys",
        json={"name": "Rate Limited", "owner_label": "Test", "rpm_limit": 2},
    )
    raw_key = key_res.json()["api_key"]
    key_id = key_res.json()["id"]

    for _ in range(2):
        r = admin_client.get("/v1/models", headers={"Authorization": f"Bearer {raw_key}"})
        assert r.status_code == 200

    # 3rd request within 60s -> 429
    r3 = admin_client.get("/v1/models", headers={"Authorization": f"Bearer {raw_key}"})
    assert r3.status_code == 429

    # Pausing key -> 403
    admin_client.delete(f"/api/admin/keys/{key_id}")
    r_paused = admin_client.get("/v1/models", headers={"Authorization": f"Bearer {raw_key}"})
    assert r_paused.status_code == 403


def test_dashboard_nodes_custom_model_and_playground(admin_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    import app.api.admin_api as admin_mod

    monkeypatch.setattr(admin_mod, "run_chat_completion", _mock_chat(content="Respuesta Playground", prompt_tokens=100, completion_tokens=50))

    # Dashboard loads cleanly
    dash = admin_client.get("/api/admin/dashboard?days=7")
    assert dash.status_code == 200
    assert "kpis" in dash.json()
    assert len(dash.json()["recommended_models"]) >= 5

    # Add a second future GPU node (vLLM) and bind a new custom model to it
    n_res = admin_client.post(
        "/api/admin/nodes",
        json={
            "name": "rtx-5090-node2",
            "engine": "vllm",
            "base_url": "http://192.168.100.40:8000",
            "gpu_label": "NVIDIA RTX 5090",
            "vram_gb": 32,
        },
    )
    assert n_res.status_code == 201
    node2_id = n_res.json()["id"]

    m_res = admin_client.post(
        "/api/admin/models",
        json={
            "alias": "ariana-ultra",
            "display_name": "Ariana Ultra",
            "tier": "ultra",
            "tier_label": "Nivel 3 — Alto Razonamiento",
            "reference_equivalent": "Ref. cercano a GPT-4o",
            "node_id": node2_id,
            "backend_model": "qwen3:32b",
            "input_price_per_1m": 0.40,
            "output_price_per_1m": 1.20,
        },
    )
    assert m_res.status_code == 201
    assert m_res.json()["alias"] == "ariana-ultra"

    # Playground executes and returns estimated cost
    pg = admin_client.post(
        "/api/admin/playground/chat",
        json={
            "model": "ariana-ultra",
            "system_prompt": "Responde breve",
            "messages": [{"role": "user", "content": "Hola"}],
        },
    )
    assert pg.status_code == 200
    assert pg.json()["response"]["choices"][0]["message"]["content"] == "Respuesta Playground"
    assert pg.json()["metrics"]["price_version"] == 1


def test_permanent_delete_unused_key_and_reject_used_key(admin_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    import app.api.openai_compat as compat_mod

    monkeypatch.setattr(compat_mod, "run_chat_completion", _mock_chat(prompt_tokens=100, completion_tokens=50))

    # 1. Unused key -> can_delete=True -> permanent delete succeeds
    k_unused = admin_client.post(
        "/api/admin/keys",
        json={"name": "Token Erroneo", "owner_label": "Demo", "billing_mode": "postpaid"},
    ).json()
    keys = admin_client.get("/api/admin/keys").json()["keys"]
    unused_item = next(x for x in keys if x["id"] == k_unused["id"])
    assert unused_item["can_delete"] is True

    del_res = admin_client.delete(f"/api/admin/keys/{k_unused['id']}?permanent=true")
    assert del_res.status_code == 200
    assert del_res.json()["deleted"] is True

    keys_after = admin_client.get("/api/admin/keys").json()["keys"]
    assert all(x["id"] != k_unused["id"] for x in keys_after)

    # 2. Key with usage -> can_delete=False -> 409 Conflict
    k_used = admin_client.post(
        "/api/admin/keys",
        json={"name": "Token Con Uso", "owner_label": "Prod", "billing_mode": "postpaid"},
    ).json()
    r = admin_client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {k_used['api_key']}"},
        json={"model": "ariana-pro", "messages": [{"role": "user", "content": "Hola"}]},
    )
    assert r.status_code == 200

    keys_now = admin_client.get("/api/admin/keys").json()["keys"]
    used_item = next(x for x in keys_now if x["id"] == k_used["id"])
    assert used_item["can_delete"] is False

    del_used = admin_client.delete(f"/api/admin/keys/{k_used['id']}?permanent=true")
    assert del_used.status_code == 409

    # 3. Key with initial prepaid credit -> can_delete=False -> 409 Conflict
    k_pre = admin_client.post(
        "/api/admin/keys",
        json={"name": "Token Prepago", "owner_label": "Cli", "billing_mode": "prepaid", "initial_credit_usd": 5.0},
    ).json()
    del_pre = admin_client.delete(f"/api/admin/keys/{k_pre['id']}?permanent=true")
    assert del_pre.status_code == 409


def test_dashboard_filter_by_token_logs_pagination_and_billing_range(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    import app.api.openai_compat as compat_mod

    k1 = admin_client.post("/api/admin/keys", json={"name": "Cliente A", "owner_label": "Org A"}).json()
    k2 = admin_client.post("/api/admin/keys", json={"name": "Cliente B", "owner_label": "Org B"}).json()

    monkeypatch.setattr(compat_mod, "run_chat_completion", _mock_chat(prompt_tokens=1000, completion_tokens=500))
    for _ in range(4):
        res = admin_client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {k1['api_key']}"},
            json={"model": "ariana-pro", "messages": [{"role": "user", "content": "A"}]},
        )
        assert res.status_code == 200

    monkeypatch.setattr(compat_mod, "run_chat_completion", _mock_chat(prompt_tokens=200, completion_tokens=100))
    for _ in range(3):
        res = admin_client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {k2['api_key']}"},
            json={"model": "ariana-fast", "messages": [{"role": "user", "content": "B"}]},
        )
        assert res.status_code == 200

    # Dashboard global vs per-token filter
    dash_all = admin_client.get("/api/admin/dashboard?days=7").json()
    assert dash_all["selected_key"] is None
    assert dash_all["kpis"]["total_requests"] == 7
    assert dash_all["kpis"]["total_tokens"] == 4 * 1500 + 3 * 300
    assert len(dash_all["keys_options"]) >= 2

    dash_k1 = admin_client.get(f"/api/admin/dashboard?days=7&api_key_id={k1['id']}").json()
    assert dash_k1["selected_key"]["id"] == k1["id"]
    assert dash_k1["kpis"]["total_requests"] == 4
    assert dash_k1["kpis"]["total_tokens"] == 4 * 1500

    assert admin_client.get("/api/admin/dashboard?days=7&api_key_id=999999").status_code == 404

    # Logs pagination & filters
    p1 = admin_client.get("/api/admin/logs?page=1&page_size=3").json()
    assert len(p1["logs"]) == 3
    assert p1["pagination"]["total"] == 7
    assert p1["pagination"]["total_pages"] == 3
    assert p1["pagination"]["has_prev"] is False
    assert p1["pagination"]["has_next"] is True

    p3 = admin_client.get("/api/admin/logs?page=3&page_size=3").json()
    assert len(p3["logs"]) == 1
    assert p3["pagination"]["has_prev"] is True
    assert p3["pagination"]["has_next"] is False

    p_k2 = admin_client.get(f"/api/admin/logs?page=1&page_size=25&api_key_id={k2['id']}&model_alias=ariana-fast").json()
    assert p_k2["pagination"]["total"] == 3
    assert all(row["api_key_id"] == k2["id"] for row in p_k2["logs"])

    # Billing applied_range (all-time & explicit range with timezone offset)
    stmt_all = admin_client.get("/api/admin/billing/statement?tz_offset_min=300").json()
    assert stmt_all["applied_range"]["is_all_time"] is True
    assert len(stmt_all["applied_range"]["start_date"]) == 10
    assert len(stmt_all["applied_range"]["end_date"]) == 10

    stmt_range = admin_client.get(
        f"/api/admin/billing/statement?api_key_id={k1['id']}&start_date=2026-01-01&end_date=2026-12-31&tz_offset_min=300"
    ).json()
    assert stmt_range["applied_range"] == {
        "start_date": "2026-01-01",
        "end_date": "2026-12-31",
        "is_all_time": False,
    }
