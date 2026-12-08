"""Reusable Amazon Bedrock Runtime client using the Converse API."""

import logging
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import boto3
from botocore.config import Config
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    ConnectTimeoutError,
    EndpointConnectionError,
    NoCredentialsError,
    PartialCredentialsError,
    ReadTimeoutError,
)

from ai.config import AIConfig, get_ai_config

logger = logging.getLogger("corevian.ai.bedrock")


class BedrockError(Exception):
    """Safe, structured Bedrock error suitable for API error mapping."""

    def __init__(
        self,
        code: str,
        user_message: str,
        status_code: int = 503,
        retryable: bool = False,
        detail: str = "",
    ):
        super().__init__(user_message)
        self.code = code
        self.user_message = user_message
        self.status_code = status_code
        self.retryable = retryable
        self.detail = detail


_client_lock = threading.Lock()
_client_cache: Dict[Tuple[str, int, int, int], Any] = {}


def get_bedrock_client(config: Optional[AIConfig] = None):
    """Return a cached boto3 bedrock-runtime client for the configured region."""
    cfg = config or get_ai_config()
    cache_key = (
        cfg.aws_region,
        cfg.bedrock_connect_timeout,
        cfg.bedrock_read_timeout,
        cfg.bedrock_max_attempts,
    )
    with _client_lock:
        client = _client_cache.get(cache_key)
        if client is None:
            boto_config = Config(
                connect_timeout=cfg.bedrock_connect_timeout,
                read_timeout=cfg.bedrock_read_timeout,
                retries={
                    "max_attempts": cfg.bedrock_max_attempts,
                    "mode": "standard",
                },
            )
            client = boto3.client(
                "bedrock-runtime",
                region_name=cfg.aws_region,
                config=boto_config,
            )
            _client_cache[cache_key] = client
        return client


def reset_bedrock_client_cache():
    """Clear cached clients (primarily for automated tests)."""
    with _client_lock:
        _client_cache.clear()


def _map_client_error(exc: ClientError) -> BedrockError:
    err = exc.response.get("Error") or {}
    aws_code = err.get("Code", "UnknownClientError")
    aws_message = str(err.get("Message", ""))

    if aws_code in {"ThrottlingException", "TooManyRequestsException", "ServiceQuotaExceededException"}:
        return BedrockError(
            code="BEDROCK_THROTTLED",
            user_message="Corevian AI is temporarily busy. Please try again in a few moments.",
            status_code=429,
            retryable=True,
            detail=aws_code,
        )
    if aws_code in {"AccessDeniedException", "UnrecognizedClientException", "InvalidSignatureException", "ExpiredTokenException"}:
        return BedrockError(
            code="BEDROCK_ACCESS_DENIED",
            user_message="AI service authorization is not configured or denied for this environment.",
            status_code=503,
            retryable=False,
            detail=aws_code,
        )
    if aws_code in {"ResourceNotFoundException", "ModelNotReadyException"}:
        return BedrockError(
            code="BEDROCK_MODEL_UNAVAILABLE",
            user_message="The configured AI model or inference profile is currently unavailable.",
            status_code=503,
            retryable=False,
            detail=aws_code,
        )
    if aws_code == "ValidationException":
        lower_msg = aws_message.lower()
        if "model" in lower_msg or "inference profile" in lower_msg or "identifier" in lower_msg:
            return BedrockError(
                code="BEDROCK_INVALID_MODEL",
                user_message="The configured AI model or inference profile is invalid for this region.",
                status_code=503,
                retryable=False,
                detail=aws_code,
            )
        return BedrockError(
            code="BEDROCK_VALIDATION_ERROR",
            user_message="Unable to process the AI request payload.",
            status_code=400,
            retryable=False,
            detail=aws_code,
        )
    if aws_code in {"ServiceUnavailableException", "InternalServerException", "ModelTimeoutException"}:
        return BedrockError(
            code="BEDROCK_SERVICE_UNAVAILABLE",
            user_message="The AI service is temporarily unavailable. Please retry shortly.",
            status_code=503,
            retryable=True,
            detail=aws_code,
        )
    return BedrockError(
        code="BEDROCK_ERROR",
        user_message="The AI service encountered an unexpected error.",
        status_code=503,
        retryable=False,
        detail=aws_code,
    )


class BedrockService:
    """Thin wrapper around Amazon Bedrock Converse API with safe error handling."""

    def __init__(self, client=None, config: Optional[AIConfig] = None):
        self.config = config or get_ai_config()
        self._client = client

    @property
    def client(self):
        if self._client is None:
            self._client = get_bedrock_client(self.config)
        return self._client

    def converse(
        self,
        messages: List[Dict[str, Any]],
        system_prompt: str,
        tool_config: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Dict[str, Any], float]:
        """Invoke Bedrock Converse API and return (response_dict, latency_ms)."""
        request_kwargs: Dict[str, Any] = {
            "modelId": self.config.bedrock_model_id,
            "messages": messages,
            "system": [{"text": system_prompt}],
            "inferenceConfig": {
                "maxTokens": self.config.max_tokens,
                "temperature": self.config.temperature,
            },
        }
        if tool_config and tool_config.get("tools"):
            request_kwargs["toolConfig"] = tool_config

        started = time.perf_counter()
        try:
            response = self.client.converse(**request_kwargs)
        except (NoCredentialsError, PartialCredentialsError) as exc:
            logger.warning("Bedrock credentials unavailable: %s", type(exc).__name__)
            raise BedrockError(
                code="BEDROCK_CREDENTIALS_MISSING",
                user_message="AI service credentials are not configured in this environment.",
                status_code=503,
                retryable=False,
                detail=type(exc).__name__,
            ) from exc
        except (ReadTimeoutError, ConnectTimeoutError) as exc:
            logger.warning("Bedrock request timed out: %s", type(exc).__name__)
            raise BedrockError(
                code="BEDROCK_TIMEOUT",
                user_message="The AI service timed out while generating a response. Please try again.",
                status_code=504,
                retryable=True,
                detail=type(exc).__name__,
            ) from exc
        except EndpointConnectionError as exc:
            logger.warning("Bedrock endpoint unreachable: %s", type(exc).__name__)
            raise BedrockError(
                code="BEDROCK_NETWORK_ERROR",
                user_message="Unable to reach the AI service right now. Please try again shortly.",
                status_code=503,
                retryable=True,
                detail=type(exc).__name__,
            ) from exc
        except ClientError as exc:
            mapped = _map_client_error(exc)
            logger.warning("Bedrock ClientError: %s (%s)", mapped.code, mapped.detail)
            raise mapped from exc
        except BotoCoreError as exc:
            logger.warning("Bedrock BotoCoreError: %s", type(exc).__name__)
            raise BedrockError(
                code="BEDROCK_ERROR",
                user_message="The AI service is temporarily unavailable.",
                status_code=503,
                retryable=True,
                detail=type(exc).__name__,
            ) from exc

        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        if not isinstance(response, dict) or "output" not in response:
            raise BedrockError(
                code="BEDROCK_MALFORMED_RESPONSE",
                user_message="Received an invalid response from the AI service.",
                status_code=502,
                retryable=False,
                detail="missing_output",
            )
        return response, latency_ms
