"""Tests for the HTTP health check engine."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
import requests

from api_sentinel.checker import check_endpoint, check_endpoints
from api_sentinel.config import EndpointConfig


def test_check_endpoint_success(sample_endpoint: EndpointConfig) -> None:
    mock_session = MagicMock(spec=requests.Session)
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_session.request.return_value = mock_response

    result = check_endpoint(sample_endpoint, session=mock_session)

    assert result.is_up is True
    assert result.status_code == 200
    assert result.response_time_ms is not None and result.response_time_ms >= 0
    assert result.error_type is None
    assert result.error_message is None
    mock_session.request.assert_called_once()
    call_kwargs = mock_session.request.call_args.kwargs
    assert call_kwargs["allow_redirects"] is False
    assert call_kwargs["verify"] is True
    assert call_kwargs["stream"] is True


def test_check_endpoint_unexpected_status(sample_endpoint: EndpointConfig) -> None:
    mock_session = MagicMock(spec=requests.Session)
    mock_response = MagicMock()
    mock_response.status_code = 503
    mock_response.text = "SECRET_INTERNAL_STACK_TRACE"
    mock_session.request.return_value = mock_response

    result = check_endpoint(sample_endpoint, session=mock_session)

    assert result.is_up is False
    assert result.status_code == 503
    assert result.error_type == "UnexpectedStatus"
    assert "503" in (result.error_message or "")
    assert "SECRET_INTERNAL_STACK_TRACE" not in (result.error_message or "")


def test_check_endpoint_timeout(sample_endpoint: EndpointConfig) -> None:
    mock_session = MagicMock(spec=requests.Session)
    mock_session.request.side_effect = requests.exceptions.Timeout("timed out")

    result = check_endpoint(sample_endpoint, session=mock_session)

    assert result.is_up is False
    assert result.status_code is None
    assert result.error_type == "Timeout"
    assert "timed out" in (result.error_message or "").lower()


def test_check_endpoint_connection_and_tls_errors(sample_endpoint: EndpointConfig) -> None:
    mock_session = MagicMock(spec=requests.Session)
    mock_session.request.side_effect = requests.exceptions.ConnectionError(
        "NameResolutionError: getaddrinfo failed"
    )

    dns_result = check_endpoint(sample_endpoint, session=mock_session)
    assert dns_result.is_up is False
    assert dns_result.error_type == "DNSError"

    mock_session.request.side_effect = requests.exceptions.SSLError("cert verify failed")
    tls_result = check_endpoint(sample_endpoint, session=mock_session)
    assert tls_result.is_up is False
    assert tls_result.error_type == "TLSError"


def test_check_endpoints_skips_disabled_and_continues_on_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ep_disabled = EndpointConfig(
        id="disabled-ep",
        name="Disabled",
        description="",
        url="https://example.com/disabled",
        enabled=False,
    )
    ep_fail = EndpointConfig(
        id="failing-ep",
        name="Failing",
        description="",
        url="https://example.com/fail",
        enabled=True,
    )
    ep_ok = EndpointConfig(
        id="ok-ep",
        name="OK",
        description="",
        url="https://example.com/ok",
        enabled=True,
    )

    def fake_request(self, method, url, **kwargs):
        if "fail" in url:
            raise requests.exceptions.ConnectionError("Connection refused")
        resp = MagicMock()
        resp.status_code = 200
        return resp

    monkeypatch.setattr(requests.Session, "request", fake_request)

    results = check_endpoints([ep_disabled, ep_fail, ep_ok])

    assert [r.endpoint_id for r in results] == ["failing-ep", "ok-ep"]
    assert results[0].is_up is False
    assert results[1].is_up is True
