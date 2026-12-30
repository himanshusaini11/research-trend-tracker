"""The guard that stops the database tests from reaching a real database."""
from __future__ import annotations

import pytest

from tests.database.guard import UnsafeDatabaseError, require_test_database


def test_accepts_a_test_database_on_another_port() -> None:
    url = require_test_database("postgresql+asyncpg://u:p@localhost:55432/rtt_test")

    assert (url.port, url.database) == (55432, "rtt_test")


@pytest.mark.parametrize(
    ("raw_url", "reason"),
    [
        ("postgresql+asyncpg://u:p@localhost:5432/rtt_test", "port other than 5432"),
        ("postgresql+asyncpg://u:p@localhost/rtt_test", "without a port"),
        ("postgresql+asyncpg://u:p@localhost:55432/rtt", "must end in '_test'"),
        ("postgresql+asyncpg://u:p@localhost:55432", "must end in '_test'"),
        ("postgresql+asyncpg://u:p@localhost:55432/rtt_test?port=5432", "query parameters"),
        ("postgresql+asyncpg://u:p@/rtt_test?host=localhost:5432", "query parameters"),
    ],
)
def test_refuses_anything_that_could_be_the_real_database(raw_url: str, reason: str) -> None:
    with pytest.raises(UnsafeDatabaseError, match=reason):
        require_test_database(raw_url)
