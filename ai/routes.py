"""Flask Blueprint exposing Corevian AI CRM REST endpoints."""

import logging
from typing import Any, Dict, List

from flask import Blueprint, current_app, jsonify, request
from pymongo.errors import PyMongoError

from ai.bedrock_client import BedrockError
from ai.config import get_ai_config
from ai.conversation_store import (
    create_conversation,
    delete_conversation,
    ensure_ai_indexes,
    get_conversation,
    get_messages,
    list_conversations,
    save_feedback,
)
from ai.orchestrator import OrchestratorError, run_chat_turn
from ai.permissions import AIUserContext, build_user_context

logger = logging.getLogger("corevian.ai.routes")

ai_bp = Blueprint("ai", __name__, url_prefix="/api/ai")


def _app_helpers():
    """Resolve get_db, get_current_user, json_ready from the active Flask app module."""
    import app as crm_app

    db_fn = current_app.config.get("AI_GET_DB") or crm_app.get_db
    user_fn = current_app.config.get("AI_GET_CURRENT_USER") or crm_app.get_current_user
    json_fn = current_app.config.get("AI_JSON_READY") or crm_app.json_ready
    bedrock_service = current_app.config.get("AI_BEDROCK_SERVICE")
    return db_fn, user_fn, json_fn, bedrock_service


def _require_auth():
    db_fn, user_fn, json_fn, bedrock_service = _app_helpers()
    user = user_fn()
    if not user:
        return None, None, None, None, (jsonify({"success": False, "error": "Unauthorized"}), 401)
    db = db_fn()
    ensure_ai_indexes(db)
    return db, user, json_fn, bedrock_service, None


def _build_suggestions(user_ctx: AIUserContext) -> List[Dict[str, str]]:
    suggestions: List[Dict[str, str]] = [
        {"module": "sales", "label": "Summarize sales pipeline", "prompt": "Give me an overview of our sales pipeline."},
        {"module": "sales", "label": "Pipeline by stage", "prompt": "Break down the sales pipeline by stage."},
        {"module": "sales", "label": "At-risk opportunities", "prompt": "Which opportunities are at risk or haven't been updated recently?"},
        {"module": "projects", "label": "Active projects", "prompt": "How many active projects do we have?"},
        {"module": "projects", "label": "Delayed projects", "prompt": "Show me all delayed projects and explain their current status."},
    ]
    if user_ctx.has_finance_access:
        suggestions.extend(
            [
                {"module": "finance", "label": "Overdue invoices", "prompt": "Show me our overdue invoices and total outstanding amount."},
                {"module": "finance", "label": "Monthly expenses", "prompt": "What are our expenses this month?"},
                {"module": "finance", "label": "Top vendors", "prompt": "Which vendors have the highest spend or outstanding payables?"},
            ]
        )
    if user_ctx.has_treasury_access:
        suggestions.extend(
            [
                {"module": "treasury", "label": "Treasury overview", "prompt": "Show our treasury overview including reserve fund and bank balances."},
                {"module": "treasury", "label": "Pending payables & transfers", "prompt": "Give me a summary of pending payables and fund transfers."},
            ]
        )
    if user_ctx.can_view_all_hr:
        suggestions.extend(
            [
                {"module": "hr", "label": "Employee & payroll overview", "prompt": "Give me an employee and payroll overview."},
                {"module": "hr", "label": "Pending claims", "prompt": "Which expense claims are currently pending?"},
            ]
        )
    elif user_ctx.can_view_own_hr:
        suggestions.extend(
            [
                {"module": "hr_self_service", "label": "My employee profile", "prompt": "Show my employee information."},
                {"module": "hr_self_service", "label": "My payroll summary", "prompt": "Give me my payroll summary."},
            ]
        )
    if user_ctx.has_finance_access or user_ctx.has_treasury_access:
        suggestions.append(
            {
                "module": "overview",
                "label": "Business health summary",
                "prompt": "Give me an overall business health summary across my accessible modules.",
            }
        )
    return suggestions


@ai_bp.route("/context", methods=["GET"])
def api_ai_context():
    db, user, json_fn, _, auth_err = _require_auth()
    if auth_err:
        return auth_err
    cfg = get_ai_config()
    user_ctx = build_user_context(db, user)
    return jsonify(
        json_fn(
            {
                "success": True,
                "ai_enabled": cfg.ai_enabled,
                "read_only": cfg.read_only,
                "model_id": cfg.bedrock_model_id if cfg.ai_enabled else None,
                "user": user_ctx.to_public_dict(),
                "suggestions": _build_suggestions(user_ctx) if cfg.ai_enabled else [],
            }
        )
    )


@ai_bp.route("/chat", methods=["POST"])
def api_ai_chat():
    db, user, json_fn, bedrock_service, auth_err = _require_auth()
    if auth_err:
        return auth_err

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"success": False, "error": "Invalid JSON request body."}), 400

    message = data.get("message")
    conversation_id = data.get("conversation_id")
    if conversation_id is not None and not isinstance(conversation_id, str):
        return jsonify({"success": False, "error": "Invalid conversation_id."}), 400

    try:
        payload = run_chat_turn(
            db=db,
            user=user,
            message=message or "",
            conversation_id=conversation_id,
            bedrock_service=bedrock_service,
        )
        return jsonify(json_fn(payload))
    except OrchestratorError as exc:
        return jsonify({"success": False, "code": exc.code, "error": exc.message}), exc.status_code
    except BedrockError as exc:
        return jsonify({"success": False, "code": exc.code, "error": exc.user_message, "retryable": exc.retryable}), exc.status_code
    except PyMongoError as exc:
        logger.error("Database failure during /api/ai/chat: %s", type(exc).__name__)
        return jsonify({"success": False, "code": "DATABASE_ERROR", "error": "Unable to access CRM data right now."}), 500


@ai_bp.route("/conversations", methods=["GET", "POST"])
def api_ai_conversations():
    db, user, json_fn, _, auth_err = _require_auth()
    if auth_err:
        return auth_err
    cfg = get_ai_config()
    if not cfg.ai_enabled:
        return jsonify({"success": False, "code": "AI_DISABLED", "error": "Corevian AI is currently disabled."}), 503

    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        title = data.get("title") if isinstance(data, dict) else None
        conv = create_conversation(db, user["id"], title=title)
        return jsonify(json_fn({"success": True, "conversation": conv})), 201

    conversations = list_conversations(db, user["id"])
    return jsonify(json_fn({"success": True, "conversations": conversations}))


@ai_bp.route("/conversations/<string:conversation_id>", methods=["GET", "DELETE"])
def api_ai_conversation_detail(conversation_id):
    db, user, json_fn, _, auth_err = _require_auth()
    if auth_err:
        return auth_err
    cfg = get_ai_config()
    if not cfg.ai_enabled:
        return jsonify({"success": False, "code": "AI_DISABLED", "error": "Corevian AI is currently disabled."}), 503

    if request.method == "DELETE":
        deleted = delete_conversation(db, conversation_id, user["id"])
        if not deleted:
            return jsonify({"success": False, "error": "Conversation not found."}), 404
        return jsonify({"success": True})

    conv = get_conversation(db, conversation_id, user["id"])
    if not conv:
        return jsonify({"success": False, "error": "Conversation not found."}), 404
    messages = get_messages(db, conversation_id, user["id"])
    return jsonify(json_fn({"success": True, "conversation": conv, "messages": messages}))


@ai_bp.route("/feedback", methods=["POST"])
def api_ai_feedback():
    db, user, json_fn, _, auth_err = _require_auth()
    if auth_err:
        return auth_err
    cfg = get_ai_config()
    if not cfg.ai_enabled:
        return jsonify({"success": False, "code": "AI_DISABLED", "error": "Corevian AI is currently disabled."}), 503

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"success": False, "error": "Invalid JSON request body."}), 400

    message_id = str(data.get("message_id") or "").strip()
    rating = str(data.get("rating") or "").strip().lower()
    comment = str(data.get("comment") or "")
    conversation_id = data.get("conversation_id")

    if not message_id or rating not in {"up", "down", "helpful", "not_helpful"}:
        return jsonify({"success": False, "error": "Valid message_id and rating ('up' or 'down') are required."}), 400

    try:
        saved = save_feedback(
            db,
            user_id=user["id"],
            message_id=message_id,
            conversation_id=conversation_id,
            rating=rating,
            comment=comment,
        )
        return jsonify(json_fn({"success": True, "feedback": saved})), 201
    except LookupError:
        return jsonify({"success": False, "error": "Message not found."}), 404
