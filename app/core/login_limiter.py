from __future__ import annotations

import hashlib
import math

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import settings
from app.core.exceptions import CacheError, RateLimitExceededError


class LoginLimiter:
    """Blocks an email after too many failed logins, until a fixed window has passed.

    All spellings of an email share one block, but each spelling has its own counter in it.
    Accounts are matched by exact spelling, so someone else can own "Me@example.com", and
    their successful login must not clear the guesses made against "me@example.com":
        rtt:login:<sha256 of the lowercased email>  ->  {sha256 of the exact email: attempts}
    The hashes are there so that Redis never holds the address.

    An attempt is counted before the password is checked. Counting afterwards would let
    parallel guesses through before the first of them is recorded.

    It sets no timeout of its own: the caller puts one around the whole login.
    """

    def __init__(self, redis: Redis) -> None:  # type: ignore[type-arg]
        self._redis = redis

    async def count_attempt(self, email: str) -> None:
        """Count one attempt. Raises RateLimitExceededError when the email is blocked."""
        key = self._key(email)
        window = settings.login_window_seconds
        try:
            async with self._redis.pipeline(transaction=True) as pipe:
                pipe.hincrby(key, _sha256(email), 1)
                pipe.expire(key, window, nx=True)  # the first attempt sets the end, no other
                pipe.hvals(key)
                pipe.pttl(key)
                _, _, counts, milliseconds_left = await pipe.execute()
        except (RedisError, OSError) as exc:
            raise CacheError("Could not count the login attempt", detail=str(exc)) from exc

        if sum(int(count) for count in counts) > settings.login_max_failures:
            seconds = max(1, math.ceil(milliseconds_left / 1000))
            raise RateLimitExceededError(
                f"Too many failed logins. Try again in {_readable(seconds)}.",
                retry_after_seconds=seconds,
            )

    async def clear(self, email: str) -> None:
        """Forget the attempts for this exact email, after a successful login."""
        try:
            await self._redis.hdel(self._key(email), _sha256(email))  # type: ignore[misc]
        except (RedisError, OSError) as exc:
            raise CacheError("Could not clear the login attempts", detail=str(exc)) from exc

    @staticmethod
    def _key(email: str) -> str:
        return f"rtt:login:{_sha256(email.lower())}"


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _readable(seconds: int) -> str:
    """The wait in words, rounded up: "15 minutes", "1 minute", "40 seconds"."""
    if seconds >= 60:
        count, unit = math.ceil(seconds / 60), "minute"
    else:
        count, unit = seconds, "second"
    return f"{count} {unit}" if count == 1 else f"{count} {unit}s"
