"""Async HTTP client for CourtReserve.

Built on industry-leading patterns (encode/httpx, stripe-python, authlib,
boto3):

- **Shared ``httpx.AsyncClient``** with connection pooling and transport-level
  retries for transient network failures.
- **HTTP Basic Auth** (Username + Password) — CourtReserve's API key system
  issues a Username (``Org_<numeric>``) and a long Password string; the
  combination is sent as basic auth on every request.
- **Typed exception hierarchy** with structured fields (``error_code``,
  ``request_id``, ``retry_after``). See ``exceptions.py``.
- **Application-level retry** with exponential backoff + full jitter on 429
  and 5xx responses, honoring the ``Retry-After`` header.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import random
import time
from typing import Any
from urllib.parse import urlencode

import httpx
import structlog

from . import __version__
from .exceptions import (
    CourtReserveAPIError,
    CourtReserveAuthError,
    CourtReserveConnectionError,
    CourtReserveError,
    CourtReserveNotFoundError,
    CourtReserveRateLimitError,
)

log = structlog.get_logger(__name__)


# --- Configuration constants -----------------------------------------------

DEFAULT_BASE_URL = "https://api.courtreserve.com"
DEFAULT_TIMEOUT = 30.0

# Connection pool sizing — httpx best practice
DEFAULT_MAX_CONNECTIONS = 100
DEFAULT_MAX_KEEPALIVE_CONNECTIONS = 20
DEFAULT_KEEPALIVE_EXPIRY = 30.0

# Application-level retry (orthogonal to transport-level retries)
DEFAULT_MAX_RETRIES = 3
DEFAULT_BASE_RETRY_DELAY = 0.5
DEFAULT_MAX_RETRY_DELAY = 30.0

RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


# --- HTTP status -> exception dispatch ---------------------------------------
#
# Single source of truth for "given an HTTP status code, which typed exception
# do we raise?". Each entry is (matcher, ExceptionClass, message_builder).
# Adding a new status code = one row, no new if/elif branches.


from collections.abc import Callable  # noqa: E402  (placed here for top-down readability)


def _extract_request_id(response: httpx.Response) -> str | None:
    """Pull the upstream request id from common header locations."""
    rid = (
        response.headers.get("x-request-id")
        or response.headers.get("x-amzn-requestid")
        or response.headers.get("request-id")
    )
    return str(rid) if rid is not None else None


def _safe_json_or_text(response: httpx.Response) -> Any:
    """Parse response body as JSON; fall back to plain text on parse failure."""
    try:
        return response.json()
    except ValueError:
        return response.text


def _parse_retry_after(response: httpx.Response) -> float | None:
    """Parse the ``Retry-After`` header (RFC 7231 7.1.3) as a float seconds value."""
    with contextlib.suppress(ValueError, TypeError):
        ra_header = response.headers.get("retry-after")
        if ra_header:
            return float(ra_header)
    return None


def _msg_not_found(r: httpx.Response) -> str:
    return f"CourtReserve resource not found: {r.url}"


def _msg_auth(r: httpx.Response) -> str:
    return (
        f"CourtReserve rejected the request (HTTP {r.status_code}). "
        "Check COURTRESERVE_USERNAME / COURTRESERVE_PASSWORD and that the API key "
        "is enabled on an Advance/Momentum/Enterprise plan."
    )


def _msg_rate_limit(_: httpx.Response) -> str:
    return "CourtReserve rate limit hit (HTTP 429). Slow down."


def _msg_server_error(r: httpx.Response) -> str:
    return f"CourtReserve server error (HTTP {r.status_code})"


_STATUS_DISPATCH: list[
    tuple[
        Callable[[int], bool],
        type[CourtReserveError],
        Callable[[httpx.Response], str],
    ]
] = [
    (lambda c: c == 404, CourtReserveNotFoundError, _msg_not_found),
    (lambda c: c in (401, 403), CourtReserveAuthError, _msg_auth),
    (lambda c: c == 429, CourtReserveRateLimitError, _msg_rate_limit),
    (lambda c: 500 <= c < 600, CourtReserveAPIError, _msg_server_error),
]


# --- Internal helpers ------------------------------------------------------


def _retry_delay(attempt: int, retry_after: float | None = None) -> float:
    """Exponential backoff with full jitter, clamped to [0.5, 30] seconds."""
    if retry_after is not None:
        return min(float(retry_after), DEFAULT_MAX_RETRY_DELAY)
    delay = min(DEFAULT_BASE_RETRY_DELAY * (2**attempt), DEFAULT_MAX_RETRY_DELAY)
    return float(delay * random.uniform(0.5, 1.0))  # full jitter


class CourtReserveClient:
    """Async client for CourtReserve's REST API.

    Auth: HTTP Basic with ``username`` (``Org_<numeric>``) and ``password``
    (long string). Both come from Settings -> Integrations -> API Access in the
    CourtReserve admin UI.

    Endpoints covered (read + write where permitted):
      Members, Memberships, Families, Reservations, Events (incl. registrations),
      Transactions, Courts (location courts), Locations.
    """

    def __init__(
        self,
        username: str | None = None,
        password: str | None = None,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ) -> None:
        username = username if username is not None else os.environ.get("COURTRESERVE_USERNAME")
        password = password if password is not None else os.environ.get("COURTRESERVE_PASSWORD")

        if not username or not password:
            raise CourtReserveAuthError(
                "CourtReserve credentials missing. "
                "Set COURTRESERVE_USERNAME (Org_<id>) and COURTRESERVE_PASSWORD."
            )

        self._username: str = username
        self._password: str = password
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._max_retries = max_retries

        # Build shared httpx.AsyncClient with pooling + transport retries.
        transport = httpx.AsyncHTTPTransport(retries=3)
        limits = httpx.Limits(
            max_connections=DEFAULT_MAX_CONNECTIONS,
            max_keepalive_connections=DEFAULT_MAX_KEEPALIVE_CONNECTIONS,
            keepalive_expiry=DEFAULT_KEEPALIVE_EXPIRY,
        )
        timeout_obj = httpx.Timeout(
            timeout,
            connect=10.0,
            read=timeout,
            write=10.0,
            pool=5.0,
        )
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=timeout_obj,
            limits=limits,
            transport=transport,
            headers={
                "User-Agent": f"courtreserve-mcp/{__version__}",
                "Accept": "application/json",
            },
            follow_redirects=False,
        )

    # --- Context manager ------------------------------------------------------

    async def __aenter__(self) -> CourtReserveClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Flush keepalive connections and release the httpx client."""
        await self._client.aclose()

    # --- Request execution ----------------------------------------------------

    def _build_url(
        self,
        path: str,
        params: dict[str, Any] | None,
    ) -> str:
        """Compose full URL with regular params."""
        if not params:
            return path
        # Drop None values; urlencode handles the rest.
        clean = {k: str(v) for k, v in params.items() if v is not None}
        query = urlencode(clean, doseq=True)
        return f"{path}?{query}" if query else path

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
    ) -> Any:
        """Issue an authenticated request with retry on transient errors.

        Auth: HTTP Basic with username + password (set on the underlying
        httpx.AsyncClient at construction time).
        """
        url_path = self._build_url(path, params)
        full_url = f"{self._base_url}{url_path}"

        last_exc: CourtReserveError | None = None
        for attempt in range(self._max_retries + 1):
            headers: dict[str, str] = {}
            if json is not None:
                headers["Content-Type"] = "application/json"

            log.info("request.start", method=method, path=url_path, attempt=attempt)
            t0 = time.monotonic()
            try:
                response = await self._client.request(
                    method,
                    full_url,
                    json=json,
                    headers=headers,
                    auth=(self._username, self._password),
                )
            except httpx.HTTPError as exc:
                duration_ms = (time.monotonic() - t0) * 1000
                log.warning(
                    "request.connection_error",
                    method=method,
                    path=url_path,
                    error=str(exc),
                    duration_ms=round(duration_ms, 1),
                )
                if attempt < self._max_retries:
                    await asyncio.sleep(_retry_delay(attempt))
                    continue
                raise CourtReserveConnectionError(
                    f"Network failure calling CourtReserve {method} {url_path}: {exc}",
                ) from exc

            duration_ms = (time.monotonic() - t0) * 1000
            log.info(
                "request.end",
                method=method,
                path=url_path,
                status=response.status_code,
                duration_ms=round(duration_ms, 1),
            )

            if response.status_code in RETRYABLE_STATUS_CODES and attempt < self._max_retries:
                delay = _retry_delay(attempt, _parse_retry_after(response))
                log.warning(
                    "request.retry",
                    method=method,
                    path=url_path,
                    status=response.status_code,
                    attempt=attempt,
                    delay=round(delay, 2),
                )
                await asyncio.sleep(delay)
                continue

            if 200 <= response.status_code < 300:
                text = response.text
                if not text:
                    return None
                try:
                    return response.json()
                except ValueError:
                    return text

            try:
                self._raise_for_status(response)
            except CourtReserveRateLimitError as exc:
                last_exc = exc
                if attempt < self._max_retries:
                    delay = _retry_delay(attempt, exc.retry_after)
                    log.warning("request.retry_after_429", delay=round(delay, 2))
                    await asyncio.sleep(delay)
                    continue
                raise
            except (CourtReserveAPIError, CourtReserveAuthError, CourtReserveNotFoundError):
                raise
            except CourtReserveError as exc:
                last_exc = exc
                if attempt < self._max_retries:
                    await asyncio.sleep(_retry_delay(attempt))
                    continue
                raise

        assert last_exc is not None  # pragma: no cover - safety
        raise last_exc

    def _raise_for_status(self, response: httpx.Response) -> None:
        """Map a non-2xx response to the most specific typed exception.

        Uses the ``_STATUS_DISPATCH`` table (defined at module level). Adding
        a new status code = one row, no new branches.
        """
        request_id = _extract_request_id(response)
        body = _safe_json_or_text(response)
        retry_after = _parse_retry_after(response)

        for matcher, exc_cls, msg_fn in _STATUS_DISPATCH:
            if matcher(response.status_code):
                if exc_cls is CourtReserveRateLimitError:
                    raise exc_cls(
                        msg_fn(response),
                        http_status=response.status_code,
                        request_id=request_id,
                        body=body,
                        retry_after=retry_after,
                    )
                raise exc_cls(
                    msg_fn(response),
                    http_status=response.status_code,
                    request_id=request_id,
                    body=body,
                )

        # Fallback for any 3xx or other non-2xx we haven't classified.
        raise CourtReserveAPIError(
            f"CourtReserve returned HTTP {response.status_code}",
            http_status=response.status_code,
            request_id=request_id,
            body=body,
        )

    # ========================================================================
    # Resource methods
    # ========================================================================
    # Naming convention:
    #   list_<resources>(...)   -> Any  (paginated list response)
    #   get_<resource>(id)      -> Any  (single record by id)
    #   create_<resource>(...)  -> Any  (POST with body)
    #   update_<resource>(id, ...) -> Any  (PUT with body)
    #   delete_<resource>(id)   -> None (204 No Content)
    #
    # CourtReserve API base paths use PascalCase plural nouns (Members,
    # Reservations, Events, Transactions). The API key's role-based
    # permissions determine whether write operations are permitted.

    # ----- Members ------------------------------------------------------------

    async def list_members(
        self,
        *,
        skip: int | None = None,
        take: int | None = None,
        q: str | None = None,
        location_id: int | None = None,
    ) -> Any:
        """List members, with optional paging and a name/email search filter."""
        return await self._request(
            "GET",
            "/Members",
            params={
                "skip": skip,
                "take": take,
                "q": q,
                "locationId": location_id,
            },
        )

    async def get_member(self, member_id: int) -> Any:
        """Fetch a single member by id."""
        return await self._request("GET", f"/Members/{member_id}")

    async def create_member(self, payload: dict[str, Any]) -> Any:
        """Create a new member. Body fields match the CourtReserve UI form."""
        return await self._request("POST", "/Members", json=payload)

    async def update_member(self, member_id: int, payload: dict[str, Any]) -> Any:
        """Update an existing member. Partial updates are supported."""
        return await self._request("PUT", f"/Members/{member_id}", json=payload)

    async def delete_member(self, member_id: int) -> None:
        """Remove a member. Use with caution - often irreversible."""
        await self._request("DELETE", f"/Members/{member_id}")

    async def iter_members(
        self,
        *,
        page_size: int = 100,
        q: str | None = None,
        location_id: int | None = None,
    ) -> Any:
        """Auto-paginating async iterator over members."""
        skip = 0
        while True:
            page = await self.list_members(
                skip=skip,
                take=page_size,
                q=q,
                location_id=location_id,
            )
            items = page if isinstance(page, list) else page.get("items", [])
            for item in items:
                yield item
            if len(items) < page_size:
                return
            skip += page_size

    # ----- Memberships --------------------------------------------------------

    async def list_memberships(
        self,
        *,
        skip: int | None = None,
        take: int | None = None,
        member_id: int | None = None,
        location_id: int | None = None,
    ) -> Any:
        """List memberships, optionally filtered by member or location."""
        return await self._request(
            "GET",
            "/Memberships",
            params={
                "skip": skip,
                "take": take,
                "memberId": member_id,
                "locationId": location_id,
            },
        )

    async def get_membership(self, membership_id: int) -> Any:
        """Fetch a single membership by id."""
        return await self._request("GET", f"/Memberships/{membership_id}")

    async def create_membership(self, payload: dict[str, Any]) -> Any:
        """Create a new membership assignment."""
        return await self._request("POST", "/Memberships", json=payload)

    async def update_membership(self, membership_id: int, payload: dict[str, Any]) -> Any:
        """Update membership status, tier, or renewal dates."""
        return await self._request("PUT", f"/Memberships/{membership_id}", json=payload)

    async def cancel_membership(self, membership_id: int) -> None:
        """Cancel (terminate) a membership."""
        await self._request("DELETE", f"/Memberships/{membership_id}")

    # ----- Families -----------------------------------------------------------

    async def list_families(
        self,
        *,
        skip: int | None = None,
        take: int | None = None,
        location_id: int | None = None,
    ) -> Any:
        """List family accounts (linked members under a primary contact)."""
        return await self._request(
            "GET",
            "/Families",
            params={
                "skip": skip,
                "take": take,
                "locationId": location_id,
            },
        )

    async def get_family(self, family_id: int) -> Any:
        """Fetch a single family by id."""
        return await self._request("GET", f"/Families/{family_id}")

    async def add_family_member(self, family_id: int, payload: dict[str, Any]) -> Any:
        """Add a member to a family account."""
        return await self._request("POST", f"/Families/{family_id}/Members", json=payload)

    # ----- Reservations -------------------------------------------------------

    async def list_reservations(
        self,
        *,
        skip: int | None = None,
        take: int | None = None,
        location_id: int | None = None,
        court_id: int | None = None,
        member_id: int | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> Any:
        """List court reservations, with date and entity filters."""
        return await self._request(
            "GET",
            "/Reservations",
            params={
                "skip": skip,
                "take": take,
                "locationId": location_id,
                "courtId": court_id,
                "memberId": member_id,
                "startDate": start_date,
                "endDate": end_date,
            },
        )

    async def get_reservation(self, reservation_id: int) -> Any:
        """Fetch a single reservation by id."""
        return await self._request("GET", f"/Reservations/{reservation_id}")

    async def create_reservation(self, payload: dict[str, Any]) -> Any:
        """Create a new court reservation."""
        return await self._request("POST", "/Reservations", json=payload)

    async def update_reservation(self, reservation_id: int, payload: dict[str, Any]) -> Any:
        """Update a reservation (time, court, players)."""
        return await self._request("PUT", f"/Reservations/{reservation_id}", json=payload)

    async def cancel_reservation(self, reservation_id: int) -> None:
        """Cancel (delete) a reservation."""
        await self._request("DELETE", f"/Reservations/{reservation_id}")

    async def iter_reservations(
        self,
        *,
        page_size: int = 100,
        location_id: int | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> Any:
        """Auto-paginating async iterator over reservations."""
        skip = 0
        while True:
            page = await self.list_reservations(
                skip=skip,
                take=page_size,
                location_id=location_id,
                start_date=start_date,
                end_date=end_date,
            )
            items = page if isinstance(page, list) else page.get("items", [])
            for item in items:
                yield item
            if len(items) < page_size:
                return
            skip += page_size

    # ----- Events & Programs --------------------------------------------------

    async def list_events(
        self,
        *,
        skip: int | None = None,
        take: int | None = None,
        location_id: int | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> Any:
        """List events (clinics, tournaments, round robins, open play)."""
        return await self._request(
            "GET",
            "/Events",
            params={
                "skip": skip,
                "take": take,
                "locationId": location_id,
                "startDate": start_date,
                "endDate": end_date,
            },
        )

    async def get_event(self, event_id: int) -> Any:
        """Fetch a single event by id."""
        return await self._request("GET", f"/Events/{event_id}")

    async def create_event(self, payload: dict[str, Any]) -> Any:
        """Create a new event (clinic, lesson, tournament, etc.)."""
        return await self._request("POST", "/Events", json=payload)

    async def update_event(self, event_id: int, payload: dict[str, Any]) -> Any:
        """Update event details (date, capacity, price, description)."""
        return await self._request("PUT", f"/Events/{event_id}", json=payload)

    async def cancel_event(self, event_id: int) -> None:
        """Cancel an event."""
        await self._request("DELETE", f"/Events/{event_id}")

    async def list_event_registrations(
        self,
        event_id: int,
        *,
        skip: int | None = None,
        take: int | None = None,
    ) -> Any:
        """List registrations for an event."""
        return await self._request(
            "GET",
            f"/Events/{event_id}/Registrations",
            params={"skip": skip, "take": take},
        )

    async def register_for_event(self, event_id: int, payload: dict[str, Any]) -> Any:
        """Register a member for an event."""
        return await self._request(
            "POST",
            f"/Events/{event_id}/Registrations",
            json=payload,
        )

    async def cancel_event_registration(self, event_id: int, registration_id: int) -> None:
        """Cancel a member's event registration."""
        await self._request(
            "DELETE",
            f"/Events/{event_id}/Registrations/{registration_id}",
        )

    # ----- Transactions -------------------------------------------------------

    async def list_transactions(
        self,
        *,
        skip: int | None = None,
        take: int | None = None,
        location_id: int | None = None,
        member_id: int | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> Any:
        """List payment transactions."""
        return await self._request(
            "GET",
            "/Transactions",
            params={
                "skip": skip,
                "take": take,
                "locationId": location_id,
                "memberId": member_id,
                "startDate": start_date,
                "endDate": end_date,
            },
        )

    async def get_transaction(self, transaction_id: int) -> Any:
        """Fetch a single transaction by id."""
        return await self._request("GET", f"/Transactions/{transaction_id}")

    async def create_transaction(self, payload: dict[str, Any]) -> Any:
        """Record a manual transaction (charge, credit, refund)."""
        return await self._request("POST", "/Transactions", json=payload)

    async def iter_transactions(
        self,
        *,
        page_size: int = 100,
        location_id: int | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> Any:
        """Auto-paginating async iterator over transactions."""
        skip = 0
        while True:
            page = await self.list_transactions(
                skip=skip,
                take=page_size,
                location_id=location_id,
                start_date=start_date,
                end_date=end_date,
            )
            items = page if isinstance(page, list) else page.get("items", [])
            for item in items:
                yield item
            if len(items) < page_size:
                return
            skip += page_size

    # ----- Courts (within a location) ----------------------------------------

    async def list_courts(self, *, location_id: int | None = None) -> Any:
        """List courts at one or all locations."""
        return await self._request(
            "GET",
            "/Courts",
            params={"locationId": location_id},
        )

    async def get_court(self, court_id: int) -> Any:
        """Fetch a single court by id."""
        return await self._request("GET", f"/Courts/{court_id}")

    # ----- Locations ----------------------------------------------------------

    async def list_locations(self) -> Any:
        """List the club's locations. Single-location clubs get a 1-item list."""
        return await self._request("GET", "/Locations")

    async def get_location(self, location_id: int) -> Any:
        """Fetch a single location by id."""
        return await self._request("GET", f"/Locations/{location_id}")

    # ----- Health check (root ping) ------------------------------------------

    async def health(self) -> Any:
        """Lightweight read endpoint to verify credentials are working.

        Returns the locations list. If the API key has read access, this
        succeeds even for restricted read-only keys.
        """
        return await self.list_locations()
