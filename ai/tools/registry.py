"""Fixed allowlisted AI tool registry with strict schema and permission checks."""

from dataclasses import dataclass
import logging
import time
from typing import Any, Callable, Dict, List, Optional

from ai.config import AIConfig, get_ai_config
from ai.permissions import AIUserContext, PermissionDeniedError, check_tool_permission
from ai.schemas import SchemaValidationError, validate_tool_arguments

logger = logging.getLogger("corevian.ai.tools")


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    module: str
    required_permission: str
    input_schema: Dict[str, Any]
    handler: Callable[..., Dict[str, Any]]
    read_only: bool = True

    def to_bedrock_spec(self) -> Dict[str, Any]:
        return {
            "toolSpec": {
                "name": self.name,
                "description": self.description,
                "inputSchema": {
                    "json": {
                        "type": "object",
                        "properties": self.input_schema.get("properties") or {},
                        "required": self.input_schema.get("required") or [],
                    }
                },
            }
        }


class UnknownToolError(ValueError):
    """Raised when the model requests a tool not in the allowlist."""


class ToolRegistry:
    """Allowlisted registry of read-only CRM tools."""

    def __init__(self):
        self._tools: Dict[str, ToolDefinition] = {}

    def register(self, tool: ToolDefinition) -> None:
        if not tool.read_only:
            raise ValueError(f"Tool '{tool.name}' must be read_only=True.")
        if tool.name in self._tools:
            raise ValueError(f"Duplicate tool registration: '{tool.name}'.")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Optional[ToolDefinition]:
        return self._tools.get(name)

    def list_tools(self) -> List[ToolDefinition]:
        return list(self._tools.values())

    def get_authorized_tool_specs(self, user_ctx: AIUserContext) -> Dict[str, Any]:
        tools = [
            t.to_bedrock_spec()
            for t in self._tools.values()
            if user_ctx.has_permission(t.required_permission)
        ]
        return {"tools": tools}

    def execute(
        self,
        *,
        tool_name: str,
        arguments: Any,
        db: Any,
        user_ctx: AIUserContext,
        config: Optional[AIConfig] = None,
    ) -> Dict[str, Any]:
        cfg = config or get_ai_config()
        tool = self._tools.get(tool_name)
        if tool is None:
            raise UnknownToolError(f"Tool '{tool_name}' is not registered.")

        if cfg.read_only and not tool.read_only:
            raise PermissionDeniedError(tool.module, "Write tools are disabled.")

        # Re-validate permissions on every single tool invocation.
        check_tool_permission(user_ctx, tool.required_permission, tool.module)

        validated_args = validate_tool_arguments(tool.input_schema, arguments)

        started = time.perf_counter()
        result = tool.handler(
            db=db,
            user_ctx=user_ctx,
            args=validated_args,
            limit=cfg.max_result_records,
        )
        duration_ms = round((time.perf_counter() - started) * 1000.0, 2)

        record_count = sum(
            int(src.get("record_count") or 0) for src in (result.get("sources") or [])
        )
        if cfg.log_tool_usage:
            logger.info(
                "ai_tool_executed tool=%s module=%s user_id=%s records=%s duration_ms=%s",
                tool.name,
                tool.module,
                user_ctx.user_id,
                record_count,
                duration_ms,
            )

        result["_meta"] = {
            "tool_name": tool.name,
            "module": tool.module,
            "duration_ms": duration_ms,
            "record_count": record_count,
        }
        return result


__all__ = [
    "PermissionDeniedError",
    "SchemaValidationError",
    "ToolDefinition",
    "ToolRegistry",
    "UnknownToolError",
]
