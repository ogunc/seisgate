"""Request dependencies."""

from __future__ import annotations

from typing import Annotated

from fastapi import Header

from seisgate.providers.base import Credentials


def provider_credentials(
    x_provider_username: Annotated[str | None, Header()] = None,
    x_provider_password: Annotated[str | None, Header()] = None,
    x_provider_token: Annotated[str | None, Header()] = None,
) -> Credentials | None:
    """Per request provider credentials from X-Provider-* headers. Never stored or logged."""
    if x_provider_username is None and x_provider_password is None and x_provider_token is None:
        return None
    return Credentials.model_validate(
        {
            "username": x_provider_username,
            "password": x_provider_password,
            "token": x_provider_token,
        }
    )
