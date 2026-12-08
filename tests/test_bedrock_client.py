"""Tests for Amazon Bedrock client initialization, config, and error mapping."""

from unittest.mock import MagicMock

from botocore.exceptions import (
    ClientError,
    ConnectTimeoutError,
    EndpointConnectionError,
    NoCredentialsError,
    ReadTimeoutError,
)
import pytest

from ai.bedrock_client import (
    BedrockError,
    BedrockService,
    get_bedrock_client,
    reset_bedrock_client_cache,
)
from ai.config import get_ai_config


def test_bedrock_client_initialization_and_reuse(monkeypatch):
    reset_bedrock_client_cache()
    monkeypatch.setenv("AWS_REGION", "ap-south-1")
    monkeypatch.setenv("BEDROCK_MODEL_ID", "in.anthropic.claude-sonnet-5")
    monkeypatch.setenv("AI_BEDROCK_CONNECT_TIMEOUT", "5")
    monkeypatch.setenv("AI_BEDROCK_READ_TIMEOUT", "90")
    monkeypatch.setenv("AI_BEDROCK_MAX_ATTEMPTS", "3")

    calls = []

    def fake_boto_client(service_name, region_name=None, config=None):
        calls.append((service_name, region_name, config))
        return MagicMock()

    monkeypatch.setattr("ai.bedrock_client.boto3.client", fake_boto_client)

    cfg = get_ai_config()
    c1 = get_bedrock_client(cfg)
    c2 = get_bedrock_client(cfg)

    assert c1 is c2
    assert len(calls) == 1
    service_name, region_name, botocore_cfg = calls[0]
    assert service_name == "bedrock-runtime"
    assert region_name == "ap-south-1"
    assert botocore_cfg.connect_timeout == 5
    assert botocore_cfg.read_timeout == 90
    assert botocore_cfg.retries == {"max_attempts": 3, "mode": "standard"}


def test_bedrock_converse_passes_model_and_config(monkeypatch):
    monkeypatch.setenv("BEDROCK_MODEL_ID", "in.anthropic.claude-sonnet-5")
    monkeypatch.setenv("AI_MAX_TOKENS", "1024")
    monkeypatch.setenv("AI_TEMPERATURE", "0.2")

    fake_client = MagicMock()
    fake_client.converse.return_value = {
        "output": {"message": {"role": "assistant", "content": [{"text": "Hello"}]}},
        "stopReason": "end_turn",
        "usage": {"inputTokens": 10, "outputTokens": 5},
    }

    service = BedrockService(client=fake_client, config=get_ai_config())
    resp, latency_ms = service.converse(
        messages=[{"role": "user", "content": [{"text": "Hi"}]}],
        system_prompt="System prompt",
        tool_config={"tools": [{"toolSpec": {"name": "get_sales_overview"}}]},
    )

    assert resp["stopReason"] == "end_turn"
    assert latency_ms >= 0
    kwargs = fake_client.converse.call_args.kwargs
    assert kwargs["modelId"] == "in.anthropic.claude-sonnet-5"
    assert kwargs["inferenceConfig"]["maxTokens"] == 1024
    assert kwargs["inferenceConfig"]["temperature"] == 0.2
    assert "toolConfig" in kwargs


@pytest.mark.parametrize(
    "exc,expected_code,expected_status",
    [
        (NoCredentialsError(), "BEDROCK_CREDENTIALS_MISSING", 503),
        (ReadTimeoutError(endpoint_url="https://bedrock.ap-south-1.amazonaws.com"), "BEDROCK_TIMEOUT", 504),
        (ConnectTimeoutError(endpoint_url="https://bedrock.ap-south-1.amazonaws.com"), "BEDROCK_TIMEOUT", 504),
        (EndpointConnectionError(endpoint_url="https://bedrock.ap-south-1.amazonaws.com"), "BEDROCK_NETWORK_ERROR", 503),
        (
            ClientError({"Error": {"Code": "AccessDeniedException", "Message": "Denied"}}, "Converse"),
            "BEDROCK_ACCESS_DENIED",
            503,
        ),
        (
            ClientError({"Error": {"Code": "ThrottlingException", "Message": "Rate exceeded"}}, "Converse"),
            "BEDROCK_THROTTLED",
            429,
        ),
        (
            ClientError({"Error": {"Code": "ValidationException", "Message": "Invalid model identifier"}}, "Converse"),
            "BEDROCK_INVALID_MODEL",
            503,
        ),
        (
            ClientError({"Error": {"Code": "ResourceNotFoundException", "Message": "Not found"}}, "Converse"),
            "BEDROCK_MODEL_UNAVAILABLE",
            503,
        ),
    ],
)
def test_bedrock_error_mapping(exc, expected_code, expected_status):
    fake_client = MagicMock()
    fake_client.converse.side_effect = exc
    service = BedrockService(client=fake_client, config=get_ai_config())

    with pytest.raises(BedrockError) as err_info:
        service.converse(messages=[], system_prompt="sys")

    assert err_info.value.code == expected_code
    assert err_info.value.status_code == expected_status
    assert "AWS" not in err_info.value.user_message or "credentials" in err_info.value.user_message.lower() or "AI" in err_info.value.user_message


def test_bedrock_malformed_response():
    fake_client = MagicMock()
    fake_client.converse.return_value = {"unexpected": True}
    service = BedrockService(client=fake_client, config=get_ai_config())

    with pytest.raises(BedrockError) as err_info:
        service.converse(messages=[], system_prompt="sys")

    assert err_info.value.code == "BEDROCK_MALFORMED_RESPONSE"
    assert err_info.value.status_code == 502
