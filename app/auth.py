import os
from dataclasses import dataclass
from typing import FrozenSet

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer


bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AuthenticatedPrincipal:
    """Identity and permissions derived only from a verified access token."""

    user_id: str
    permissions: FrozenSet[str]
    roles: FrozenSet[str]


def _required_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Authentication is not configured: {name} is missing.",
        )
    return value


def decode_access_token(token: str) -> AuthenticatedPrincipal:
    """Verify an RS256 access token and extract trusted identity claims."""
    public_key = _required_env("JWT_PUBLIC_KEY").replace("\\n", "\n")
    issuer = _required_env("JWT_ISSUER")
    audience = _required_env("JWT_AUDIENCE")

    try:
        claims = jwt.decode(
            token,
            key=public_key,
            algorithms=["RS256"],
            issuer=issuer,
            audience=audience,
            options={"require": ["exp", "iss", "aud", "sub"]},
            leeway=30,
        )
    except jwt.InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired access token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    user_id = claims.get("sub")
    permissions = claims.get("permissions", [])
    roles = claims.get("roles", [])

    if not isinstance(user_id, str) or not user_id.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Access token has an invalid subject.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not isinstance(permissions, list) or not all(
        isinstance(item, str) and item for item in permissions
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Access token has invalid permissions.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not isinstance(roles, list) or not all(
        isinstance(item, str) and item for item in roles
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Access token has invalid roles.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return AuthenticatedPrincipal(
        user_id=user_id,
        permissions=frozenset(permissions),
        roles=frozenset(roles),
    )


async def get_current_principal(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> AuthenticatedPrincipal:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Bearer access token required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return decode_access_token(credentials.credentials)
