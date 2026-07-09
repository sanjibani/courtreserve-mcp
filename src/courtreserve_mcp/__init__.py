"""courtreserve_mcp - public surface.

NOTE: ``__version__`` is defined BEFORE any subpackage import. ``client.py``
imports ``from . import __version__`` (for the User-Agent header) so the
version must be resolvable at the moment ``client`` is loaded.
"""

__version__ = "0.1.0"

from .client import CourtReserveClient
from .exceptions import (
    CourtReserveAPIError,
    CourtReserveAuthError,
    CourtReserveConnectionError,
    CourtReserveNotFoundError,
    CourtReserveRateLimitError,
)
from .server import main, mcp

__all__ = [
    "CourtReserveAPIError",
    "CourtReserveAuthError",
    "CourtReserveClient",
    "CourtReserveConnectionError",
    "CourtReserveNotFoundError",
    "CourtReserveRateLimitError",
    "main",
    "mcp",
]
