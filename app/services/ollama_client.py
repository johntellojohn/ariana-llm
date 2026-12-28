"""Async inference client supporting Ollama native API (with keep_alive/vision/tools) and OpenAI-compatible nodes (vLLM)."""

from __future__ import annotations

import base64
import json
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import decrypt_secret
from app.db.models import InferenceNode, ModelCatalog


@dataclass
class ChatCompletionResult:
    response_payload: dict[str, Any]
    prompt_tokens: int
    completion_tokens: int
    ttft_ms: int | None
    total_ms: int


def _estimate_tokens_from_text(text: str) -> int:
    if not text:
        return 0
    return max(1, len(text) // 4)


def _node_headers(node: InferenceNode) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    token = decrypt_secret(node.auth_token_enc)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _convert_openai_messages_to_ollama(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert OpenAI chat messages (including multimodal image_url & tool_calls) into Ollama /api/chat format."""
    converted: list[dict[str, Any]] = []
    for msg in messages:
        role = msg.get("role", "user")
        content = msg.get("content")
        out: dict[str, Any] = {"role": role}
        images: list[str] = []

        if isinstance(content, list):
            text_parts: list[str] = []
            for part in content:
                if not isinstance(part, dict):
                    continue
                ptype = part.get("type")
                if ptype == "text":
                    text_parts.append(str(part.get("text", "")))
                elif ptype == "image_url":
                    img_obj = part.get("image_url") or {}
                    url = img_obj.get("url", "") if isinstance(img_obj, dict) else str(img_obj)
                    if url.startswith("data:") and "," in url:
                        images.append(url.split(",", 1)[1].strip())
                    elif url:
                        images.append(url)
            out["content"] = "\n".join(text_parts)
        elif content is None:
            out["content"] = ""
        else:
            out["content"] = str(content)

        if images:
            out["images"] = images

        if "tool_calls" in msg and isinstance(msg["tool_calls"], list):
            ollama_calls = []
            for tc in msg["tool_calls"]:
                fn = tc.get("function") or {}
                args = fn.get("arguments", {})
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except Exception:
                        args = {"raw": args}
                ollama_calls.append({"function": {"name": fn.get("name", ""), "arguments": args}})
            if ollama_calls:
                out["tool_calls"] = ollama_calls

        if role == "tool" and msg.get("name"):
            out["tool_name"] = msg["name"]

        converted.append(out)
    return converted


def _format_ollama_tool_calls(ollama_calls: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
    if not ollama_calls:
        return None
    formatted = []
    for idx, tc in enumerate(ollama_calls):
        fn = tc.get("function") or {}
        args = fn.get("arguments", {})
        if not isinstance(args, str):
            args = json.dumps(args, ensure_ascii=False)
        formatted.append(
            {
                "id": f"call_{uuid.uuid4().hex[:16]}_{idx}",
                "type": "function",
                "function": {
                    "name": fn.get("name", ""),
                    "arguments": args,
                },
            }
        )
    return formatted


def _build_ollama_chat_payload(model: ModelCatalog, body: dict[str, Any], stream: bool) -> dict[str, Any]:
    options: dict[str, Any] = {
        "num_ctx": int(model.context_window or 16384),
        "temperature": float(
            body["temperature"] if body.get("temperature") is not None else model.default_temperature
        ),
    }
    if body.get("top_p") is not None:
        options["top_p"] = float(body["top_p"])
    if body.get("max_tokens") is not None:
        options["num_predict"] = int(body["max_tokens"])
    elif body.get("max_completion_tokens") is not None:
        options["num_predict"] = int(body["max_completion_tokens"])
    if body.get("stop"):
        options["stop"] = body["stop"] if isinstance(body["stop"], list) else [body["stop"]]
    if body.get("seed") is not None:
        options["seed"] = int(body["seed"])

    payload: dict[str, Any] = {
        "model": model.backend_model,
        "messages": _convert_openai_messages_to_ollama(body.get("messages") or []),
        "stream": stream,
        "keep_alive": model.keep_alive or "10m",
        "options": options,
    }

    # Handle Qwen3 thinking behavior per variant:
    # - qwen3:8b (chat): disable thinking so responses stay <1s
    # - qwen3-vl:8b-instruct: non-thinking direct OCR/vision
    # - qwen3-vl:8b (thinking): always thinks before content; ensure >=4096 num_predict so content is never truncated empty
    backend_lower = (model.backend_model or "").lower()
    if "qwen3" in backend_lower:
        options.setdefault("repeat_penalty", 1.05)
        is_qwen3_vl = "vl" in backend_lower
        is_instruct = "instruct" in backend_lower
        if is_qwen3_vl and not is_instruct:
            if "num_predict" in options and int(options["num_predict"]) < 4096:
                options["num_predict"] = 4096
        elif model.tier != "reason" and not is_instruct:
            payload["think"] = False

    if body.get("tools"):
        payload["tools"] = body["tools"]

    resp_fmt = body.get("response_format")
    if isinstance(resp_fmt, dict):
        rtype = resp_fmt.get("type")
        if rtype == "json_object":
            payload["format"] = "json"
        elif rtype == "json_schema" and isinstance(resp_fmt.get("json_schema"), dict):
            schema = resp_fmt["json_schema"].get("schema")
            payload["format"] = schema if schema else "json"

    return payload


_SHARED_CLIENT: httpx.AsyncClient | None = None


def _get_http_client() -> httpx.AsyncClient:
    global _SHARED_CLIENT
    if _SHARED_CLIENT is None or _SHARED_CLIENT.is_closed:
        _SHARED_CLIENT = httpx.AsyncClient(
            timeout=httpx.Timeout(300.0, connect=15.0, write=30.0, pool=15.0),
            limits=httpx.Limits(max_connections=40, max_keepalive_connections=20, keepalive_expiry=60.0),
        )
    return _SHARED_CLIENT


async def _fetch_remote_images_if_needed(messages: list[dict[str, Any]]) -> None:
    """Resolve HTTP(S) image_url entries into base64 for Ollama compatibility (no-op when no images)."""
    has_remote = any(
        isinstance(img, str) and (img.startswith("http://") or img.startswith("https://"))
        for msg in messages
        for img in (msg.get("images") or [])
    )
    if not has_remote:
        return
    client = _get_http_client()
    for msg in messages:
        imgs = msg.get("images")
        if not imgs:
            continue
        resolved: list[str] = []
        for img in imgs:
            if isinstance(img, str) and (img.startswith("http://") or img.startswith("https://")):
                r = await client.get(img, timeout=20.0)
                r.raise_for_status()
                resolved.append(base64.b64encode(r.content).decode("ascii"))
            else:
                resolved.append(img)
        msg["images"] = resolved


async def run_chat_completion(
    node: InferenceNode,
    model: ModelCatalog,
    body: dict[str, Any],
    request_id: str,
) -> ChatCompletionResult:
    started = time.perf_counter()
    base = node.base_url.rstrip("/")
    client = _get_http_client()

    if node.engine == "ollama":
        payload = _build_ollama_chat_payload(model, body, stream=False)
        await _fetch_remote_images_if_needed(payload["messages"])
        resp = await client.post(f"{base}/api/chat", json=payload, headers=_node_headers(node))
        resp.raise_for_status()
        data = resp.json()

        total_ms = int((time.perf_counter() - started) * 1000)
        msg = data.get("message") or {}
        content = (msg.get("content") or "").strip()
        if not content and msg.get("thinking"):
            content = str(msg.get("thinking")).strip()
        tool_calls = _format_ollama_tool_calls(msg.get("tool_calls"))
        prompt_tokens = int(data.get("prompt_eval_count") or _estimate_tokens_from_text(json.dumps(body.get("messages", []))))
        completion_tokens = int(data.get("eval_count") or _estimate_tokens_from_text(content))
        finish_reason = "tool_calls" if tool_calls else (data.get("done_reason") or "stop")

        assistant_msg: dict[str, Any] = {"role": "assistant", "content": content if content or not tool_calls else None}
        if tool_calls:
            assistant_msg["tool_calls"] = tool_calls

        openai_resp = {
            "id": f"chatcmpl-{request_id}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model.alias,
            "choices": [
                {
                    "index": 0,
                    "message": assistant_msg,
                    "finish_reason": finish_reason,
                }
            ],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
        }
        return ChatCompletionResult(
            response_payload=openai_resp,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            ttft_ms=total_ms,
            total_ms=total_ms,
        )

    # vLLM / OpenAI-compatible remote node
    proxy_body = dict(body)
    proxy_body["model"] = model.backend_model
    proxy_body["stream"] = False
    url = base if base.endswith("/chat/completions") else (f"{base}/chat/completions" if base.endswith("/v1") else f"{base}/v1/chat/completions")
    resp = await client.post(url, json=proxy_body, headers=_node_headers(node))
    resp.raise_for_status()
    data = resp.json()

    total_ms = int((time.perf_counter() - started) * 1000)
    data["model"] = model.alias
    usage = data.get("usage") or {}
    prompt_tokens = int(usage.get("prompt_tokens") or 0)
    completion_tokens = int(usage.get("completion_tokens") or 0)
    return ChatCompletionResult(
        response_payload=data,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        ttft_ms=total_ms,
        total_ms=total_ms,
    )


async def stream_chat_completion(
    node: InferenceNode,
    model: ModelCatalog,
    body: dict[str, Any],
    request_id: str,
    metrics_out: dict[str, Any],
) -> AsyncIterator[str]:
    """Yield OpenAI SSE chunks (`data: {...}\n\n`) and populate `metrics_out` upon completion."""
    started = time.perf_counter()
    first_token_at: float | None = None
    created_ts = int(time.time())
    chat_id = f"chatcmpl-{request_id}"
    base = node.base_url.rstrip("/")

    prompt_tokens = 0
    completion_tokens = 0
    accumulated_text: list[str] = []
    accumulated_tool_calls: list[dict[str, Any]] = []

    if node.engine == "ollama":
        payload = _build_ollama_chat_payload(model, body, stream=True)
        await _fetch_remote_images_if_needed(payload["messages"])
        sent_role = False

        async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=15.0)) as client:
            async with client.stream("POST", f"{base}/api/chat", json=payload, headers=_node_headers(node)) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line.strip():
                        continue
                    chunk = json.loads(line)
                    msg = chunk.get("message") or {}
                    text_delta = msg.get("content") or ""
                    tool_calls = _format_ollama_tool_calls(msg.get("tool_calls"))
                    is_done = bool(chunk.get("done"))

                    if (text_delta or tool_calls) and first_token_at is None:
                        first_token_at = time.perf_counter()

                    delta: dict[str, Any] = {}
                    if not sent_role:
                        delta["role"] = "assistant"
                        sent_role = True
                    if text_delta:
                        delta["content"] = text_delta
                        accumulated_text.append(text_delta)
                    if tool_calls:
                        accumulated_tool_calls.extend(tool_calls)
                        delta["tool_calls"] = [
                            {
                                "index": i,
                                "id": tc["id"],
                                "type": "function",
                                "function": tc["function"],
                            }
                            for i, tc in enumerate(tool_calls)
                        ]

                    if delta and not is_done:
                        sse_obj = {
                            "id": chat_id,
                            "object": "chat.completion.chunk",
                            "created": created_ts,
                            "model": model.alias,
                            "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                        }
                        yield f"data: {json.dumps(sse_obj, ensure_ascii=False)}\n\n"

                    if is_done:
                        prompt_tokens = int(
                            chunk.get("prompt_eval_count")
                            or _estimate_tokens_from_text(json.dumps(body.get("messages", [])))
                        )
                        completion_tokens = int(
                            chunk.get("eval_count") or _estimate_tokens_from_text("".join(accumulated_text))
                        )
                        finish_reason = "tool_calls" if accumulated_tool_calls else (chunk.get("done_reason") or "stop")
                        final_obj = {
                            "id": chat_id,
                            "object": "chat.completion.chunk",
                            "created": created_ts,
                            "model": model.alias,
                            "choices": [{"index": 0, "delta": delta if delta else {}, "finish_reason": finish_reason}],
                            "usage": {
                                "prompt_tokens": prompt_tokens,
                                "completion_tokens": completion_tokens,
                                "total_tokens": prompt_tokens + completion_tokens,
                            },
                        }
                        yield f"data: {json.dumps(final_obj, ensure_ascii=False)}\n\n"
                        yield "data: [DONE]\n\n"
    else:
        proxy_body = dict(body)
        proxy_body["model"] = model.backend_model
        proxy_body["stream"] = True
        proxy_body.setdefault("stream_options", {"include_usage": True})
        url = base if base.endswith("/chat/completions") else (f"{base}/chat/completions" if base.endswith("/v1") else f"{base}/v1/chat/completions")
        async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=15.0)) as client:
            async with client.stream("POST", url, json=proxy_body, headers=_node_headers(node)) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    if line.startswith("data: "):
                        raw_data = line[6:].strip()
                        if raw_data == "[DONE]":
                            yield "data: [DONE]\n\n"
                            continue
                        try:
                            parsed = json.loads(raw_data)
                            parsed["model"] = model.alias
                            if first_token_at is None:
                                first_token_at = time.perf_counter()
                            if parsed.get("usage"):
                                prompt_tokens = int(parsed["usage"].get("prompt_tokens") or prompt_tokens)
                                completion_tokens = int(parsed["usage"].get("completion_tokens") or completion_tokens)
                            yield f"data: {json.dumps(parsed, ensure_ascii=False)}\n\n"
                        except Exception:
                            yield f"{line}\n\n"

    total_ms = int((time.perf_counter() - started) * 1000)
    ttft_ms = int((first_token_at - started) * 1000) if first_token_at is not None else total_ms
    metrics_out.update(
        {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "ttft_ms": ttft_ms,
            "total_ms": total_ms,
            "assistant_text": "".join(accumulated_text),
            "tool_calls": accumulated_tool_calls,
        }
    )


async def run_embeddings(
    node: InferenceNode,
    model: ModelCatalog,
    inputs: list[str],
) -> tuple[dict[str, Any], int, int]:
    started = time.perf_counter()
    base = node.base_url.rstrip("/")

    if node.engine == "ollama":
        payload = {
            "model": model.backend_model,
            "input": inputs,
            "keep_alive": model.keep_alive or "30m",
        }
        client = _get_http_client()
        resp = await client.post(f"{base}/api/embed", json=payload, headers=_node_headers(node), timeout=120.0)
        resp.raise_for_status()
        data = resp.json()

        total_ms = int((time.perf_counter() - started) * 1000)
        embeddings = data.get("embeddings") or []
        prompt_tokens = int(data.get("prompt_eval_count") or sum(_estimate_tokens_from_text(x) for x in inputs))
        openai_resp = {
            "object": "list",
            "data": [
                {"object": "embedding", "index": idx, "embedding": vec}
                for idx, vec in enumerate(embeddings)
            ],
            "model": model.alias,
            "usage": {
                "prompt_tokens": prompt_tokens,
                "total_tokens": prompt_tokens,
            },
        }
        return openai_resp, prompt_tokens, total_ms

    url = base if base.endswith("/embeddings") else (f"{base}/embeddings" if base.endswith("/v1") else f"{base}/v1/embeddings")
    async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=15.0)) as client:
        resp = await client.post(
            url,
            json={"model": model.backend_model, "input": inputs},
            headers=_node_headers(node),
        )
        resp.raise_for_status()
        data = resp.json()
    total_ms = int((time.perf_counter() - started) * 1000)
    data["model"] = model.alias
    prompt_tokens = int((data.get("usage") or {}).get("prompt_tokens") or 0)
    return data, prompt_tokens, total_ms


async def list_ollama_tags(node: InferenceNode) -> list[dict[str, Any]]:
    if node.engine != "ollama":
        return []
    base = node.base_url.rstrip("/")
    async with httpx.AsyncClient(timeout=6.0) as client:
        resp = await client.get(f"{base}/api/tags", headers=_node_headers(node))
        resp.raise_for_status()
        return resp.json().get("models") or []


async def list_ollama_running(node: InferenceNode) -> list[dict[str, Any]]:
    if node.engine != "ollama":
        return []
    base = node.base_url.rstrip("/")
    async with httpx.AsyncClient(timeout=6.0) as client:
        resp = await client.get(f"{base}/api/ps", headers=_node_headers(node))
        resp.raise_for_status()
        return resp.json().get("models") or []


async def pull_ollama_model(node: InferenceNode, model_name: str) -> dict[str, Any]:
    if node.engine != "ollama":
        raise ValueError("La descarga directa solo aplica a nodos Ollama.")
    base = node.base_url.rstrip("/")
    async with httpx.AsyncClient(timeout=httpx.Timeout(1800.0, connect=15.0)) as client:
        resp = await client.post(
            f"{base}/api/pull",
            json={"name": model_name, "stream": False},
            headers=_node_headers(node),
        )
        resp.raise_for_status()
        return resp.json()


async def check_node_health(node: InferenceNode) -> dict[str, Any]:
    base = node.base_url.rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=3.5) as client:
            if node.engine == "ollama":
                r = await client.get(f"{base}/api/version", headers=_node_headers(node))
                r.raise_for_status()
                return {"online": True, "version": r.json().get("version", "ok")}
            r = await client.get(f"{base}/v1/models", headers=_node_headers(node))
            r.raise_for_status()
            return {"online": True, "version": "openai-compat"}
    except Exception as exc:
        return {"online": False, "error": str(exc)[:180]}
