"""Response formatter for building safe, validated structured UI payloads."""

from datetime import datetime, timezone
from typing import Any, Dict, List

from ai.schemas import validate_ui_components


def format_chat_response(
    *,
    conversation_id: str,
    message_id: str,
    text: str,
    tool_outputs: List[Dict[str, Any]],
    metadata: Dict[str, Any],
) -> Dict[str, Any]:
    """Assemble the final /api/ai/chat response contract."""
    raw_components: List[Dict[str, Any]] = []
    sources: List[Dict[str, Any]] = []
    seen_sources = set()

    for result in tool_outputs:
        for comp in result.get("ui_components") or []:
            raw_components.append(comp)
        for src in result.get("sources") or []:
            key = (src.get("module"), src.get("description"))
            if key not in seen_sources:
                seen_sources.add(key)
                sources.append(
                    {
                        "module": str(src.get("module") or "crm"),
                        "description": str(src.get("description") or "CRM records"),
                        "record_count": int(src.get("record_count") or 0),
                    }
                )

    validated_components = validate_ui_components(raw_components)
    generated_at = datetime.now(timezone.utc).isoformat()

    return {
        "success": True,
        "conversation_id": conversation_id,
        "message_id": message_id,
        "response": {
            "text": text,
            "components": validated_components,
        },
        "sources": sources,
        "metadata": {
            "data_source": "live_crm",
            "generated_at": generated_at,
            **metadata,
        },
    }
