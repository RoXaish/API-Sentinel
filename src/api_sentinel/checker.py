"""HTTP health check engine for API Sentinel."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime

import requests

from api_sentinel import __version__
from api_sentinel.config import EndpointConfig

logger = logging.getLogger("api_sentinel.checker")

USER_AGENT = f"API-Sentinel/{__version__}"


@dataclass(frozen=True, slots=True)
class CheckResult:
    """Result of a single HTTP endpoint health check."""

    endpoint_id: str
    checked_at: str
    status_code: int | None
    response_time_ms: float | None
    is_up: bool
    error_type: str | None = None
    error_message: str | None = None


def utc_now_iso() -> str:
    """Return current UTC timestamp formatted as ISO-8601 with Z suffix."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _classify_connection_error(exc: requests.exceptions.ConnectionError) -> tuple[str, str]:
    """Return a sanitized error type and message for connection failures."""
    text = str(exc).lower()
    if "nameresolutionerror" in text or "getaddrinfo" in text or "failed to resolve" in text:
        return "DNSError", "DNS resolution failed"
    if "connectionrefused" in text or "actively refused" in text:
        return "ConnectionRefused", "Connection refused by target host"
    return "ConnectionError", "Connection to target host failed"


def check_endpoint(
    endpoint: EndpointConfig,
    session: requests.Session | None = None,
) -> CheckResult:
    """Execute a single HTTP health check against a configured public endpoint.

    Redirects are disabled, TLS verification is enforced, and response bodies
    are never downloaded or stored. The request uses ``stream=True`` so only the
    status line and headers are read; ``response_time_ms`` therefore measures
    time-to-first-response-headers, not full body transfer.
    """
    checked_at = utc_now_iso()
    requester = session if session is not None else requests
    headers = {"User-Agent": USER_AGENT}

    start = time.perf_counter()
    try:
        response = requester.request(
            method=endpoint.method,
            url=endpoint.url,
            timeout=endpoint.timeout_seconds,
            allow_redirects=False,
            verify=True,
            headers=headers,
            stream=True,
        )
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        status_code = int(response.status_code)
        response.close()

        is_up = status_code in endpoint.expected_statuses
        if is_up:
            return CheckResult(
                endpoint_id=endpoint.id,
                checked_at=checked_at,
                status_code=status_code,
                response_time_ms=elapsed_ms,
                is_up=True,
            )

        expected_str = ", ".join(str(code) for code in endpoint.expected_statuses)
        return CheckResult(
            endpoint_id=endpoint.id,
            checked_at=checked_at,
            status_code=status_code,
            response_time_ms=elapsed_ms,
            is_up=False,
            error_type="UnexpectedStatus",
            error_message=f"HTTP {status_code} (expected {expected_str})",
        )

    except requests.exceptions.Timeout:
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        return CheckResult(
            endpoint_id=endpoint.id,
            checked_at=checked_at,
            status_code=None,
            response_time_ms=elapsed_ms,
            is_up=False,
            error_type="Timeout",
            error_message=f"Request timed out after {endpoint.timeout_seconds}s",
        )
    except requests.exceptions.SSLError:
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        return CheckResult(
            endpoint_id=endpoint.id,
            checked_at=checked_at,
            status_code=None,
            response_time_ms=elapsed_ms,
            is_up=False,
            error_type="TLSError",
            error_message="TLS certificate verification failed",
        )
    except requests.exceptions.ConnectionError as exc:
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        error_type, error_message = _classify_connection_error(exc)
        return CheckResult(
            endpoint_id=endpoint.id,
            checked_at=checked_at,
            status_code=None,
            response_time_ms=elapsed_ms,
            is_up=False,
            error_type=error_type,
            error_message=error_message,
        )
    except requests.exceptions.RequestException as exc:
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        return CheckResult(
            endpoint_id=endpoint.id,
            checked_at=checked_at,
            status_code=None,
            response_time_ms=elapsed_ms,
            is_up=False,
            error_type=type(exc).__name__,
            error_message="HTTP request failed",
        )


def check_endpoints(endpoints: tuple[EndpointConfig, ...] | list[EndpointConfig]) -> list[CheckResult]:
    """Sequentially check all enabled endpoints, continuing on individual failures."""
    results: list[CheckResult] = []
    with requests.Session() as session:
        for endpoint in endpoints:
            if not endpoint.enabled:
                logger.info("Skipping disabled endpoint: %s", endpoint.id)
                continue

            result = check_endpoint(endpoint, session=session)
            status_label = "UP" if result.is_up else "FAIL"
            logger.info(
                "Checked %s -> %s (status=%s, time=%sms)",
                endpoint.id,
                status_label,
                result.status_code,
                result.response_time_ms,
            )
            results.append(result)
    return results
