"""YAML configuration loading and strict validation for API Sentinel."""

from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

_ENDPOINT_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
_BLOCKED_HOSTNAMES = frozenset({"localhost", "localhost.localdomain", "ip6-localhost"})
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal")
_ALLOWED_SCHEMES = frozenset({"http", "https"})
_ALLOWED_METHODS = frozenset({"GET", "HEAD"})


class ConfigError(ValueError):
    """Raised when the YAML configuration is missing or invalid."""


@dataclass(frozen=True, slots=True)
class MonitorSettings:
    """Global monitoring settings."""

    check_interval_minutes: int = 30
    retention_days: int = 90
    stale_threshold_minutes: int = 75


@dataclass(frozen=True, slots=True)
class EndpointConfig:
    """Validated configuration for a single monitored public endpoint."""

    id: str
    name: str
    description: str
    url: str
    method: str = "GET"
    expected_statuses: tuple[int, ...] = (200,)
    timeout_seconds: int = 15
    failure_threshold: int = 2
    enabled: bool = True


@dataclass(frozen=True, slots=True)
class AppConfig:
    """Top-level validated application configuration."""

    settings: MonitorSettings
    endpoints: tuple[EndpointConfig, ...]


def _validate_public_url(raw_url: Any, endpoint_id: str) -> str:
    """Validate that a URL is public HTTP/HTTPS without embedded credentials.

    Note: Static URL validation reduces misconfiguration risk but does not provide
    complete SSRF protection against DNS rebinding. Automatic redirects are also
    disabled in the HTTP checker.
    """
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise ConfigError(f"Endpoint '{endpoint_id}': 'url' must be a non-empty string.")

    url = raw_url.strip()
    parsed = urlparse(url)

    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        raise ConfigError(
            f"Endpoint '{endpoint_id}': unsupported URL scheme '{parsed.scheme}'. "
            "Only http and https are allowed."
        )

    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ConfigError(
            f"Endpoint '{endpoint_id}': embedded credentials in URL are not allowed."
        )

    hostname = parsed.hostname
    if not hostname:
        raise ConfigError(f"Endpoint '{endpoint_id}': URL must contain a valid hostname.")

    lower_host = hostname.lower().rstrip(".")
    if lower_host in _BLOCKED_HOSTNAMES or any(
        lower_host.endswith(suffix) for suffix in _BLOCKED_SUFFIXES
    ):
        raise ConfigError(
            f"Endpoint '{endpoint_id}': local or internal hostname '{hostname}' is not allowed."
        )

    try:
        ip_obj = ipaddress.ip_address(lower_host)
    except ValueError:
        ip_obj = None
        # Reject alternative numeric host encodings (e.g. 2130706433, 0x7f000001,
        # 0177.0.0.1) that bypass the canonical IP check but still resolve to an
        # address. inet_aton performs numeric parsing only (no DNS lookup).
        try:
            packed = socket.inet_aton(lower_host)
        except OSError:
            packed = None
        if packed is not None:
            ip_obj = ipaddress.ip_address(socket.inet_ntoa(packed))

    if ip_obj is not None and (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        raise ConfigError(
            f"Endpoint '{endpoint_id}': private, loopback, or reserved IP '{hostname}' is not allowed."
        )

    return url


def _parse_int_field(
    value: Any,
    field_name: str,
    context: str,
    min_value: int,
    max_value: int | None = None,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{context}: '{field_name}' must be an integer.")
    if value < min_value:
        raise ConfigError(f"{context}: '{field_name}' must be >= {min_value}.")
    if max_value is not None and value > max_value:
        raise ConfigError(f"{context}: '{field_name}' must be <= {max_value}.")
    return value


def _parse_settings(raw_settings: Any) -> MonitorSettings:
    if raw_settings is None:
        return MonitorSettings()
    if not isinstance(raw_settings, dict):
        raise ConfigError("'settings' must be a mapping.")

    interval = _parse_int_field(
        raw_settings.get("check_interval_minutes", 30),
        "check_interval_minutes",
        "settings",
        min_value=1,
        max_value=1440,
    )
    retention = _parse_int_field(
        raw_settings.get("retention_days", 90),
        "retention_days",
        "settings",
        min_value=30,
        max_value=3650,
    )
    stale = _parse_int_field(
        raw_settings.get("stale_threshold_minutes", 75),
        "stale_threshold_minutes",
        "settings",
        min_value=1,
        max_value=1440,
    )
    return MonitorSettings(
        check_interval_minutes=interval,
        retention_days=retention,
        stale_threshold_minutes=stale,
    )


def _parse_endpoint(raw_ep: Any, seen_ids: set[str]) -> EndpointConfig:
    if not isinstance(raw_ep, dict):
        raise ConfigError("Each item in 'endpoints' must be a mapping.")

    ep_id = raw_ep.get("id")
    if not isinstance(ep_id, str) or not _ENDPOINT_ID_RE.match(ep_id):
        raise ConfigError(
            f"Endpoint id '{ep_id}' is invalid. Must match ^[a-zA-Z0-9][a-zA-Z0-9_-]{{0,63}}$."
        )
    if ep_id in seen_ids:
        raise ConfigError(f"Duplicate endpoint id '{ep_id}' found in configuration.")
    seen_ids.add(ep_id)

    name = raw_ep.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ConfigError(f"Endpoint '{ep_id}': 'name' must be a non-empty string.")

    description = raw_ep.get("description", "")
    if not isinstance(description, str):
        raise ConfigError(f"Endpoint '{ep_id}': 'description' must be a string.")

    url = _validate_public_url(raw_ep.get("url"), ep_id)

    method = raw_ep.get("method", "GET")
    if not isinstance(method, str) or method.upper() not in _ALLOWED_METHODS:
        raise ConfigError(
            f"Endpoint '{ep_id}': 'method' must be one of {sorted(_ALLOWED_METHODS)}."
        )
    method = method.upper()

    raw_statuses = raw_ep.get("expected_statuses", [200])
    if not isinstance(raw_statuses, list) or not raw_statuses:
        raise ConfigError(
            f"Endpoint '{ep_id}': 'expected_statuses' must be a non-empty list of HTTP status codes."
        )
    statuses: list[int] = []
    for code in raw_statuses:
        statuses.append(
            _parse_int_field(code, "expected_statuses", f"Endpoint '{ep_id}'", 100, 599)
        )

    timeout = _parse_int_field(
        raw_ep.get("timeout_seconds", 15),
        "timeout_seconds",
        f"Endpoint '{ep_id}'",
        min_value=1,
        max_value=120,
    )
    failure_threshold = _parse_int_field(
        raw_ep.get("failure_threshold", 2),
        "failure_threshold",
        f"Endpoint '{ep_id}'",
        min_value=1,
        max_value=20,
    )

    enabled = raw_ep.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ConfigError(f"Endpoint '{ep_id}': 'enabled' must be a boolean.")

    return EndpointConfig(
        id=ep_id,
        name=name.strip(),
        description=description.strip(),
        url=url,
        method=method,
        expected_statuses=tuple(statuses),
        timeout_seconds=timeout,
        failure_threshold=failure_threshold,
        enabled=enabled,
    )


def load_config(config_path: Path | str) -> AppConfig:
    """Load and validate monitoring configuration from a YAML file."""
    path = Path(config_path)
    if not path.is_file():
        raise ConfigError(f"Configuration file not found: {path}")

    try:
        raw_text = path.read_text(encoding="utf-8")
        data = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML syntax in {path}: {exc}") from exc

    if not isinstance(data, dict):
        raise ConfigError(f"Configuration root in {path} must be a YAML mapping.")

    settings = _parse_settings(data.get("settings"))

    raw_endpoints = data.get("endpoints")
    if not isinstance(raw_endpoints, list) or not raw_endpoints:
        raise ConfigError("'endpoints' must be a non-empty list.")

    seen_ids: set[str] = set()
    endpoints = tuple(_parse_endpoint(item, seen_ids) for item in raw_endpoints)
    return AppConfig(settings=settings, endpoints=endpoints)
