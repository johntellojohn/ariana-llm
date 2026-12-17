"""Pytest fixtures providing isolated temp SQLite database and TestClient for Ariana LLM."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.auth.api_key_auth import reset_rpm_buckets
from app.config import reset_settings_cache


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "test_ariana_llm.db"

    monkeypatch.setenv("DATA_DIR", str(data_dir))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("CONFIG_MASTER_KEY", "test-master-key-ariana-llm-32-chars-minimum")
    monkeypatch.setenv("ADMIN_BOOTSTRAP_USER", "admin")
    monkeypatch.setenv("ADMIN_BOOTSTRAP_EMAIL", "admin@ariana.test")
    monkeypatch.setenv("ADMIN_BOOTSTRAP_PASSWORD", "SecretPass123!")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://sigcenter.ddns.net:233")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")

    reset_settings_cache()
    reset_rpm_buckets()

    from app.main import app

    with TestClient(app) as test_client:
        yield test_client

    reset_settings_cache()
    reset_rpm_buckets()


@pytest.fixture()
def admin_client(client: TestClient):
    res = client.post(
        "/api/admin/auth/login",
        json={"identifier": "admin", "password": "SecretPass123!"},
    )
    assert res.status_code == 200
    return client
