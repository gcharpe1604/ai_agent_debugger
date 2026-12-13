"""AWS helpers shared by the Bedrock adapter (`bedrock_converse.py`): the bedrock-runtime client
and the mapping of boto3/botocore failures to provider error kinds.

Moved unchanged from the removed one-call `bedrock_provider.py`. The key is read by boto3
(`AWS_BEARER_TOKEN_BEDROCK`, else the default credential chain); nothing here reads, logs or
stores it, and an error carries its kind and the AWS error code only.
"""

from __future__ import annotations

from .provider import ProviderErrorKind

CONNECT_TIMEOUT_S = 10
# The first call with a new schema compiles a grammar for up to ~90 s (AWS docs
# advise a read timeout of at least 120 s).
MIN_READ_TIMEOUT_S = 120.0

_ERROR_KINDS: dict[str, ProviderErrorKind] = {
    "ThrottlingException": "rate_limited",
    "TooManyRequestsException": "rate_limited",
    "ModelTimeoutException": "timeout",
    "ServiceUnavailableException": "unavailable",
    "InternalServerException": "unavailable",
    "ModelNotReadyException": "unavailable",
    "AccessDeniedException": "auth",
    "UnrecognizedClientException": "auth",
    "ExpiredTokenException": "auth",
    "InvalidSignatureException": "auth",
    # ValidationException, ResourceNotFoundException, ModelErrorException and
    # anything unknown: "bad_response" (default below).
}


def error_kind(error: BaseException) -> tuple[ProviderErrorKind, str]:
    """(kind, AWS error code or exception class name) for a boto3/botocore failure."""
    from botocore.exceptions import (
        ClientError,
        ConnectionClosedError,
        ConnectTimeoutError,
        EndpointConnectionError,
        NoCredentialsError,
        ReadTimeoutError,
        TokenRetrievalError,
    )

    if isinstance(error, ClientError):
        code = str(error.response.get("Error", {}).get("Code", "")) or "ClientError"
        return _ERROR_KINDS.get(code, "bad_response"), code
    name = type(error).__name__
    if isinstance(error, (ReadTimeoutError, ConnectTimeoutError)):
        return "timeout", name
    if isinstance(error, (EndpointConnectionError, ConnectionClosedError)):
        return "unavailable", name
    if isinstance(error, (NoCredentialsError, TokenRetrievalError)):
        return "auth", name
    return "bad_response", name


def make_client(region: str, read_timeout_s: float):
    import boto3
    from botocore.config import Config

    config = Config(
        connect_timeout=CONNECT_TIMEOUT_S,
        read_timeout=max(read_timeout_s, MIN_READ_TIMEOUT_S),
        # The loop owns retries (one retry on a transient kind); botocore does none.
        retries={"total_max_attempts": 1, "mode": "standard"},
    )
    return boto3.client("bedrock-runtime", region_name=region, config=config)
