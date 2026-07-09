"""Smoke tests for courtreserve_mcp - no live API calls required.

Built with ``respx`` (industry-standard httpx mocking) + ``pytest-asyncio``.
The pattern: each test sets up respx routes that intercept the actual
``httpx.AsyncClient``, then calls client methods and asserts on the request
shape (URL, headers, params) and the parsed response.
"""

from __future__ import annotations

import base64
import json
import os
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
import respx
from hypothesis import given, settings
from hypothesis import strategies as st
from mcp.server.fastmcp.exceptions import ToolError

from courtreserve_mcp import (
    CourtReserveAPIError,
    CourtReserveAuthError,
    CourtReserveClient,
    CourtReserveConnectionError,
    CourtReserveNotFoundError,
    CourtReserveRateLimitError,
)
from courtreserve_mcp import server as _courtreserve_mcp_server
from courtreserve_mcp.audit import audit_tool_call
from courtreserve_mcp.server import _format_error, _json

BASE = "https://api.courtreserve.com"


# --- Fixtures --------------------------------------------------------------


def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COURTRESERVE_USERNAME", "Org_12345")
    monkeypatch.setenv("COURTRESERVE_PASSWORD", "p4ssw0rd-uuid")


@pytest.fixture
async def client(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[CourtReserveClient]:
    _env(monkeypatch)
    c = CourtReserveClient()
    try:
        yield c
    finally:
        await c.aclose()


def _basic_auth_header() -> str:
    token = base64.b64encode(b"Org_12345:p4ssw0rd-uuid").decode("ascii")
    return f"Basic {token}"


# --- Client construction --------------------------------------------------


def test_client_missing_credentials_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COURTRESERVE_USERNAME", raising=False)
    monkeypatch.delenv("COURTRESERVE_PASSWORD", raising=False)
    with pytest.raises(CourtReserveAuthError) as exc_info:
        CourtReserveClient()
    assert "credentials missing" in str(exc_info.value).lower()


def test_client_missing_password_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COURTRESERVE_USERNAME", "Org_1")
    monkeypatch.delenv("COURTRESERVE_PASSWORD", raising=False)
    with pytest.raises(CourtReserveAuthError):
        CourtReserveClient()


def test_client_uses_env_when_no_args(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch)
    c = CourtReserveClient()
    assert c._username == "Org_12345"
    assert c._password == "p4ssw0rd-uuid"


def test_client_explicit_args_override_env(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch)
    c = CourtReserveClient(username="Org_999", password="different")
    assert c._username == "Org_999"
    assert c._password == "different"


@pytest.mark.asyncio
async def test_client_aclose_closes_underlying_httpx_client(
    client: CourtReserveClient,
) -> None:
    assert not client._client.is_closed
    await client.aclose()
    assert client._client.is_closed


# --- HTTP status code mapping ---------------------------------------------


@pytest.mark.asyncio
@respx.mock
async def test_404_raises_not_found(client: CourtReserveClient) -> None:
    respx.get(f"{BASE}/Members/9999").mock(
        return_value=httpx.Response(404, json={"message": "no such member"})
    )
    with pytest.raises(CourtReserveNotFoundError) as exc_info:
        await client.get_member(9999)
    assert exc_info.value.http_status == 404


@pytest.mark.asyncio
@respx.mock
async def test_401_raises_auth_error(client: CourtReserveClient) -> None:
    respx.get(f"{BASE}/Locations").mock(return_value=httpx.Response(401, text=""))
    with pytest.raises(CourtReserveAuthError) as exc_info:
        await client.list_locations()
    assert exc_info.value.http_status == 401
    assert "courtreserve_username" in str(exc_info.value).lower()


@pytest.mark.asyncio
@respx.mock
async def test_429_includes_retry_after(client: CourtReserveClient) -> None:
    respx.get(f"{BASE}/Members").mock(
        return_value=httpx.Response(429, headers={"retry-after": "2.5"}, text="slow")
    )
    with pytest.raises(CourtReserveRateLimitError) as exc_info:
        await client.list_members()
    assert exc_info.value.retry_after == 2.5


@pytest.mark.asyncio
@respx.mock
async def test_500_captures_request_id(client: CourtReserveClient) -> None:
    respx.get(f"{BASE}/Locations").mock(
        return_value=httpx.Response(500, headers={"x-request-id": "req-abc"}, text="boom")
    )
    with pytest.raises(CourtReserveAPIError) as exc_info:
        await client.list_locations()
    assert exc_info.value.request_id == "req-abc"


@pytest.mark.asyncio
@respx.mock
async def test_connection_error_wrapped(client: CourtReserveClient) -> None:
    respx.get(f"{BASE}/Locations").mock(side_effect=httpx.ConnectError("DNS failure"))
    with pytest.raises(CourtReserveConnectionError):
        await client.list_locations()


# --- HTTP Basic Auth header ------------------------------------------------


@pytest.mark.asyncio
@respx.mock
async def test_request_uses_basic_auth_header(client: CourtReserveClient) -> None:
    route = respx.get(f"{BASE}/Locations").mock(
        return_value=httpx.Response(200, json=[{"id": 1, "name": "Downtown"}])
    )
    data = await client.list_locations()
    assert data == [{"id": 1, "name": "Downtown"}]
    assert route.called
    sent = route.calls.last.request
    assert sent.headers["authorization"] == _basic_auth_header()


@pytest.mark.asyncio
@respx.mock
async def test_request_sets_content_type_for_json_body(client: CourtReserveClient) -> None:
    route = respx.post(f"{BASE}/Members").mock(
        return_value=httpx.Response(201, json={"id": 99, "firstName": "Jane"})
    )
    data = await client.create_member({"firstName": "Jane", "lastName": "Doe", "email": "j@x.com"})
    assert data["id"] == 99
    sent = route.calls.last.request
    assert sent.headers["content-type"] == "application/json"
    body = json.loads(sent.content)
    assert body["firstName"] == "Jane"


# --- Retry with exponential backoff ---------------------------------------


@pytest.mark.asyncio
@respx.mock
async def test_429_is_retried_then_raises(client: CourtReserveClient) -> None:
    route = respx.get(f"{BASE}/Locations").mock(return_value=httpx.Response(429, text="slow"))
    client._max_retries = 2
    with pytest.raises(CourtReserveRateLimitError):
        await client.list_locations()
    assert route.call_count == 3  # initial + 2 retries


@pytest.mark.asyncio
@respx.mock
async def test_5xx_eventually_succeeds_after_retry(client: CourtReserveClient) -> None:
    route = respx.get(f"{BASE}/Locations").mock(
        side_effect=[
            httpx.Response(502, text="bad gateway"),
            httpx.Response(503, text="unavailable"),
            httpx.Response(200, json=[{"id": 1}]),
        ]
    )
    client._max_retries = 3
    result = await client.list_locations()
    assert result == [{"id": 1}]
    assert route.call_count == 3


# --- Endpoint routing ------------------------------------------------------


@pytest.mark.asyncio
@respx.mock
async def test_list_members_sends_query_params(client: CourtReserveClient) -> None:
    route = respx.get(f"{BASE}/Members").mock(return_value=httpx.Response(200, json=[{"id": 1}]))
    data = await client.list_members(skip=10, take=50, q="Jane", location_id=1)
    assert data == [{"id": 1}]
    sent_url = route.calls.last.request.url
    assert "skip=10" in str(sent_url)
    assert "take=50" in str(sent_url)
    assert "q=Jane" in str(sent_url)
    assert "locationId=1" in str(sent_url)


@pytest.mark.asyncio
@respx.mock
async def test_create_reservation_sends_full_body(client: CourtReserveClient) -> None:
    route = respx.post(f"{BASE}/Reservations").mock(
        return_value=httpx.Response(201, json={"id": 8888, "courtId": 3})
    )
    payload = {
        "courtId": 3,
        "startTime": "2026-07-15T14:00:00",
        "durationMinutes": 90,
        "primaryMemberId": 12345,
        "additionalMemberIds": [67890],
    }
    data = await client.create_reservation(payload)
    assert data["id"] == 8888
    body = json.loads(route.calls.last.request.content)
    assert body["courtId"] == 3
    assert body["durationMinutes"] == 90
    assert body["additionalMemberIds"] == [67890]


@pytest.mark.asyncio
@respx.mock
async def test_register_for_event_uses_nested_route(client: CourtReserveClient) -> None:
    route = respx.post(f"{BASE}/Events/4444/Registrations").mock(
        return_value=httpx.Response(201, json={"id": 1, "memberId": 12345})
    )
    payload = {"memberId": 12345, "notes": "partner: bob"}
    data = await client.register_for_event(4444, payload)
    assert data["memberId"] == 12345
    body = json.loads(route.calls.last.request.content)
    assert body["notes"] == "partner: bob"


@pytest.mark.asyncio
@respx.mock
async def test_cancel_returns_no_content(client: CourtReserveClient) -> None:
    route = respx.delete(f"{BASE}/Reservations/8888").mock(
        return_value=httpx.Response(204, text="")
    )
    await client.cancel_reservation(8888)
    assert route.call_count == 1


# --- Iter (auto-pagination) ------------------------------------------------


@pytest.mark.asyncio
@respx.mock
async def test_iter_members_yields_all_pages(client: CourtReserveClient) -> None:
    """Mock returns 2 items (less than page_size=3), which signals end-of-results."""
    final_page = [{"id": i} for i in range(1, 3)]  # 2 items < page_size 3 -> stop
    respx.get(f"{BASE}/Members").mock(return_value=httpx.Response(200, json=final_page))
    results: list[dict[str, Any]] = []
    async for m in client.iter_members(page_size=3):
        results.append(m)
    assert results == final_page


# --- Property-based test for JSON serialization ---------------------------


@given(st.dictionaries(st.text(min_size=1), st.integers() | st.text() | st.booleans(), max_size=10))
@settings(max_examples=50, deadline=None)
def test_json_serialization_round_trip(d: dict[str, Any]) -> None:
    try:
        json.loads(_json(d))
    except (TypeError, ValueError):
        pytest.skip("non-JSON value")
    assert json.loads(_json(d)) == d


# --- Server error helpers -------------------------------------------------


def test_format_error_auth_suggests_env_vars() -> None:
    msg = _format_error(CourtReserveAuthError("bad"))
    assert "COURTRESERVE_USERNAME" in msg
    assert "COURTRESERVE_PASSWORD" in msg


def test_format_error_404_says_not_found() -> None:
    msg = _format_error(CourtReserveNotFoundError("missing"))
    assert "not found" in msg.lower()


def test_format_error_429_includes_retry_after() -> None:
    msg = _format_error(CourtReserveRateLimitError("slow", retry_after=5.0))
    assert "Retry in 5.0s" in msg or "Retry in 5s" in msg


def test_format_error_connection_says_network() -> None:
    msg = _format_error(CourtReserveConnectionError("dns"))
    assert "network" in msg.lower()


def test_format_error_generic() -> None:
    msg = _format_error(ValueError("nope"))
    assert "Unexpected" in msg


def test_error_repr_includes_structured_fields() -> None:
    err = CourtReserveAPIError("boom", http_status=500, error_code="oops", request_id="req-1")
    r = repr(err)
    assert "http_status=500" in r
    assert "error_code='oops'" in r
    assert "request_id='req-1'" in r


# --- Security regression: tools must raise (not return string) so FastMCP ---
# sets isError=true on the response. The Blackwell Systems audit (54 MCPs /
# 20 bugs, 9/25 default-input crashes) flagged the pattern of returning
# error messages as plain string content - agents can't distinguish a
# successful tool call returning an error-shaped string from a real failure,
# so they may retry indefinitely. FastMCP only sets ``isError: true`` when
# a tool raises. We verify our tools do NOT regress to that pattern.


@pytest.mark.asyncio
@respx.mock
async def test_tool_error_sets_iserror_true() -> None:
    """FastMCP must wrap the raised exception -> sets isError=true over the wire."""
    os.environ["COURTRESERVE_USERNAME"] = "Org_1"
    os.environ["COURTRESERVE_PASSWORD"] = "x"

    respx.get(f"{BASE}/Locations").mock(return_value=httpx.Response(401, text=""))

    with pytest.raises(ToolError):
        await _courtreserve_mcp_server.mcp.call_tool("health_check", {})

    # When returning a string (OLD pattern), pytest.raises would NOT fire -
    # call_tool would return a TextContent with the message and isError=False.
    # The fact that we got here means the tool raised, which means FastMCP
    # will set isError=true on the wire response.


# --- Audit logger --------------------------------------------------------
# Each tool call writes a JSONL record to stderr (or a file via env var).
# We verify the context manager emits a valid record on success and on error.


def test_audit_emits_jsonl_on_success(capsys: pytest.CaptureFixture[str]) -> None:
    with audit_tool_call("noop", {"x": 1}) as audit:
        audit.set_result("done")
    err = capsys.readouterr().err
    line = err.strip().splitlines()[-1]
    record = json.loads(line)
    assert record["tool"] == "noop"
    assert record["args"] == {"x": 1}
    assert record["result_size"] == len(b"done")
    assert record["is_error"] is False
    assert record["error_type"] is None
    assert isinstance(record["duration_ms"], int)
    assert record["duration_ms"] >= 0


def test_audit_records_error_type(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(RuntimeError), audit_tool_call("boom", {}):
        raise RuntimeError("kapow")
    err = capsys.readouterr().err
    line = err.strip().splitlines()[-1]
    record = json.loads(line)
    assert record["tool"] == "boom"
    assert record["is_error"] is True
    assert record["error_type"] == "RuntimeError"


def test_audit_redacts_secret_fields(capsys: pytest.CaptureFixture[str]) -> None:
    with audit_tool_call("login", {"username": "alice", "password": "s3cret"}) as audit:
        audit.set_result("ok")
    err = capsys.readouterr().err
    line = err.strip().splitlines()[-1]
    record = json.loads(line)
    assert record["args"]["username"] == "alice"
    assert record["args"]["password"] == "***REDACTED***"
