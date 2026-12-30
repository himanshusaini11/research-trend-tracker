"""A session on a migrated database, for tests that need AGE, pgvector or the migrations."""
from __future__ import annotations

import os
from collections.abc import AsyncGenerator

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from tests.database.guard import VARIABLE, require_test_database


@pytest_asyncio.fixture
async def migrated_db() -> AsyncGenerator[AsyncSession, None]:
    """One session per test. Everything it writes is rolled back."""
    raw_url = os.environ.get(VARIABLE)
    if not raw_url:
        pytest.skip(f"{VARIABLE} is not set")

    # NullPool: the graph code changes search_path, and a pooled connection would keep it.
    engine = create_async_engine(require_test_database(raw_url), poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session:
            yield session
            await session.rollback()
    finally:
        await engine.dispose()
