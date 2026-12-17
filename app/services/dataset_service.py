"""Opt-in conversation capture and JSONL export for future QLoRA / Unsloth fine-tuning."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import ApiKey, DatasetSample


def capture_sample_if_enabled(
    db: Session,
    *,
    api_key: ApiKey | None,
    model_alias: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    assistant_message: dict[str, Any],
) -> None:
    if api_key is None or not api_key.capture_dataset_opt_in:
        return
    try:
        sample = DatasetSample(
            api_key_id=api_key.id,
            model_alias=model_alias,
            vertical_tag=api_key.owner_label[:64] if api_key.owner_label else "general",
            messages_json=json.dumps(messages, ensure_ascii=False),
            tools_json=json.dumps(tools, ensure_ascii=False) if tools else None,
            assistant_response_json=json.dumps(assistant_message, ensure_ascii=False),
            quality_rating="pending",
        )
        db.add(sample)
        db.commit()
    except Exception:
        db.rollback()


def export_samples_jsonl(db: Session, only_approved: bool = True, vertical_tag: str | None = None) -> str:
    stmt = select(DatasetSample).order_by(DatasetSample.id.asc())
    if only_approved:
        stmt = stmt.where(DatasetSample.quality_rating == "approved")
    if vertical_tag:
        stmt = stmt.where(DatasetSample.vertical_tag == vertical_tag)

    lines: list[str] = []
    for sample in db.scalars(stmt).all():
        msgs = json.loads(sample.messages_json)
        assistant = json.loads(sample.assistant_response_json)
        record: dict[str, Any] = {"messages": [*msgs, assistant]}
        if sample.tools_json:
            record["tools"] = json.loads(sample.tools_json)
        lines.append(json.dumps(record, ensure_ascii=False))
    return "\n".join(lines) + ("\n" if lines else "")
