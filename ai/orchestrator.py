"""Controlled Amazon Bedrock Converse API orchestration loop."""

from collections import defaultdict, deque
import json
import logging
import threading
import time
from typing import Any, Deque, Dict, List, Optional

from pymongo.errors import PyMongoError

from ai.bedrock_client import BedrockError, BedrockService
from ai.config import AIConfig, get_ai_config
from ai.conversation_store import (
    append_message,
    create_conversation,
    get_conversation,
    get_messages,
    update_conversation_title,
)
from ai.permissions import AIUserContext, PermissionDeniedError, build_user_context
from ai.prompts import build_system_prompt
from ai.response_formatter import format_chat_response
from ai.schemas import SchemaValidationError
from ai.tools import build_default_registry
from ai.tools.registry import ToolRegistry, UnknownToolError

logger = logging.getLogger("corevian.ai.orchestrator")

MAX_TOOL_RESULT_CHARS = 28000


class OrchestratorError(Exception):
    """Domain error mapped cleanly to HTTP API status codes."""

    def __init__(self, code: str, message: str, status_code: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class _RateLimiter:
    """Thread-safe per-user sliding-window rate limiter."""

    def __init__(self):
        self._lock = threading.Lock()
        self._buckets: Dict[int, Deque[float]] = defaultdict(deque)

    def check_and_record(self, user_id: int, limit_per_minute: int) -> bool:
        now = time.monotonic()
        cutoff = now - 60.0
        with self._lock:
            q = self._buckets[user_id]
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= limit_per_minute:
                return False
            q.append(now)
            return True

    def reset(self):
        with self._lock:
            self._buckets.clear()


_rate_limiter = _RateLimiter()


def reset_rate_limiter():
    _rate_limiter.reset()


def _build_converse_history(stored_messages: List[Dict[str, Any]], new_message: str) -> List[Dict[str, Any]]:
    """Convert stored messages into alternating user/assistant Bedrock Converse format."""
    messages: List[Dict[str, Any]] = []
    for msg in stored_messages:
        role = msg.get("role")
        text = str(msg.get("content") or "").strip()
        if role not in {"user", "assistant"} or not text:
            continue
        if messages and messages[-1]["role"] == role:
            messages[-1]["content"].append({"text": text})
        else:
            messages.append({"role": role, "content": [{"text": text}]})

    # Converse API requires conversation to start with a user turn.
    while messages and messages[0]["role"] != "user":
        messages.pop(0)

    if messages and messages[-1]["role"] == "user":
        messages[-1]["content"].append({"text": new_message})
    else:
        messages.append({"role": "user", "content": [{"text": new_message}]})
    return messages


def _extract_text_from_message(message: Dict[str, Any]) -> str:
    parts = []
    for block in (message or {}).get("content") or []:
        if isinstance(block, dict) and "text" in block:
            parts.append(str(block["text"]))
    return "\n".join(p for p in parts if p).strip()


def _extract_tool_uses(message: Dict[str, Any]) -> List[Dict[str, Any]]:
    uses = []
    for block in (message or {}).get("content") or []:
        if isinstance(block, dict) and "toolUse" in block and isinstance(block["toolUse"], dict):
            uses.append(block["toolUse"])
    return uses


def _compact_tool_payload(result: Dict[str, Any]) -> Dict[str, Any]:
    """Return only data needed by Claude (strip UI component structures) and cap size."""
    payload = {
        "module": result.get("module"),
        "data": result.get("data"),
        "truncated": bool(result.get("truncated")),
    }
    encoded = json.dumps(payload, default=str)
    if len(encoded) <= MAX_TOOL_RESULT_CHARS:
        return payload
    # Trim list fields inside data if oversized.
    trimmed_data = {}
    for k, v in (result.get("data") or {}).items():
        if isinstance(v, list):
            trimmed_data[k] = v[:10]
        else:
            trimmed_data[k] = v
    return {
        "module": result.get("module"),
        "data": trimmed_data,
        "truncated": True,
        "note": "Payload truncated to fit model context limits.",
    }


def run_chat_turn(
    *,
    db: Any,
    user: Dict[str, Any],
    message: str,
    conversation_id: Optional[str] = None,
    bedrock_service: Optional[BedrockService] = None,
    registry: Optional[ToolRegistry] = None,
    config: Optional[AIConfig] = None,
) -> Dict[str, Any]:
    """Execute one authenticated, permission-enforced AI chat turn."""
    cfg = config or get_ai_config()
    if not cfg.ai_enabled:
        raise OrchestratorError("AI_DISABLED", "Corevian AI is currently disabled.", 503)

    clean_message = (message or "").strip()
    if not clean_message:
        raise OrchestratorError("EMPTY_MESSAGE", "Please enter a question or message.", 400)
    if len(clean_message) > cfg.max_input_length:
        raise OrchestratorError(
            "MESSAGE_TOO_LONG",
            f"Message exceeds the maximum length of {cfg.max_input_length} characters.",
            400,
        )

    user_ctx: AIUserContext = build_user_context(db, user)

    if not _rate_limiter.check_and_record(user_ctx.user_id, cfg.rate_limit_per_minute):
        raise OrchestratorError(
            "RATE_LIMITED",
            "Too many AI requests in a short period. Please wait a moment and try again.",
            429,
        )

    is_new_conversation = False
    if conversation_id:
        conv = get_conversation(db, conversation_id, user_ctx.user_id)
        if not conv:
            raise OrchestratorError("CONVERSATION_NOT_FOUND", "Conversation not found.", 404)
    else:
        conv = create_conversation(db, user_ctx.user_id, title=clean_message[:80])
        conversation_id = conv["conversation_id"]
        is_new_conversation = True

    history = get_messages(db, conversation_id, user_ctx.user_id, limit=cfg.max_history_messages)
    if not is_new_conversation and (conv.get("title") in (None, "", "New Conversation")) and not history:
        update_conversation_title(db, conversation_id, user_ctx.user_id, clean_message[:80])

    converse_messages = _build_converse_history(history, clean_message)
    system_prompt = build_system_prompt(user_ctx)
    tool_registry = registry or build_default_registry()
    tool_config = tool_registry.get_authorized_tool_specs(user_ctx)
    bedrock = bedrock_service or BedrockService(config=cfg)

    request_started = time.perf_counter()
    total_bedrock_latency_ms = 0.0
    total_input_tokens = 0
    total_output_tokens = 0
    tool_call_traces: List[Dict[str, Any]] = []
    tool_outputs: List[Dict[str, Any]] = []
    tool_failures = 0
    permission_denials = 0
    final_text = ""

    for round_idx in range(cfg.max_tool_rounds):
        response, latency_ms = bedrock.converse(
            messages=converse_messages,
            system_prompt=system_prompt,
            tool_config=tool_config,
        )
        total_bedrock_latency_ms += latency_ms
        usage = response.get("usage") or {}
        total_input_tokens += int(usage.get("inputTokens") or 0)
        total_output_tokens += int(usage.get("outputTokens") or 0)

        output = response.get("output") or {}
        assistant_msg = output.get("message")
        if not isinstance(assistant_msg, dict) or not isinstance(assistant_msg.get("content"), list):
            raise BedrockError(
                code="BEDROCK_MALFORMED_RESPONSE",
                user_message="Received a malformed response from the AI service.",
                status_code=502,
                detail="invalid_output_message",
            )

        tool_uses = _extract_tool_uses(assistant_msg)
        if not tool_uses:
            final_text = _extract_text_from_message(assistant_msg)
            break

        converse_messages.append(assistant_msg)
        tool_result_blocks: List[Dict[str, Any]] = []

        for tool_use in tool_uses:
            tool_use_id = str(tool_use.get("toolUseId") or "")
            tool_name = str(tool_use.get("name") or "")
            tool_input = tool_use.get("input") or {}
            if not tool_use_id or not tool_name:
                tool_failures += 1
                continue

            try:
                result = tool_registry.execute(
                    tool_name=tool_name,
                    arguments=tool_input,
                    db=db,
                    user_ctx=user_ctx,
                    config=cfg,
                )
                tool_outputs.append(result)
                meta = result.get("_meta") or {}
                tool_call_traces.append(
                    {
                        "tool_name": tool_name,
                        "status": "ok",
                        "record_count": meta.get("record_count", 0),
                        "duration_ms": meta.get("duration_ms", 0.0),
                    }
                )
                tool_result_blocks.append(
                    {
                        "toolResult": {
                            "toolUseId": tool_use_id,
                            "content": [{"json": _compact_tool_payload(result)}],
                            "status": "success",
                        }
                    }
                )
            except PermissionDeniedError as exc:
                permission_denials += 1
                tool_call_traces.append({"tool_name": tool_name, "status": "denied", "record_count": 0, "duration_ms": 0.0})
                tool_result_blocks.append(
                    {
                        "toolResult": {
                            "toolUseId": tool_use_id,
                            "content": [{"text": exc.message}],
                            "status": "error",
                        }
                    }
                )
            except (UnknownToolError, SchemaValidationError) as exc:
                tool_failures += 1
                tool_call_traces.append({"tool_name": tool_name, "status": "invalid", "record_count": 0, "duration_ms": 0.0})
                tool_result_blocks.append(
                    {
                        "toolResult": {
                            "toolUseId": tool_use_id,
                            "content": [{"text": f"Tool call rejected: {exc}"}],
                            "status": "error",
                        }
                    }
                )
            except PyMongoError as exc:
                tool_failures += 1
                logger.error("Database failure in AI tool '%s': %s", tool_name, type(exc).__name__)
                tool_call_traces.append({"tool_name": tool_name, "status": "db_error", "record_count": 0, "duration_ms": 0.0})
                tool_result_blocks.append(
                    {
                        "toolResult": {
                            "toolUseId": tool_use_id,
                            "content": [{"text": "Unable to retrieve CRM records right now due to a database error."}],
                            "status": "error",
                        }
                    }
                )
            except Exception as exc:
                tool_failures += 1
                logger.error("Unexpected failure in AI tool '%s': %s", tool_name, type(exc).__name__)
                tool_call_traces.append({"tool_name": tool_name, "status": "error", "record_count": 0, "duration_ms": 0.0})
                tool_result_blocks.append(
                    {
                        "toolResult": {
                            "toolUseId": tool_use_id,
                            "content": [{"text": "Unable to execute this CRM query."}],
                            "status": "error",
                        }
                    }
                )

        if not tool_result_blocks:
            raise BedrockError(
                code="BEDROCK_MALFORMED_RESPONSE",
                user_message="Received invalid tool calls from the AI service.",
                status_code=502,
                detail="empty_tool_results",
            )
        converse_messages.append({"role": "user", "content": tool_result_blocks})
    else:
        # Tool-round limit reached: perform one final synthesis call without tools.
        try:
            final_resp, latency_ms = bedrock.converse(
                messages=converse_messages,
                system_prompt=system_prompt + "\n\nTool call budget reached. Summarize what you have gathered so far clearly and concisely without requesting more tools.",
                tool_config=None,
            )
            total_bedrock_latency_ms += latency_ms
            usage = final_resp.get("usage") or {}
            total_input_tokens += int(usage.get("inputTokens") or 0)
            total_output_tokens += int(usage.get("outputTokens") or 0)
            final_text = _extract_text_from_message((final_resp.get("output") or {}).get("message") or {})
        except BedrockError:
            final_text = ""

        if not final_text:
            final_text = (
                "I reached the maximum number of lookup steps for this request. "
                "Please narrow your question (for example, by customer, project, or date range) and try again."
            )

    if not final_text:
        final_text = "I was unable to generate an answer from the available CRM data."

    total_duration_ms = round((time.perf_counter() - request_started) * 1000.0, 2)
    telemetry = {
        "duration_ms": total_duration_ms,
        "bedrock_latency_ms": round(total_bedrock_latency_ms, 2),
        "input_tokens": total_input_tokens,
        "output_tokens": total_output_tokens,
        "tool_calls_count": len(tool_call_traces),
        "tool_failures": tool_failures,
        "permission_denials": permission_denials,
        "model_id": cfg.bedrock_model_id,
        "region": cfg.aws_region,
        "read_only": cfg.read_only,
    }

    append_message(
        db,
        conversation_id=conversation_id,
        user_id=user_ctx.user_id,
        role="user",
        content=clean_message,
    )

    preliminary = format_chat_response(
        conversation_id=conversation_id,
        message_id="pending",
        text=final_text,
        tool_outputs=tool_outputs,
        metadata=telemetry,
    )

    saved_assistant = append_message(
        db,
        conversation_id=conversation_id,
        user_id=user_ctx.user_id,
        role="assistant",
        content=final_text,
        components=preliminary["response"]["components"],
        sources=preliminary["sources"],
        tool_calls=tool_call_traces,
        response_metadata=preliminary["metadata"],
    )

    preliminary["message_id"] = saved_assistant["message_id"]
    logger.info(
        "ai_chat_completed user_id=%s conv=%s tools=%s failures=%s denials=%s duration_ms=%s",
        user_ctx.user_id,
        conversation_id,
        len(tool_call_traces),
        tool_failures,
        permission_denials,
        total_duration_ms,
    )
    return preliminary
