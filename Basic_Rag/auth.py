import logging
from dataclasses import dataclass
from uuid import UUID

import jwt
from fastapi import Request
from fastapi.concurrency import run_in_threadpool

from . import config
from .errors import ApiError
from .logging_setup import user_id_var

logger = logging.getLogger(__name__)

# Supabase signs access tokens with an asymmetric key published at this JWKS URL.
# Only asymmetric algorithms are accepted, so a token cannot be forged with a
# shared secret or "none".
ALLOWED_ALGORITHMS = ["ES256", "RS256"]
AUDIENCE = "authenticated"
SIGN_IN_AGAIN = "Your session is no longer valid. Please sign in again."

_jwks_client = None


@dataclass(frozen=True)
class User:
    id: UUID
    email: str | None


def _issuer():
    return f"{config.SUPABASE_URL}/auth/v1"


def _get_jwks_client():
    global _jwks_client
    if _jwks_client is None:
        if not config.SUPABASE_URL:
            raise ApiError(503, "auth_not_configured", "Sign-in is not configured on the server.")
        _jwks_client = jwt.PyJWKClient(f"{_issuer()}/.well-known/jwks.json", lifespan=3600, timeout=10)
    return _jwks_client


def verify_token(token, jwks_client=None):
    client = jwks_client or _get_jwks_client()
    try:
        signing_key = client.get_signing_key_from_jwt(token)
    except jwt.PyJWKClientConnectionError as error:
        logger.error("could not fetch sign-in keys", extra={"error": str(error)})
        raise ApiError(503, "auth_unavailable", "Sign-in could not be checked right now. Please try again.") from error
    except (jwt.PyJWKClientError, jwt.InvalidTokenError) as error:
        raise ApiError(401, "invalid_token", SIGN_IN_AGAIN) from error

    try:
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=ALLOWED_ALGORITHMS,
            audience=AUDIENCE,
            issuer=_issuer(),
            options={"require": ["exp", "sub", "aud", "iss"]},
            leeway=30,
        )
    except jwt.ExpiredSignatureError as error:
        raise ApiError(401, "session_expired", "Your session has expired. Please sign in again.") from error
    except jwt.InvalidTokenError as error:
        raise ApiError(401, "invalid_token", SIGN_IN_AGAIN) from error

    if claims.get("role") != "authenticated":
        raise ApiError(401, "invalid_token", SIGN_IN_AGAIN)
    try:
        user_id = UUID(claims["sub"])
    except ValueError as error:
        raise ApiError(401, "invalid_token", SIGN_IN_AGAIN) from error
    return User(id=user_id, email=claims.get("email"))


async def current_user(request: Request):
    """FastAPI dependency: the signed-in user from the Authorization: Bearer header.

    Async so the user ID it puts on log lines reaches the endpoint; the check
    itself can fetch keys over the network, so it runs in the thread pool.
    """
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise ApiError(401, "not_signed_in", "Please sign in to continue.")
    user = await run_in_threadpool(verify_token, token.strip())
    user_id_var.set(str(user.id))
    return user
