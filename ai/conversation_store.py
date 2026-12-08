"""MongoDB persistence for AI conversations, messages, and feedback."""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
import uuid

import pymongo

from ai.config import get_ai_config


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def ensure_ai_indexes(db) -> None:
    """Create indexes for AI collections safely (idempotent)."""
    try:
        db.ai_conversations.create_index([("user_id", 1), ("updated_at", pymongo.DESCENDING)])
        db.ai_conversations.create_index("conversation_id", unique=True)
        db.ai_messages.create_index([("conversation_id", 1), ("created_at", pymongo.ASCENDING)])
        db.ai_messages.create_index([("user_id", 1), ("message_id", 1)])
        db.ai_feedback.create_index([("user_id", 1), ("message_id", 1)])
    except Exception:
        # Never block CRM startup if index creation fails on a read-only or mock DB.
        pass


def create_conversation(
    db, user_id: int, title: Optional[str] = None
) -> Dict[str, Any]:
    now = _utcnow()
    conv_id = f"conv_{uuid.uuid4().hex[:16]}"
    doc = {
        "conversation_id": conv_id,
        "user_id": int(user_id),
        "title": (title or "New Conversation").strip()[:120] or "New Conversation",
        "created_at": now,
        "updated_at": now,
        "status": "active",
    }
    db.ai_conversations.insert_one(doc)
    return {k: v for k, v in doc.items() if k != "_id"}


def get_conversation(db, conversation_id: str, user_id: int) -> Optional[Dict[str, Any]]:
    if not conversation_id:
        return None
    return db.ai_conversations.find_one(
        {
            "conversation_id": conversation_id,
            "user_id": int(user_id),
            "status": {"$ne": "deleted"},
        },
        {"_id": 0},
    )


def list_conversations(
    db, user_id: int, limit: int = 30
) -> List[Dict[str, Any]]:
    cursor = (
        db.ai_conversations.find(
            {"user_id": int(user_id), "status": {"$ne": "deleted"}},
            {"_id": 0},
        )
        .sort("updated_at", pymongo.DESCENDING)
        .limit(max(1, min(limit, 50)))
    )
    return list(cursor)


def update_conversation_title(
    db, conversation_id: str, user_id: int, title: str
) -> None:
    clean_title = (title or "").strip()[:100]
    if not clean_title:
        return
    db.ai_conversations.update_one(
        {"conversation_id": conversation_id, "user_id": int(user_id)},
        {"$set": {"title": clean_title, "updated_at": _utcnow()}},
    )


def delete_conversation(db, conversation_id: str, user_id: int) -> bool:
    conv = get_conversation(db, conversation_id, user_id)
    if not conv:
        return False
    db.ai_messages.delete_many(
        {"conversation_id": conversation_id, "user_id": int(user_id)}
    )
    db.ai_conversations.delete_one(
        {"conversation_id": conversation_id, "user_id": int(user_id)}
    )
    return True


def append_message(
    db,
    *,
    conversation_id: str,
    user_id: int,
    role: str,
    content: str,
    components: Optional[List[Dict[str, Any]]] = None,
    sources: Optional[List[Dict[str, Any]]] = None,
    tool_calls: Optional[List[Dict[str, Any]]] = None,
    response_metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Persist a user or assistant message without storing raw CRM payloads."""
    now = _utcnow()
    msg_id = f"msg_{uuid.uuid4().hex[:16]}"
    safe_tool_traces = [
        {
            "tool_name": str(tc.get("tool_name") or ""),
            "status": str(tc.get("status") or "ok"),
            "record_count": int(tc.get("record_count") or 0),
            "duration_ms": float(tc.get("duration_ms") or 0.0),
        }
        for tc in (tool_calls or [])
    ]
    doc = {
        "message_id": msg_id,
        "conversation_id": conversation_id,
        "user_id": int(user_id),
        "role": role,
        "content": content,
        "components": components or [],
        "sources": sources or [],
        "tool_calls": safe_tool_traces,
        "response_metadata": response_metadata or {},
        "created_at": now,
    }
    db.ai_messages.insert_one(doc)
    db.ai_conversations.update_one(
        {"conversation_id": conversation_id, "user_id": int(user_id)},
        {"$set": {"updated_at": now}},
    )
    return {k: v for k, v in doc.items() if k != "_id"}


def get_messages(
    db,
    conversation_id: str,
    user_id: int,
    limit: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Return chronological messages for an owned conversation."""
    max_msgs = limit or get_ai_config().max_history_messages
    cursor = (
        db.ai_messages.find(
            {"conversation_id": conversation_id, "user_id": int(user_id)},
            {"_id": 0},
        )
        .sort("created_at", pymongo.DESCENDING)
        .limit(max_msgs)
    )
    items = list(cursor)
    items.reverse()
    return items


def save_feedback(
    db,
    *,
    user_id: int,
    message_id: str,
    conversation_id: Optional[str],
    rating: str,
    comment: str = "",
) -> Dict[str, Any]:
    msg = db.ai_messages.find_one(
        {"message_id": message_id, "user_id": int(user_id)}, {"_id": 0, "conversation_id": 1}
    )
    if not msg:
        raise LookupError("Message not found.")
    now = _utcnow()
    feedback_id = f"fb_{uuid.uuid4().hex[:16]}"
    doc = {
        "feedback_id": feedback_id,
        "message_id": message_id,
        "conversation_id": conversation_id or msg.get("conversation_id"),
        "user_id": int(user_id),
        "rating": rating,
        "comment": (comment or "").strip()[:500],
        "created_at": now,
    }
    db.ai_feedback.insert_one(doc)
    return {k: v for k, v in doc.items() if k != "_id"}


def prune_expired_conversations(db, retention_days: Optional[int] = None) -> int:
    """Delete conversations and messages older than the configured retention period."""
    days = retention_days or get_ai_config().retention_days
    cutoff = _utcnow() - timedelta(days=days)
    expired = list(
        db.ai_conversations.find({"updated_at": {"$lt": cutoff}}, {"conversation_id": 1, "_id": 0})
    )
    expired_ids = [c["conversation_id"] for c in expired if c.get("conversation_id")]
    if not expired_ids:
        return 0
    db.ai_messages.delete_many({"conversation_id": {"$in": expired_ids}})
    db.ai_feedback.delete_many({"conversation_id": {"$in": expired_ids}})
    res = db.ai_conversations.delete_many({"conversation_id": {"$in": expired_ids}})
    return int(res.deleted_count)
