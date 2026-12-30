"""Keeps the database tests away from any real database.

The graph code deletes whole tables, and the app's own settings default to the real
database on port 5432. So these tests never read those settings. They connect only to the
URL in RTT_TEST_DATABASE_URL, and only if it cannot be the real one.
"""
from __future__ import annotations

from sqlalchemy.engine import URL, make_url

VARIABLE = "RTT_TEST_DATABASE_URL"
_REAL_PORT = 5432
_NAME_SUFFIX = "_test"


class UnsafeDatabaseError(RuntimeError):
    """The URL could point at a real database."""


def require_test_database(raw_url: str) -> URL:
    """Return the parsed URL, or raise if it could point at a real database."""
    url = make_url(raw_url)
    if url.query:
        # "?host=" and "?port=" override the parts checked below.
        raise UnsafeDatabaseError(f"{VARIABLE} must not have query parameters.")
    if url.port is None or url.port == _REAL_PORT:
        raise UnsafeDatabaseError(
            f"{VARIABLE} must name a port other than {_REAL_PORT}, where the real database "
            "listens. A URL without a port uses that one too."
        )
    if not (url.database or "").endswith(_NAME_SUFFIX):
        raise UnsafeDatabaseError(f"The database in {VARIABLE} must end in '{_NAME_SUFFIX}'.")
    return url
