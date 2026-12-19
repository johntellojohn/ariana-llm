"""SQLAlchemy engine and session management (SQLite WAL by default, PostgreSQL ready)."""

from __future__ import annotations

from collections.abc import Generator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    pass


_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None


def _configure_sqlite(engine: Engine) -> None:
    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.execute("PRAGMA busy_timeout=5000;")
        cursor.close()


def init_engine(database_url: str | None = None) -> Engine:
    global _engine, _SessionLocal
    url = database_url or get_settings().database_url
    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}

    if _engine is not None:
        _engine.dispose()

    _engine = create_engine(url, connect_args=connect_args, future=True, pool_pre_ping=True)
    if url.startswith("sqlite"):
        _configure_sqlite(_engine)

    _SessionLocal = sessionmaker(bind=_engine, autocommit=False, autoflush=False, expire_on_commit=False)
    return _engine


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        return init_engine()
    return _engine


def get_session_factory() -> sessionmaker[Session]:
    global _SessionLocal
    if _SessionLocal is None:
        init_engine()
    assert _SessionLocal is not None
    return _SessionLocal


def _ensure_api_keys_identity_columns(engine: Engine) -> None:
    """Safely migrate existing SQLite api_keys tables to include OAuth/Org columns."""
    from sqlalchemy import text

    with engine.begin() as conn:
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info(api_keys)")).fetchall()}
        if not cols:
            return
        additions = [
            ("organization_id", "INTEGER"),
            ("created_by_user_id", "INTEGER"),
            ("created_by_email", "TEXT NOT NULL DEFAULT ''"),
            ("created_by_name", "TEXT NOT NULL DEFAULT ''"),
            ("origin_type", "TEXT NOT NULL DEFAULT 'manual'"),
            ("origin_domain", "TEXT NOT NULL DEFAULT ''"),
            ("oauth_client_id", "TEXT NOT NULL DEFAULT ''"),
            ("replaced_by_key_id", "INTEGER"),
        ]
        for col_name, col_def in additions:
            if col_name not in cols:
                conn.execute(text(f"ALTER TABLE api_keys ADD COLUMN {col_name} {col_def}"))


def init_db(database_url: str | None = None) -> None:
    from app.db import models  # noqa: F401

    engine = init_engine(database_url)
    Base.metadata.create_all(bind=engine)
    if str(engine.url).startswith("sqlite"):
        _ensure_api_keys_identity_columns(engine)


def get_db() -> Generator[Session, None, None]:
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()
