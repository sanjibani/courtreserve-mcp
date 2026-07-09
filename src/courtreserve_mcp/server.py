"""courtreserve_mcp MCP server.

Exposes CourtReserve's REST API as MCP tools so Claude / Cursor / any MCP
client can read and write racquet-sports club data (tennis, pickleball,
padel, racquetball, squash, badminton).

Quick start:
    pip install -e .
    export COURTRESERVE_USERNAME=Org_12345
    export COURTRESERVE_PASSWORD=long-string-from-admin
    courtreserve-mcp
"""

from __future__ import annotations

import json
import sys
from typing import Any

import structlog
from mcp.server.fastmcp import FastMCP

from .audit import audit_tool_call
from .client import CourtReserveClient
from .exceptions import (
    CourtReserveAPIError,
    CourtReserveAuthError,
    CourtReserveConnectionError,
    CourtReserveError,
    CourtReserveNotFoundError,
    CourtReserveRateLimitError,
)

log = structlog.get_logger(__name__)


def _format_error(e: Exception) -> str:
    """Render any CourtReserve error as a human-readable MCP tool response."""
    if isinstance(e, CourtReserveAuthError):
        return (
            "Authentication failed against CourtReserve. Check COURTRESERVE_USERNAME "
            "and COURTRESERVE_PASSWORD. The API key must be enabled on an "
            "Advance/Momentum/Enterprise plan in Settings -> Integrations -> API Access."
        )
    if isinstance(e, CourtReserveNotFoundError):
        return f"Resource not found: {e}"
    if isinstance(e, CourtReserveRateLimitError):
        wait = f" Retry in {e.retry_after}s." if e.retry_after else ""
        return f"CourtReserve rate limit hit.{wait} Slow down."
    if isinstance(e, CourtReserveConnectionError):
        return f"Network failure talking to CourtReserve: {e}"
    if isinstance(e, CourtReserveAPIError):
        request_id = f" (request_id: {e.request_id})" if e.request_id else ""
        return f"CourtReserve API error (HTTP {e.http_status}){request_id}: {e}"
    if isinstance(e, CourtReserveError):
        return f"CourtReserve error: {e}"
    return f"Unexpected error: {e!r}"


def _json(data: Any) -> str:
    return json.dumps(data, indent=2, default=str, ensure_ascii=False)


mcp = FastMCP(
    "courtreserve-mcp",
    instructions=(
        "Tools for CourtReserve - the racquet-sports club management platform "
        "used by tennis, pickleball, padel, racquetball, squash, and badminton "
        "clubs. Read and write members, memberships, families, reservations, "
        "events (clinics, tournaments, round robins), event registrations, "
        "transactions, courts, and locations. "
        "Auth is HTTP Basic with COURTRESERVE_USERNAME (format: Org_<id>) and "
        "COURTRESERVE_PASSWORD - both issued by the club's CourtReserve admin "
        "from Settings -> Integrations -> API Access. The API key must be "
        "enabled on an Advance/Momentum/Enterprise plan and the key's role "
        "permissions control which endpoints are accessible."
    ),
)


def _client() -> CourtReserveClient:
    return CourtReserveClient()


# --- Diagnostic ------------------------------------------------------------


@mcp.tool()
async def health_check() -> str:
    """Verify credentials work. Returns location list as a smoke test.

    Use when: "is my CourtReserve API key valid?" - if this fails, all other
    tools will too. Check COURTRESERVE_USERNAME / COURTRESERVE_PASSWORD and
    that the API key is enabled on an Advance/Momentum/Enterprise plan.
    """
    try:
        with audit_tool_call("health_check", {}) as audit:
            data = await _client().health()
            audit.set_result(data)
            return _json({"status": "ok", "locations": data})
    except CourtReserveError:
        # Re-raise so FastMCP sets isError=true on the wire response.
        raise


# --- Members ---------------------------------------------------------------


@mcp.tool()
async def list_members(
    skip: int | None = None,
    take: int | None = None,
    q: str | None = None,
    location_id: int | None = None,
) -> str:
    """List club members with optional paging and search filter.

    Use when: "show me all members", "find member Jane Doe", "list active
    members at our downtown location".

    Args:
        skip: Records to skip (paging offset). Default 0.
        take: Page size (max records returned). Default 100.
        q: Search query - matches name/email substring.
        location_id: Filter to a single location (multi-location clubs only).
    """
    try:
        with audit_tool_call(
            "list_members",
            {"skip": skip, "take": take, "q": q, "location_id": location_id},
        ) as audit:
            data = await _client().list_members(
                skip=skip,
                take=take,
                q=q,
                location_id=location_id,
            )
            audit.set_result(data)
            return _json(data)
    except CourtReserveError:
        raise


@mcp.tool()
async def get_member(member_id: int) -> str:
    """Fetch a single member's full profile by id.

    Use when: "show member 12345's profile", "what membership tier does
    Sarah have?". Returns the full record including family, membership,
    contact info, and account status.
    """
    try:
        with audit_tool_call("get_member", {"member_id": member_id}) as audit:
            data = await _client().get_member(member_id)
            audit.set_result(data)
            return _json(data)
    except CourtReserveError:
        raise


@mcp.tool()
async def create_member(
    first_name: str,
    last_name: str,
    email: str,
    phone: str | None = None,
    location_id: int | None = None,
    notes: str | None = None,
) -> str:
    """Create a new club member.

    Use when: "add Jane Doe to the club", "register a new member".

    Args:
        first_name: Member's first name (required).
        last_name: Member's last name (required).
        email: Primary email - used for login (required).
        phone: Optional phone number.
        location_id: Home location for multi-location clubs.
        notes: Internal admin notes.
    """
    payload: dict[str, Any] = {
        "firstName": first_name,
        "lastName": last_name,
        "email": email,
    }
    if phone is not None:
        payload["phone"] = phone
    if location_id is not None:
        payload["locationId"] = location_id
    if notes is not None:
        payload["notes"] = notes
    try:
        with audit_tool_call("create_member", payload) as audit:
            data = await _client().create_member(payload)
            audit.set_result(data)
            return _json(data)
    except CourtReserveError:
        raise


@mcp.tool()
async def update_member(
    member_id: int,
    first_name: str | None = None,
    last_name: str | None = None,
    email: str | None = None,
    phone: str | None = None,
    notes: str | None = None,
) -> str:
    """Update an existing member. Partial updates are supported.

    Use when: "change Jane's phone number", "fix typo in member 12345 email".
    Only fields passed in are updated.
    """
    payload: dict[str, Any] = {}
    if first_name is not None:
        payload["firstName"] = first_name
    if last_name is not None:
        payload["lastName"] = last_name
    if email is not None:
        payload["email"] = email
    if phone is not None:
        payload["phone"] = phone
    if notes is not None:
        payload["notes"] = notes
    try:
        with audit_tool_call("update_member", {"member_id": member_id, **payload}) as audit:
            data = await _client().update_member(member_id, payload)
            audit.set_result(data)
            return _json(data)
    except CourtReserveError:
        raise


@mcp.tool()
async def delete_member(member_id: int) -> str:
    """Remove a member from the club. Use with caution - often irreversible.

    Use when: "delete member 12345". Consider cancelling the membership
    instead - cancellation preserves the history while removing billing.
    """
    try:
        with audit_tool_call("delete_member", {"member_id": member_id}) as audit:
            await _client().delete_member(member_id)
            audit.set_result(None)
            return _json({"status": "deleted", "member_id": member_id})
    except CourtReserveError:
        raise


# --- Memberships -----------------------------------------------------------


@mcp.tool()
async def list_memberships(
    skip: int | None = None,
    take: int | None = None,
    member_id: int | None = None,
    location_id: int | None = None,
) -> str:
    """List memberships, optionally filtered by member or location.

    Use when: "what memberships are active?", "show member 12345's
    membership history", "list all memberships at location 1".
    """
    try:
        with audit_tool_call(
            "list_memberships",
            {"member_id": member_id, "location_id": location_id},
        ) as audit:
            data = await _client().list_memberships(
                skip=skip,
                take=take,
                member_id=member_id,
                location_id=location_id,
            )
            audit.set_result(data)
            return _json(data)
    except CourtReserveError:
        raise


@mcp.tool()
async def get_membership(membership_id: int) -> str:
    """Fetch a single membership by id - tier, status, dates, billing.

    Use when: "show membership 67890's full details".
    """
    try:
        with audit_tool_call("get_membership", {"membership_id": membership_id}) as audit:
            data = await _client().get_membership(membership_id)
            audit.set_result(data)
            return _json(data)
    except CourtReserveError:
        raise


@mcp.tool()
async def create_membership(
    member_id: int,
    tier: str,
    start_date: str | None = None,
    end_date: str | None = None,
    location_id: int | None = None,
) -> str:
    """Assign a membership tier to a member.

    Use when: "give Jane a Gold membership starting today".

    Args:
        member_id: Target member id.
        tier: Membership tier name as configured in CourtReserve (e.g. "Gold",
            "Family", "Junior"). Exact strings depend on club configuration.
        start_date: ISO date (YYYY-MM-DD). Defaults to today.
        end_date: ISO date (YYYY-MM-DD). Open-ended if omitted.
        location_id: Location (multi-location clubs only).
    """
    payload: dict[str, Any] = {"memberId": member_id, "tier": tier}
    if start_date is not None:
        payload["startDate"] = start_date
    if end_date is not None:
        payload["endDate"] = end_date
    if location_id is not None:
        payload["locationId"] = location_id
    try:
        with audit_tool_call("create_membership", payload) as audit:
            data = await _client().create_membership(payload)
            audit.set_result(data)
            return _json(data)
    except CourtReserveError:
        raise


@mcp.tool()
async def update_membership(
    membership_id: int,
    tier: str | None = None,
    end_date: str | None = None,
    status: str | None = None,
) -> str:
    """Update a membership tier, end date, or status.

    Use when: "extend membership 67890 to year-end", "change tier to Gold".
    """
    payload: dict[str, Any] = {}
    if tier is not None:
        payload["tier"] = tier
    if end_date is not None:
        payload["endDate"] = end_date
    if status is not None:
        payload["status"] = status
    try:
        with audit_tool_call(
            "update_membership",
            {"membership_id": membership_id, **payload},
        ) as audit:
            data = await _client().update_membership(membership_id, payload)
            audit.set_result(data)
            return _json(data)
    except CourtReserveError:
        raise


@mcp.tool()
async def cancel_membership(membership_id: int) -> str:
    """Cancel (terminate) a membership. Preserves the historical record.

    Use when: "cancel membership 67890". Preferable to deleting the member
    outright - keeps the audit trail.
    """
    try:
        with audit_tool_call("cancel_membership", {"membership_id": membership_id}) as audit:
            await _client().cancel_membership(membership_id)
            audit.set_result(None)
            return _json({"status": "cancelled", "membership_id": membership_id})
    except CourtReserveError:
        raise


# --- Families --------------------------------------------------------------


@mcp.tool()
async def list_families(
    skip: int | None = None,
    take: int | None = None,
    location_id: int | None = None,
) -> str:
    """List family accounts (linked members under a primary contact).

    Use when: "list all families", "find family accounts at our west location".
    """
    try:
        with audit_tool_call("list_families", {"location_id": location_id}) as audit:
            data = await _client().list_families(
                skip=skip,
                take=take,
                location_id=location_id,
            )
            audit.set_result(data)
            return _json(data)
    except CourtReserveError:
        raise


@mcp.tool()
async def get_family(family_id: int) -> str:
    """Fetch a single family account by id - includes linked members.

    Use when: "show family 555's profile - which members are linked?".
    """
    try:
        with audit_tool_call("get_family", {"family_id": family_id}) as audit:
            data = await _client().get_family(family_id)
            audit.set_result(data)
            return _json(data)
    except CourtReserveError:
        raise


@mcp.tool()
async def add_family_member(family_id: int, member_id: int, relationship: str | None = None) -> str:
    """Link an existing member into a family account.

    Use when: "add Sarah to the Doe family account".

    Args:
        family_id: Target family id.
        member_id: Member to add to the family.
        relationship: Optional relationship string ("spouse", "child", etc.).
    """
    payload: dict[str, Any] = {"memberId": member_id}
    if relationship is not None:
        payload["relationship"] = relationship
    try:
        with audit_tool_call("add_family_member", {"family_id": family_id, **payload}) as audit:
            data = await _client().add_family_member(family_id, payload)
            audit.set_result(data)
            return _json(data)
    except CourtReserveError:
        raise


# --- Reservations ----------------------------------------------------------


@mcp.tool()
async def list_reservations(
    skip: int | None = None,
    take: int | None = None,
    location_id: int | None = None,
    court_id: int | None = None,
    member_id: int | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> str:
    """List court reservations, with optional filters by location, court,
    member, and date range.

    Use when: "what reservations are on court 3 this Saturday?",
    "show all reservations for member 12345 in the next 30 days".

    Args:
        skip: Paging offset.
        take: Page size (default 100).
        location_id: Filter to one location.
        court_id: Filter to one court.
        member_id: Filter to one member's reservations.
        start_date: ISO date (YYYY-MM-DD) lower bound.
        end_date: ISO date (YYYY-MM-DD) upper bound.
    """
    try:
        with audit_tool_call(
            "list_reservations",
            {
                "location_id": location_id,
                "court_id": court_id,
                "member_id": member_id,
                "start_date": start_date,
                "end_date": end_date,
            },
        ) as audit:
            data = await _client().list_reservations(
                skip=skip,
                take=take,
                location_id=location_id,
                court_id=court_id,
                member_id=member_id,
                start_date=start_date,
                end_date=end_date,
            )
            audit.set_result(data)
            return _json(data)
    except CourtReserveError:
        raise


@mcp.tool()
async def get_reservation(reservation_id: int) -> str:
    """Fetch a single reservation by id - full player list, court, time, cost.

    Use when: "show reservation 8888 - who booked it?".
    """
    try:
        with audit_tool_call("get_reservation", {"reservation_id": reservation_id}) as audit:
            data = await _client().get_reservation(reservation_id)
            audit.set_result(data)
            return _json(data)
    except CourtReserveError:
        raise


@mcp.tool()
async def create_reservation(
    court_id: int,
    start_time: str,
    duration_minutes: int,
    primary_member_id: int,
    additional_member_ids: list[int] | None = None,
    notes: str | None = None,
) -> str:
    """Create a new court reservation.

    Use when: "book court 3 for Sarah at 2pm for 90 minutes with John".

    Args:
        court_id: Target court id.
        start_time: ISO datetime (YYYY-MM-DDTHH:MM:SS) in club local time.
        duration_minutes: Reservation length in minutes.
        primary_member_id: Booking member id.
        additional_member_ids: Optional list of additional member ids
            (for doubles, group play, etc.).
        notes: Optional admin notes.
    """
    payload: dict[str, Any] = {
        "courtId": court_id,
        "startTime": start_time,
        "durationMinutes": duration_minutes,
        "primaryMemberId": primary_member_id,
    }
    if additional_member_ids:
        payload["additionalMemberIds"] = additional_member_ids
    if notes is not None:
        payload["notes"] = notes
    try:
        with audit_tool_call("create_reservation", payload) as audit:
            data = await _client().create_reservation(payload)
            audit.set_result(data)
            return _json(data)
    except CourtReserveError:
        raise


@mcp.tool()
async def cancel_reservation(reservation_id: int) -> str:
    """Cancel (delete) a court reservation.

    Use when: "cancel reservation 8888". Sends a courtesy email to the
    primary member if CourtReserve is configured to do so.
    """
    try:
        with audit_tool_call("cancel_reservation", {"reservation_id": reservation_id}) as audit:
            await _client().cancel_reservation(reservation_id)
            audit.set_result(None)
            return _json({"status": "cancelled", "reservation_id": reservation_id})
    except CourtReserveError:
        raise


# --- Events & Programs -----------------------------------------------------


@mcp.tool()
async def list_events(
    skip: int | None = None,
    take: int | None = None,
    location_id: int | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> str:
    """List events (clinics, lessons, tournaments, round robins, open play).

    Use when: "what events are happening next month?", "list all tournaments
    in Q3".
    """
    try:
        with audit_tool_call(
            "list_events",
            {
                "location_id": location_id,
                "start_date": start_date,
                "end_date": end_date,
            },
        ) as audit:
            data = await _client().list_events(
                skip=skip,
                take=take,
                location_id=location_id,
                start_date=start_date,
                end_date=end_date,
            )
            audit.set_result(data)
            return _json(data)
    except CourtReserveError:
        raise


@mcp.tool()
async def get_event(event_id: int) -> str:
    """Fetch a single event by id - description, schedule, capacity, price.

    Use when: "show event 4444 - when does it start, what's the cost?".
    """
    try:
        with audit_tool_call("get_event", {"event_id": event_id}) as audit:
            data = await _client().get_event(event_id)
            audit.set_result(data)
            return _json(data)
    except CourtReserveError:
        raise


@mcp.tool()
async def list_event_registrations(
    event_id: int,
    skip: int | None = None,
    take: int | None = None,
) -> str:
    """List registrations (signups) for an event.

    Use when: "who's signed up for the Tuesday clinic?".
    """
    try:
        with audit_tool_call("list_event_registrations", {"event_id": event_id}) as audit:
            data = await _client().list_event_registrations(
                event_id,
                skip=skip,
                take=take,
            )
            audit.set_result(data)
            return _json(data)
    except CourtReserveError:
        raise


@mcp.tool()
async def register_for_event(event_id: int, member_id: int, notes: str | None = None) -> str:
    """Register a member for an event.

    Use when: "sign Sarah up for the Tuesday clinic".

    Args:
        event_id: Target event id.
        member_id: Member to register.
        notes: Optional notes (partner name, skill level, etc.).
    """
    payload: dict[str, Any] = {"memberId": member_id}
    if notes is not None:
        payload["notes"] = notes
    try:
        with audit_tool_call("register_for_event", {"event_id": event_id, **payload}) as audit:
            data = await _client().register_for_event(event_id, payload)
            audit.set_result(data)
            return _json(data)
    except CourtReserveError:
        raise


@mcp.tool()
async def cancel_event_registration(event_id: int, registration_id: int) -> str:
    """Cancel a member's event registration.

    Use when: "pull Sarah out of the Tuesday clinic".
    """
    try:
        with audit_tool_call(
            "cancel_event_registration",
            {
                "event_id": event_id,
                "registration_id": registration_id,
            },
        ) as audit:
            await _client().cancel_event_registration(event_id, registration_id)
            audit.set_result(None)
            return _json(
                {
                    "status": "cancelled",
                    "event_id": event_id,
                    "registration_id": registration_id,
                },
            )
    except CourtReserveError:
        raise


# --- Transactions ----------------------------------------------------------


@mcp.tool()
async def list_transactions(
    skip: int | None = None,
    take: int | None = None,
    location_id: int | None = None,
    member_id: int | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> str:
    """List payment transactions - charges, credits, refunds.

    Use when: "show me yesterday's revenue", "what did member 12345 spend
    this month?".

    Args:
        skip: Paging offset.
        take: Page size (default 100).
        location_id: Filter to one location.
        member_id: Filter to one member.
        start_date: ISO date lower bound.
        end_date: ISO date upper bound.
    """
    try:
        with audit_tool_call(
            "list_transactions",
            {
                "location_id": location_id,
                "member_id": member_id,
                "start_date": start_date,
                "end_date": end_date,
            },
        ) as audit:
            data = await _client().list_transactions(
                skip=skip,
                take=take,
                location_id=location_id,
                member_id=member_id,
                start_date=start_date,
                end_date=end_date,
            )
            audit.set_result(data)
            return _json(data)
    except CourtReserveError:
        raise


@mcp.tool()
async def get_transaction(transaction_id: int) -> str:
    """Fetch a single transaction by id - amount, type, payment method, status.

    Use when: "show transaction 9999 - what was it for?".
    """
    try:
        with audit_tool_call("get_transaction", {"transaction_id": transaction_id}) as audit:
            data = await _client().get_transaction(transaction_id)
            audit.set_result(data)
            return _json(data)
    except CourtReserveError:
        raise


# --- Courts ----------------------------------------------------------------


@mcp.tool()
async def list_courts(location_id: int | None = None) -> str:
    """List courts at one or all locations.

    Use when: "what courts do we have at location 1?", "list all 12 courts".
    """
    try:
        with audit_tool_call("list_courts", {"location_id": location_id}) as audit:
            data = await _client().list_courts(location_id=location_id)
            audit.set_result(data)
            return _json(data)
    except CourtReserveError:
        raise


@mcp.tool()
async def get_court(court_id: int) -> str:
    """Fetch a single court by id - surface type, location, hourly rate.

    Use when: "show court 5 - what's the surface and rate?".
    """
    try:
        with audit_tool_call("get_court", {"court_id": court_id}) as audit:
            data = await _client().get_court(court_id)
            audit.set_result(data)
            return _json(data)
    except CourtReserveError:
        raise


# --- Locations -------------------------------------------------------------


@mcp.tool()
async def list_locations() -> str:
    """List the club's locations (sites / branches).

    Use when: "list all our club locations". Single-location clubs get a
    1-item list.
    """
    try:
        with audit_tool_call("list_locations", {}) as audit:
            data = await _client().list_locations()
            audit.set_result(data)
            return _json(data)
    except CourtReserveError:
        raise


@mcp.tool()
async def get_location(location_id: int) -> str:
    """Fetch a single location by id - address, hours, contact info.

    Use when: "show our downtown location's details".
    """
    try:
        with audit_tool_call("get_location", {"location_id": location_id}) as audit:
            data = await _client().get_location(location_id)
            audit.set_result(data)
            return _json(data)
    except CourtReserveError:
        raise


def main() -> None:
    try:
        mcp.run()
    except CourtReserveAuthError as e:
        log.error("server.auth_failed_on_start", error=str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
