"""Failure classification never grants permission to bypass authentication."""

import re
from collections.abc import Mapping

import httpx
import requests
from kombu.exceptions import OperationalError as BrokerOperationalError
from redis.exceptions import (AuthenticationError, AuthorizationError,
                              ConnectionError as RedisConnectionError, TimeoutError as RedisTimeoutError)
from sqlalchemy.exc import DBAPIError, OperationalError

from app.crawler.contracts import ErrorCategory


def is_transient_infrastructure_error(error: Exception) -> bool:
    """Only transport/availability failures qualify for the task retry budget.

    SQLSTATE and SQLite error codes take precedence over OperationalError's
    broad class: missing relations, bad credentials and bad SQL are not outages.
    Drivers without structured codes still get a bounded OperationalError retry.
    """
    if isinstance(error, (AuthenticationError, AuthorizationError)):
        return False
    if isinstance(error, (RedisConnectionError, RedisTimeoutError, BrokerOperationalError)):
        return True
    if not isinstance(error, DBAPIError):
        return False
    original = error.orig
    state = getattr(original, "sqlstate", None) or getattr(original, "pgcode", None)
    if state:
        return state.startswith("08") or state in {"40001", "40P01", "53300", "57P01", "57P02", "57P03"}
    sqlite_code = getattr(original, "sqlite_errorcode", None)
    if sqlite_code is not None:
        # Strip extended result bits; SQLITE_BUSY and SQLITE_LOCKED are transient.
        return sqlite_code & 0xFF in {5, 6}
    return isinstance(error, OperationalError) or error.connection_invalidated


def is_task_infrastructure_error(error: Exception) -> bool:
    """Include pre-DBAPI socket failures only at durable DB/task boundaries.

    Upstream fetchers also raise built-in connection and timeout exceptions;
    callers must not use this broader classifier around a source fetch.
    """
    return isinstance(error, (ConnectionError, TimeoutError)) or is_transient_infrastructure_error(error)


class CrawlError(RuntimeError):
    def __init__(self, category: ErrorCategory, message: str, *, retryable: bool = False,
                 retry_after: str | None = None, blocked: bool = False):
        super().__init__(message)
        self.category, self.retryable = category, retryable
        self.retry_after, self.blocked = retry_after, blocked


def response_error(status: int, body: bytes, headers: Mapping[str, str]) -> CrawlError | None:
    if status in (401, 403):
        return CrawlError(ErrorCategory.AUTH, f"HTTP {status}: human authorization required", blocked=True)
    text = body[:131072].decode("utf-8", errors="replace")
    if re.search(r"验证码|访问验证|人机验证|g-recaptcha|hcaptcha|\bcaptcha\b", text, re.I):
        return CrawlError(ErrorCategory.CAPTCHA, "Human verification challenge detected", blocked=True)
    retry_after = next((str(v) for k, v in headers.items() if k.lower() == "retry-after"), None)
    if status == 429:
        return CrawlError(ErrorCategory.RATE_LIMIT, "HTTP 429: upstream rate limit", retryable=True,
                          retry_after=retry_after)
    if 500 <= status <= 599:
        return CrawlError(ErrorCategory.SERVER, f"HTTP {status}: upstream server failure", retryable=True,
                          retry_after=retry_after)
    if not 200 <= status < 300:
        return CrawlError(ErrorCategory.HTTP, f"HTTP {status}: terminal HTTP response")
    return None


def exception_error(error: Exception) -> CrawlError:
    if isinstance(error, CrawlError):
        return error
    if isinstance(error, (TimeoutError, httpx.TimeoutException, requests.Timeout)):
        return CrawlError(ErrorCategory.TIMEOUT, "Upstream request timed out", retryable=True)
    if isinstance(error, (ConnectionError, httpx.NetworkError, httpx.RemoteProtocolError, requests.ConnectionError)):
        return CrawlError(ErrorCategory.TRANSPORT, "Upstream transport failed", retryable=True)
    # Exception text can contain request credentials or entire response payloads.
    return CrawlError(ErrorCategory.INTERNAL, f"Unexpected {type(error).__name__}")
