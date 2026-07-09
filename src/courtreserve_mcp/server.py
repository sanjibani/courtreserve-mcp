"""courtreserve_mcp MCP server.

Exposes Courtreserve's API as MCP tools so Claude / Cursor / any MCP client
can read and write resources.

Quick start:
    pip install -e .
    export COURTRESERVE_API_KEY=...
    courtreserve_mcp
"""
from __future__ import annotations

import json
import sys
from typing import Any

import structlog
from mcp.server.fastmcp import FastMCP

from .client import CourtreserveClient
from .exceptions import (
    CourtreserveAPIError,
    CourtreserveAuthError,
    CourtreserveConnectionError,
    CourtreserveError,
    CourtreserveNotFoundError,
    CourtreserveRateLimitError,
)

log = structlog.get_logger(__name__)


def _format_error(e: Exception) -> str:
    """Render any Courtreserve error as a human-readable MCP tool response."""
    if isinstance(e, CourtreserveAuthError):
        return (
            "Authentication failed against Courtreserve. "
            f"Check COURTRESERVE_API_KEY. Details: {e}"
        )
    if isinstance(e, CourtreserveNotFoundError):
        return f"Resource not found: {e}"
    if isinstance(e, CourtreserveRateLimitError):
        wait = f" Retry in {e.retry_after}s." if e.retry_after else ""
        return f"Courtreserve rate limit hit.{wait} Slow down."
    if isinstance(e, CourtreserveConnectionError):
        return f"Network failure talking to Courtreserve: {e}"
    if isinstance(e, CourtreserveAPIError):
        request_id = f" (request_id: {e.request_id})" if e.request_id else ""
        return f"Courtreserve API error (HTTP {e.http_status}){request_id}: {e}"
    if isinstance(e, CourtreserveError):
        return f"Courtreserve error: {e}"
    return f"Unexpected error: {e!r}"


def _json(data: Any) -> str:
    return json.dumps(data, indent=2, default=str, ensure_ascii=False)


mcp = FastMCP(
    "courtreserve_mcp",
    instructions=(
        "Tools for Courtreserve — <one-line description>. "
        "Read and create <resources>. "
        "<Auth description>."
    ),
)


def _client() -> CourtreserveClient:
    return CourtreserveClient()


# --- Diagnostic ------------------------------------------------------------


@mcp.tool()
async def health_check() -> str:
    """Verify credentials work. If this fails, all other tools will too."""
    try:
        # Call the simplest list/read endpoint — replace with your own.
        await _client()._request("GET", "/")
        return _json({"status": "ok"})
    except CourtreserveError:
        # Re-raise so FastMCP sets isError=true on the wire response.
        # Returning the error string (OLD pattern) makes the agent
        # retry indefinitely because it can't tell the tool failed.
        raise


# --- Tool stubs (replace with your real endpoints) -------------------------
#
# Tool pattern (see server.py in practicepanther-mcp for ~25 worked examples):
_TOOL_PATTERN = """
@mcp.tool()
async def list_<resources>(...) -> str:
    \"\"\"<one-line>. <when to use>. <example>.\"\"\"
    try:
        return _json(await _client().list_<resources>(...))
    except CourtreserveError as e:
        return _format_error(e)
"""
# Remove the example above; it's documentation for you, not a tool to register.
del _TOOL_PATTERN
#


def main() -> None:
    try:
        mcp.run()
    except CourtreserveAuthError as e:
        log.error("server.auth_failed_on_start", error=str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
