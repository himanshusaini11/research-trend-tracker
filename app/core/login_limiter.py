from __future__ import annotations

import hashlib
import math

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import settings
from app.core.exceptions import CacheError, RateLimitExceededError


class LoginLimiter:
    """Blocks an email after too many failed logins, until a fixed window has passed.

    One counter per email, stored under a hash so that Redis never holds the address:
        rtt:login:<sha256 of the lowercased email>  ->  attempts in this window

    An attempt is counted before the password is checked. Counting afterwards would let
    parallel guesses through before the first of them is recorded.

    It sets no timeout of its own: the caller puts one around the whole login.
    """

    def __init__(self, redis: Redis) -> None:  # type: ignore[type-arg]
        self._redis = redis

    async def count_attempt(self, email: str) -> None:
        """Count one attempt. Raises RateLimitExceededError when the email is blocked."""
        key = self._key(email)
        try:
            async with self._redis.pipeline(transaction=True) as pipe:
                # Only the first attempt creates the key, so only that one sets its expiry.
                pipe.set(key, 0, ex=settings.login_window_seconds, nx=True)
                pipe.incr(key)
                pipe.pttl(key)
                _, attempts, milliseconds_left = await pipe.execute()
        except (RedisError, OSError) as exc:
            raise CacheError("Could not count the login attempt", detail=str(exc)) from exc

        if attempts > settings.login_max_failures:
            seconds = max(1, math.ceil(milliseconds_left / 1000))
            raise RateLimitExceededError(
                f"Too many failed logins. Try again in {_readable(seconds)}.",
                retry_after_seconds=seconds,
            )

    async def clear(self, email: str) -> None:
        """Forget the attempts for this email, after a successful login."""
        try:
            await self._redis.delete(self._key(email))
        except (RedisError, OSError) as exc:
            raise CacheError("Could not clear the login attempts", detail=str(exc)) from exc

    @staticmethod
    def _key(email: str) -> str:
        return f"rtt:login:{hashlib.sha256(email.lower().encode()).hexdigest()}"


def _readable(seconds: int) -> str:
    """The wait in words, rounded up: "15 minutes", "1 minute", "40 seconds"."""
    if seconds >= 60:
        count, unit = math.ceil(seconds / 60), "minute"
    else:
        count, unit = seconds, "second"
    return f"{count} {unit}" if count == 1 else f"{count} {unit}s"
