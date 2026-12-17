"""Health check endpoint."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import __version__
from app.db.database import get_db
from app.db.models import InferenceNode
from app.services.ollama_client import check_node_health

router = APIRouter(tags=["health"])


@router.get("/api/health")
async def health_check(db: Session = Depends(get_db)):
    nodes = db.scalars(select(InferenceNode).where(InferenceNode.is_active.is_(True))).all()
    node_statuses = []
    for node in nodes:
        st = await check_node_health(node)
        node_statuses.append({"id": node.id, "name": node.name, "engine": node.engine, **st})

    return {
        "status": "ok",
        "service": "ariana-llm",
        "version": __version__,
        "nodes": node_statuses,
    }
