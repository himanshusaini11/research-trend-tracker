"""The app must refuse to start on a blank secret."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Settings


def _refused_fields(exc: ValidationError) -> list[str]:
    return [str(error["loc"][0]) for error in exc.errors()]


def test_blank_postgres_password_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "")
    monkeypatch.setenv("JWT_SECRET", "unused")

    with pytest.raises(ValidationError) as caught:
        Settings()

    assert _refused_fields(caught.value) == ["postgres_password"]


def test_blank_jwt_secret_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "unused")
    monkeypatch.setenv("JWT_SECRET", "")

    with pytest.raises(ValidationError) as caught:
        Settings()

    assert _refused_fields(caught.value) == ["jwt_secret"]
