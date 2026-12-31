"""Auth router — email/password registration, login, and demo token endpoints."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import bcrypt as _bcrypt
from fastapi import APIRouter, Depends, HTTPException, Request, status
from jose import jwt
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_db, get_login_limiter
from app.core.config import settings
from app.core.exceptions import (
    AuthenticationError,
    CacheError,
    RateLimitExceededError,
    ValidationError,
)
from app.core.logger import get_logger
from app.core.login_limiter import LoginLimiter
from app.core.models import User

router = APIRouter(tags=["auth"])
log = get_logger(__name__)


def _hash_password(password: str) -> str:
    return _bcrypt.hashpw(password.encode(), _bcrypt.gensalt()).decode()


def _verify_password(password: str, hashed: str) -> bool:
    if _is_too_long(password):  # bcrypt raises an error, but it is simply a wrong password
        return False
    return _bcrypt.checkpw(password.encode(), hashed.encode())


def _is_too_long(password: str) -> bool:
    return len(password.encode()) > settings.password_max_bytes


def _check_new_password(password: str) -> None:
    """Raise ValidationError for a password that may not be registered.

    Not used at login: accounts from before this rule may have a shorter one. Not a
    schema rule either, because FastAPI repeats a refused value in its answer.
    """
    if len(password) < settings.password_min_length:
        raise ValidationError(
            f"Use a password of at least {settings.password_min_length} characters."
        )
    if _is_too_long(password):
        raise ValidationError(
            f"This password is too long. The limit is {settings.password_max_bytes} bytes: "
            "a plain letter or digit takes one, other characters take more."
        )


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

class RegisterRequest(BaseModel):
    email: str
    password: str


class LoginRequest(BaseModel):
    email: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class UserResponse(BaseModel):
    id: str
    email: str
    created_at: datetime


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_token(data: dict[str, Any], hours: int = 24) -> str:
    """Encode a JWT with the given payload and an expiry of *hours* from now."""
    payload = data.copy()
    payload["exp"] = datetime.now(UTC) + timedelta(hours=hours)
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
async def register(
    body: RegisterRequest,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    """Register a new user with email + password and return a JWT access token."""
    try:
        _check_new_password(body.password)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=exc.message
        ) from exc

    existing = (
        await db.execute(select(User).where(User.email == body.email))
    ).scalar_one_or_none()
    if existing:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email already registered")

    # bcrypt is slow on purpose. In a thread, so that other requests go on meanwhile.
    password_hash = await asyncio.to_thread(_hash_password, body.password)
    user = User(email=body.email, password_hash=password_hash)
    db.add(user)
    await db.flush()  # populate user.id before encoding

    token = _make_token({"sub": str(user.id), "email": user.email, "is_admin": user.is_admin})
    return TokenResponse(access_token=token)


async def _authenticate(body: LoginRequest, db: AsyncSession, limiter: LoginLimiter) -> User:
    """Return the user, or raise a typed error. Counts the attempt before the check.

    Each of the two Redis calls has its own time limit, and raises TimeoutError past it. A
    Redis that accepts the connection and then stays silent would otherwise hang the login.
    The password check between them has no limit: it is slow on purpose, and when many
    logins arrive together it waits for a free thread.
    """
    async with asyncio.timeout(settings.login_redis_timeout_seconds):
        await limiter.count_attempt(body.email)

    user = (
        await db.execute(select(User).where(User.email == body.email))
    ).scalar_one_or_none()
    # bcrypt is slow on purpose. In a thread, so that other requests go on meanwhile.
    if not user or not await asyncio.to_thread(
        _verify_password, body.password, user.password_hash
    ):
        raise AuthenticationError("Invalid email or password")

    async with asyncio.timeout(settings.login_redis_timeout_seconds):
        await limiter.clear(body.email)
    return user


@router.post("/login", response_model=TokenResponse)
async def login(
    body: LoginRequest,
    db: AsyncSession = Depends(get_db),
    limiter: LoginLimiter = Depends(get_login_limiter),
) -> TokenResponse:
    """Authenticate with email + password and return a JWT access token (24 h expiry).

    Too many failed logins block the email for a while: 429, with a Retry-After header.
    When Redis fails or does not answer in time, nobody can log in: 503.
    """
    try:
        user = await _authenticate(body, db, limiter)
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail=exc.message
        ) from exc
    except RateLimitExceededError as exc:
        # The wait is in the text too: a browser can't read the header from another origin.
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=exc.message,
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc
    except (CacheError, TimeoutError) as exc:
        log.warning("login_unavailable", reason=type(exc).__name__, error=str(exc))
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Login is not available right now. Try again in a moment.",
        ) from exc

    user.last_login = datetime.now(UTC)
    token = _make_token({"sub": str(user.id), "email": user.email, "is_admin": user.is_admin})
    return TokenResponse(access_token=token)


@router.get("/me", response_model=UserResponse)
async def me(
    current_user: dict[str, Any] = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    """Return the currently authenticated user's profile."""
    user_id = current_user.get("sub")
    if not user_id or user_id == "demo":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Demo accounts have no profile")

    user = (
        await db.execute(select(User).where(User.id == user_id))
    ).scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    return UserResponse(id=str(user.id), email=user.email, created_at=user.created_at)


@router.get("/demo", response_model=TokenResponse)
async def demo_token(request: Request) -> TokenResponse:
    """Return a short-lived read-only demo JWT (1 h, no registration required).

    The token carries ``role='demo'`` which restricts callers to GET requests only.
    """
    token = _make_token({"sub": "demo", "role": "demo"}, hours=1)
    return TokenResponse(access_token=token)
