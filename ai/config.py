"""Environment-driven configuration for Corevian AI CRM."""

from dataclasses import dataclass
import os


def _parse_bool(value, default=False):
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value, default, minimum=1, maximum=None):
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    if parsed < minimum:
        parsed = minimum
    if maximum is not None and parsed > maximum:
        parsed = maximum
    return parsed


def _parse_float(value, default, minimum=0.0, maximum=1.0):
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = default
    if parsed < minimum:
        parsed = minimum
    if parsed > maximum:
        parsed = maximum
    return parsed


@dataclass(frozen=True)
class AIConfig:
    ai_enabled: bool
    aws_region: str
    bedrock_model_id: str
    max_tokens: int
    temperature: float
    max_tool_rounds: int
    max_history_messages: int
    max_result_records: int
    read_only: bool
    log_tool_usage: bool
    max_input_length: int
    bedrock_connect_timeout: int
    bedrock_read_timeout: int
    bedrock_max_attempts: int
    retention_days: int
    rate_limit_per_minute: int


def get_ai_config() -> AIConfig:
    """Load AI configuration from environment variables with safe defaults."""
    return AIConfig(
        ai_enabled=_parse_bool(os.getenv("AI_ENABLED"), default=False),
        aws_region=(os.getenv("AWS_REGION") or "ap-south-1").strip(),
        bedrock_model_id=(
            os.getenv("BEDROCK_MODEL_ID") or "in.anthropic.claude-sonnet-5"
        ).strip(),
        max_tokens=_parse_int(os.getenv("AI_MAX_TOKENS"), 2048, minimum=128, maximum=8192),
        temperature=_parse_float(os.getenv("AI_TEMPERATURE"), 0.2, minimum=0.0, maximum=1.0),
        max_tool_rounds=_parse_int(os.getenv("AI_MAX_TOOL_ROUNDS"), 5, minimum=1, maximum=10),
        max_history_messages=_parse_int(
            os.getenv("AI_MAX_HISTORY_MESSAGES"), 20, minimum=2, maximum=50
        ),
        max_result_records=_parse_int(
            os.getenv("AI_MAX_RESULT_RECORDS"), 25, minimum=1, maximum=50
        ),
        read_only=_parse_bool(os.getenv("AI_READ_ONLY"), default=True),
        log_tool_usage=_parse_bool(os.getenv("AI_LOG_TOOL_USAGE"), default=True),
        max_input_length=_parse_int(
            os.getenv("AI_MAX_INPUT_LENGTH"), 2000, minimum=50, maximum=8000
        ),
        bedrock_connect_timeout=_parse_int(
            os.getenv("AI_BEDROCK_CONNECT_TIMEOUT"), 5, minimum=1, maximum=30
        ),
        bedrock_read_timeout=_parse_int(
            os.getenv("AI_BEDROCK_READ_TIMEOUT"), 90, minimum=5, maximum=300
        ),
        bedrock_max_attempts=_parse_int(
            os.getenv("AI_BEDROCK_MAX_ATTEMPTS"), 3, minimum=1, maximum=5
        ),
        retention_days=_parse_int(os.getenv("AI_RETENTION_DAYS"), 90, minimum=1, maximum=3650),
        rate_limit_per_minute=_parse_int(
            os.getenv("AI_RATE_LIMIT_PER_MINUTE"), 30, minimum=1, maximum=300
        ),
    )
