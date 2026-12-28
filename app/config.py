"""Application settings, master-key management, password hashing, and session signing."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env", override=False)


@dataclass
class Settings:
    app_env: str
    port: int
    host_port: int
    workers: int
    public_base_url: str
    data_dir: Path
    database_url: str
    ollama_base_url: str
    config_master_key: str
    admin_bootstrap_user: str
    admin_bootstrap_email: str
    admin_bootstrap_password: str
    ariana_oauth_client_id: str
    ariana_oauth_client_secret: str
    ariana_sso_secret: str
    ariana_oauth_allowed_redirects: str


_SETTINGS_CACHE: Settings | None = None


def reset_settings_cache() -> None:
    global _SETTINGS_CACHE
    _SETTINGS_CACHE = None


def get_settings() -> Settings:
    global _SETTINGS_CACHE
    if _SETTINGS_CACHE is not None:
        return _SETTINGS_CACHE

    data_dir_raw = os.environ.get("DATA_DIR", "./data").strip() or "./data"
    data_dir = Path(data_dir_raw)
    if not data_dir.is_absolute():
        data_dir = (BASE_DIR / data_dir).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)

    db_url = os.environ.get("DATABASE_URL", "").strip()
    if not db_url:
        db_file = (data_dir / "ariana_llm.db").resolve()
        db_url = f"sqlite:///{db_file.as_posix()}"

    master_key = os.environ.get("CONFIG_MASTER_KEY", "").strip()
    if not master_key:
        key_file = data_dir / ".master.key"
        if key_file.is_file():
            master_key = key_file.read_text(encoding="utf-8").strip()
        if not master_key:
            master_key = secrets.token_urlsafe(48)
            key_file.write_text(master_key, encoding="utf-8")

    _SETTINGS_CACHE = Settings(
        app_env=os.environ.get("APP_ENV", "production").strip() or "production",
        port=int(os.environ.get("PORT", "3004")),
        host_port=int(os.environ.get("HOST_PORT", "233")),
        workers=max(1, int(os.environ.get("WORKERS", "1"))),
        public_base_url=os.environ.get("PUBLIC_BASE_URL", "https://sigcenter.ddns.net:233").strip().rstrip("/"),
        data_dir=data_dir,
        database_url=db_url,
        ollama_base_url=os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434").strip().rstrip("/"),
        config_master_key=master_key,
        admin_bootstrap_user=os.environ.get("ADMIN_BOOTSTRAP_USER", "admin").strip() or "admin",
        admin_bootstrap_email=os.environ.get("ADMIN_BOOTSTRAP_EMAIL", "admin@ariana.local").strip() or "admin@ariana.local",
        admin_bootstrap_password=os.environ.get("ADMIN_BOOTSTRAP_PASSWORD", "cambiar_clave_inicial_segura").strip() or "cambiar_clave_inicial_segura",
        ariana_oauth_client_id=os.environ.get("ARIANA_OAUTH_CLIENT_ID", "eva_crm").strip() or "eva_crm",
        ariana_oauth_client_secret=os.environ.get("ARIANA_OAUTH_CLIENT_SECRET", "ariana_eva_oauth_change_me_2026").strip() or "ariana_eva_oauth_change_me_2026",
        ariana_sso_secret=os.environ.get("ARIANA_SSO_SECRET", "ariana_eva_sso_change_me_2026").strip() or "ariana_eva_sso_change_me_2026",
        ariana_oauth_allowed_redirects=os.environ.get(
            "ARIANA_OAUTH_ALLOWED_REDIRECTS",
            "https://sigcrm.pro/integraciones-cuentas/callback/*,"
            "https://*.sigcrm.pro/integraciones-cuentas/callback/*,"
            "http://localhost*/integraciones-cuentas/callback/*,"
            "http://127.0.0.1*/integraciones-cuentas/callback/*,"
            "http://*.test/integraciones-cuentas/callback/*",
        ).strip(),
    )
    return _SETTINGS_CACHE


def _derive_aes_key() -> bytes:
    secret = get_settings().config_master_key.encode("utf-8")
    return hashlib.sha256(secret).digest()


def encrypt_secret(plaintext: str | None) -> str | None:
    if plaintext is None or plaintext == "":
        return None
    aes = AESGCM(_derive_aes_key())
    nonce = os.urandom(12)
    ciphertext = aes.encrypt(nonce, plaintext.encode("utf-8"), None)
    return base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")


def decrypt_secret(token: str | None) -> str | None:
    if not token:
        return None
    try:
        raw = base64.urlsafe_b64decode(token.encode("ascii"))
        nonce, ciphertext = raw[:12], raw[12:]
        aes = AESGCM(_derive_aes_key())
        return aes.decrypt(nonce, ciphertext, None).decode("utf-8")
    except Exception:
        return None


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    iterations = 260_000
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${base64.b64encode(salt).decode('ascii')}${base64.b64encode(dk).decode('ascii')}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, iter_s, salt_b64, dk_b64 = stored_hash.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        iterations = int(iter_s)
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(dk_b64)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def generate_api_key(environment: str = "live") -> tuple[str, str, str]:
    env_tag = "demo" if environment == "demo" else ("int" if environment == "internal" else "live")
    random_part = secrets.token_urlsafe(30).replace("-", "").replace("_", "")[:36]
    full_key = f"ak_{env_tag}_{random_part}"
    prefix = f"{full_key[:14]}...{full_key[-4:]}"
    return full_key, prefix, hash_api_key(full_key)


def sign_session_token(payload: dict[str, Any], ttl_seconds: int = 7 * 24 * 3600) -> str:
    body = dict(payload)
    body["exp"] = int(time.time()) + ttl_seconds
    raw = json.dumps(body, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii")
    sig = hmac.new(_derive_aes_key(), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def verify_session_token(token: str | None) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None
    try:
        b64, sig = token.rsplit(".", 1)
        expected = hmac.new(_derive_aes_key(), b64.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        data = json.loads(base64.urlsafe_b64decode(b64.encode("ascii")).decode("utf-8"))
        if int(data.get("exp", 0)) < int(time.time()):
            return None
        return data
    except Exception:
        return None
