# Changelog

All notable changes to this project will be documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.0] - 2026-07-09

### Added

- Initial release.
- 22 MCP tools covering CourtReserve's REST API surface.
- Member CRUD (`list_members`, `get_member`, `create_member`, `update_member`, `delete_member`).
- Membership lifecycle (`list_memberships`, `get_membership`, `create_membership`, `update_membership`, `cancel_membership`).
- Family accounts (`list_families`, `get_family`, `add_family_member`).
- Court reservations (`list_reservations`, `get_reservation`, `create_reservation`, `cancel_reservation`) + `iter_reservations` async iterator.
- Events + registrations (`list_events`, `get_event`, `list_event_registrations`, `register_for_event`, `cancel_event_registration`).
- Transactions (`list_transactions`, `get_transaction`) + `iter_transactions` async iterator.
- Courts (`list_courts`, `get_court`).
- Locations (`list_locations`, `get_location`).
- `health_check` diagnostic.
- HTTP Basic auth with `COURTRESERVE_USERNAME` (`Org_<id>`) + `COURTRESERVE_PASSWORD`.
- Typed exception hierarchy with structured fields (per engineering-playbook §3d).
- Application-level retry with exponential backoff + jitter, honoring `Retry-After`.
- JSONL audit logging with secret redaction.
- isError-compliance per Blackwell MCP security audit pattern.
- 30 tests (respx + pytest-asyncio + hypothesis property tests).
- `ruff` (full rule set) + `ruff format` + `mypy --strict` all clean.