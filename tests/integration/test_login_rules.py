"""Password rules, and the block after repeated failed logins.

Every test here uses the throwaway Redis from `conftest.py`, or a fake one that refuses or
goes silent. None may reach the Redis named in the settings.
"""
from __future__ import annotations

import asyncio
import re
import socket
import threading
import time
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import bcrypt
import pytest
import redis.asyncio as aioredis
from httpx import AsyncClient, Response
from redis.asyncio import Redis
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.api.deps import get_db
from app.api.routers import auth as auth_router
from app.core.cache import get_redis
from app.core.config import settings
from app.core.exceptions import RateLimitExceededError
from app.core.login_limiter import LoginLimiter
from app.core.models import User
from app.main import app

_KNOWN = "known@example.com"
_UNKNOWN = "ghost@example.com"
_SHORT_PASSWORD = "old-pw"  # below today's minimum, as an older account may have
_TOO_LONG = "x" * 73

# The whole login must answer within this, whatever Redis does.
_ANSWER_LIMIT_SECONDS = 2.0

_PARALLEL_LOGINS = 20


@pytest.fixture
async def known_user(test_db: AsyncSession) -> User:
    """Inserted directly, because registering now refuses a password this short."""
    hashed = bcrypt.hashpw(_SHORT_PASSWORD.encode(), bcrypt.gensalt(rounds=4)).decode()
    user = User(email=_KNOWN, password_hash=hashed)
    test_db.add(user)
    await test_db.flush()
    return user


async def _login(client: AsyncClient, email: str, password: str) -> Response:
    return await client.post("/api/auth/login", json={"email": email, "password": password})


async def _register(client: AsyncClient, password: str) -> Response:
    return await client.post(
        "/api/auth/register", json={"email": "new@example.com", "password": password}
    )


async def _fail_five_times(client: AsyncClient, email: str) -> None:
    for _ in range(5):
        assert (await _login(client, email, "wrong")).status_code == 401


async def _only_key(redis: Redis) -> str:
    keys = await redis.keys("*")
    assert len(keys) == 1
    return keys[0]


# ---------------------------------------------------------------------------
# Password length
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "password",
    [
        pytest.param("x" * 11, id="11 characters"),
        pytest.param(_TOO_LONG, id="73 bytes"),
        pytest.param("€" * 25, id="25 characters, 75 bytes"),
    ],
)
async def test_register_refuses_password_outside_the_limits(
    test_client: AsyncClient, password: str
) -> None:
    resp = await _register(test_client, password)

    assert resp.status_code == 422
    assert "password" in resp.json()["detail"].lower()
    assert password not in resp.text


@pytest.mark.parametrize(
    "password",
    [
        pytest.param("x" * 12, id="12 characters"),
        pytest.param("x" * 72, id="72 bytes"),
        pytest.param("€" * 24, id="24 characters, 72 bytes"),
    ],
)
async def test_register_accepts_password_at_the_limits(
    test_client: AsyncClient, password: str
) -> None:
    assert (await _register(test_client, password)).status_code == 201


async def test_login_still_works_with_an_old_short_password(
    test_client: AsyncClient, known_user: User
) -> None:
    assert (await _login(test_client, _KNOWN, _SHORT_PASSWORD)).status_code == 200


@pytest.mark.parametrize("email", [_KNOWN, _UNKNOWN])
async def test_login_with_too_long_a_password_is_simply_wrong(
    test_client: AsyncClient, known_user: User, email: str
) -> None:
    assert (await _login(test_client, email, _TOO_LONG)).status_code == 401


# ---------------------------------------------------------------------------
# The block
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("email", [_KNOWN, _UNKNOWN])
async def test_sixth_attempt_is_blocked_whether_or_not_the_account_exists(
    test_client: AsyncClient, known_user: User, email: str
) -> None:
    await _fail_five_times(test_client, email)

    resp = await _login(test_client, email, "wrong")

    assert resp.status_code == 429
    assert 0 < int(resp.headers["Retry-After"]) <= 15 * 60
    assert resp.json()["detail"] == "Too many failed logins. Try again in 15 minutes."


async def test_right_password_is_blocked_too(
    test_client: AsyncClient, known_user: User
) -> None:
    await _fail_five_times(test_client, _KNOWN)

    resp = await _login(test_client, _KNOWN, _SHORT_PASSWORD)

    assert resp.status_code == 429
    assert "Retry-After" in resp.headers


async def test_block_covers_every_spelling_of_the_email(
    test_client: AsyncClient, known_user: User
) -> None:
    await _fail_five_times(test_client, _KNOWN.upper())

    assert (await _login(test_client, _KNOWN, _SHORT_PASSWORD)).status_code == 429


async def test_block_leaves_other_emails_alone(
    test_client: AsyncClient, known_user: User
) -> None:
    await _fail_five_times(test_client, _UNKNOWN)

    assert (await _login(test_client, _KNOWN, _SHORT_PASSWORD)).status_code == 200


async def test_email_is_not_stored_in_redis(
    test_client: AsyncClient, test_redis: Redis
) -> None:
    await _login(test_client, _UNKNOWN, "wrong")

    key = await _only_key(test_redis)
    assert re.fullmatch(r"rtt:login:[0-9a-f]{64}", key)
    [field] = await test_redis.hkeys(key)
    assert re.fullmatch(r"[0-9a-f]{64}", field)


async def test_blocked_attempt_does_not_move_the_end_of_the_block(
    test_client: AsyncClient, test_redis: Redis
) -> None:
    await _login(test_client, _UNKNOWN, "wrong")
    key = await _only_key(test_redis)
    end_after_first = await test_redis.pexpiretime(key)
    assert end_after_first > 0

    for _ in range(4):
        await _login(test_client, _UNKNOWN, "wrong")
    assert (await _login(test_client, _UNKNOWN, "wrong")).status_code == 429

    assert await test_redis.pexpiretime(key) == end_after_first


async def test_block_ends(
    test_client: AsyncClient,
    test_redis: Redis,
    known_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "login_window_seconds", 1)
    await _fail_five_times(test_client, _KNOWN)
    blocked = await _login(test_client, _KNOWN, _SHORT_PASSWORD)
    assert blocked.status_code == 429
    assert blocked.headers["Retry-After"] == "1"
    assert blocked.json()["detail"] == "Too many failed logins. Try again in 1 second."

    async with asyncio.timeout(5):
        while await test_redis.keys("*"):
            await asyncio.sleep(0.05)

    assert (await _login(test_client, _KNOWN, _SHORT_PASSWORD)).status_code == 200


async def test_success_clears_the_count(test_client: AsyncClient, known_user: User) -> None:
    for _ in range(4):
        assert (await _login(test_client, _KNOWN, "wrong")).status_code == 401
    assert (await _login(test_client, _KNOWN, _SHORT_PASSWORD)).status_code == 200

    await _fail_five_times(test_client, _KNOWN)
    assert (await _login(test_client, _KNOWN, "wrong")).status_code == 429


async def test_login_on_another_spelling_does_not_clear_the_guesses(
    test_client: AsyncClient, test_db: AsyncSession, known_user: User
) -> None:
    """Emails are matched by exact spelling, so an attacker can own KNOWN@example.com."""
    test_db.add(User(email=_KNOWN.upper(), password_hash=known_user.password_hash))
    await test_db.flush()
    for _ in range(4):
        assert (await _login(test_client, _KNOWN, "wrong")).status_code == 401

    assert (await _login(test_client, _KNOWN.upper(), _SHORT_PASSWORD)).status_code == 200

    assert (await _login(test_client, _KNOWN, "wrong")).status_code == 401
    assert (await _login(test_client, _KNOWN, "wrong")).status_code == 429


async def test_parallel_guesses_do_not_get_past_the_limit(test_redis: Redis) -> None:
    # Called directly: test_client gives every request the same database session.
    limiter = LoginLimiter(test_redis)

    results = await asyncio.gather(
        *(limiter.count_attempt(_KNOWN) for _ in range(30)), return_exceptions=True
    )

    assert results.count(None) == 5
    assert sum(isinstance(r, RateLimitExceededError) for r in results) == 25
    assert await test_redis.ttl(await _only_key(test_redis)) > 0


# ---------------------------------------------------------------------------
# Many logins at once
# ---------------------------------------------------------------------------

@pytest.fixture
async def accounts_every_session_sees(
    test_db_engine: AsyncEngine,
) -> AsyncGenerator[list[str], None]:
    """Accounts that are committed, so that other database sessions see them. Deleted afterwards.

    One hash serves them all. It has bcrypt's default cost, which is what registering gives
    and what every password check then has to pay.
    """
    hashed = bcrypt.hashpw(_SHORT_PASSWORD.encode(), bcrypt.gensalt()).decode()
    emails = [f"parallel-{number}@example.com" for number in range(_PARALLEL_LOGINS)]
    sessions = async_sessionmaker(test_db_engine, expire_on_commit=False)
    async with sessions() as session:
        session.add_all([User(email=email, password_hash=hashed) for email in emails])
        await session.commit()
    try:
        yield emails
    finally:
        async with sessions() as session:
            await session.execute(delete(User).where(User.email.in_(emails)))
            await session.commit()


async def test_parallel_correct_logins_all_succeed(
    test_client: AsyncClient,
    test_redis: Redis,
    test_db_engine: AsyncEngine,
    accounts_every_session_sees: list[str],
) -> None:
    """The password check is slow on purpose. One login must not make the others wait for it."""
    # test_client gives every request the same database session, which parallel requests
    # can't share. Here each request gets its own, as in the running app.
    sessions = async_sessionmaker(test_db_engine, expire_on_commit=False)

    async def _one_session_per_request() -> AsyncGenerator[AsyncSession, None]:
        async with sessions() as session:
            yield session
            await session.commit()

    app.dependency_overrides[get_db] = _one_session_per_request

    responses = await asyncio.gather(
        *(_login(test_client, email, _SHORT_PASSWORD) for email in accounts_every_session_sees)
    )

    assert [resp.status_code for resp in responses] == [200] * _PARALLEL_LOGINS
    assert await test_redis.keys("*") == []  # no attempt is left counted


async def test_slow_password_check_is_not_an_outage(
    test_client: AsyncClient, known_user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The time limit is for Redis alone. A password check that takes longer is still a login."""
    limit = 0.25
    monkeypatch.setattr(settings, "login_redis_timeout_seconds", limit)
    real_check = auth_router._verify_password

    def _slow_check(password: str, hashed: str) -> bool:
        time.sleep(2 * limit)
        return real_check(password, hashed)

    monkeypatch.setattr(auth_router, "_verify_password", _slow_check)

    assert (await _login(test_client, _KNOWN, _SHORT_PASSWORD)).status_code == 200


async def test_registering_hashes_the_password_off_the_event_loop(
    test_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On the event loop, one registration would hold up every other request, logins included."""
    hashed_in: list[int] = []
    real_hash = auth_router._hash_password

    def _hash_and_note_the_thread(password: str) -> str:
        hashed_in.append(threading.get_ident())
        return real_hash(password)

    monkeypatch.setattr(auth_router, "_hash_password", _hash_and_note_the_thread)

    assert (await _register(test_client, "x" * 12)).status_code == 201

    assert len(hashed_in) == 1
    assert hashed_in[0] != threading.get_ident()  # this test runs on the event loop's thread


# ---------------------------------------------------------------------------
# Redis down: 503, soon, and never a login without a limit
# ---------------------------------------------------------------------------

@asynccontextmanager
async def _app_uses_redis_at(host: str, port: int) -> AsyncIterator[None]:
    """Point the app at another Redis, with a client as plain as the app's own."""
    client = aioredis.from_url(f"redis://{host}:{port}/0", decode_responses=True)

    async def _override() -> AsyncGenerator[Redis, None]:
        yield client

    app.dependency_overrides[get_redis] = _override
    try:
        yield
    finally:
        await client.aclose()


@asynccontextmanager
async def _tcp_server(
    handler: Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]],
) -> AsyncIterator[int]:
    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()


async def _assert_503_in_time(client: AsyncClient, password: str) -> None:
    started = time.monotonic()
    async with asyncio.timeout(5):  # so that a hang fails the test instead of the run
        resp = await _login(client, _KNOWN, password)
    elapsed = time.monotonic() - started

    assert resp.status_code == 503
    assert resp.json()["detail"] == "Login is not available right now. Try again in a moment."
    assert elapsed < _ANSWER_LIMIT_SECONDS


async def test_redis_refusing_the_connection_gives_503(
    test_client: AsyncClient, known_user: User
) -> None:
    # Closed again before use: macOS stays silent on a port that is bound but not listening.
    with socket.socket() as placeholder:
        placeholder.bind(("127.0.0.1", 0))
        free_port = placeholder.getsockname()[1]
    with pytest.raises(ConnectionRefusedError):
        await asyncio.open_connection("127.0.0.1", free_port)

    async with _app_uses_redis_at("127.0.0.1", free_port):
        await _assert_503_in_time(test_client, _SHORT_PASSWORD)


async def test_silent_redis_gives_503(test_client: AsyncClient, known_user: User) -> None:
    async def _accept_and_say_nothing(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        while await reader.read(4096):
            pass
        writer.close()

    async with _tcp_server(_accept_and_say_nothing) as port:
        async with _app_uses_redis_at("127.0.0.1", port):
            await _assert_503_in_time(test_client, _SHORT_PASSWORD)


async def test_redis_going_silent_before_the_count_is_cleared_gives_503(
    test_client: AsyncClient,
    known_user: User,
    test_redis: Redis,
    test_redis_address: tuple[str, int],
) -> None:
    """The first call is answered by a real Redis. The second, an HDEL, never is."""
    swallowed: list[bytes] = []

    async def _forward_until_hdel(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        upstream_reader, upstream_writer = await asyncio.open_connection(*test_redis_address)

        async def _answers() -> None:
            while data := await upstream_reader.read(4096):
                writer.write(data)

        answers = asyncio.create_task(_answers())
        while data := await reader.read(4096):
            if swallowed or b"\r\nHDEL\r\n" in data:
                swallowed.append(data)
            else:
                upstream_writer.write(data)
        answers.cancel()
        upstream_writer.close()
        writer.close()

    async with _tcp_server(_forward_until_hdel) as port:
        async with _app_uses_redis_at("127.0.0.1", port):
            await _assert_503_in_time(test_client, _SHORT_PASSWORD)

    assert len(swallowed) == 1  # it did reach the second call
    assert await test_redis.hvals(await _only_key(test_redis)) == ["1"]  # and the first counted
