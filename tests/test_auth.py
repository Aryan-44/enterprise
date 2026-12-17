from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from Basic_Rag.auth import verify_token
from Basic_Rag.errors import ApiError


def rejected(token):
    with pytest.raises(ApiError) as raised:
        verify_token(token)
    assert raised.value.status_code == 401
    return raised.value.error_code


def test_valid_token_gives_the_user(make_token):
    user_id = uuid4()
    user = verify_token(make_token(user_id=user_id, email="ana@example.com"))
    assert user.id == user_id
    assert user.email == "ana@example.com"


def test_expired_token_is_rejected(make_token):
    assert rejected(make_token(expires_in=-120)) == "session_expired"


def test_token_signed_with_another_key_is_rejected(make_token):
    other_key = ec.generate_private_key(ec.SECP256R1())
    assert rejected(make_token(key=other_key)) == "invalid_token"


def test_symmetric_and_unsigned_tokens_are_rejected(make_token):
    claims = jwt.decode(make_token(), options={"verify_signature": False})
    assert rejected(jwt.encode(claims, "a-shared-secret-that-is-long-enough-for-hs256", algorithm="HS256")) == "invalid_token"
    unsigned = jwt.encode(claims, None, algorithm="none")
    assert rejected(unsigned) == "invalid_token"


@pytest.mark.parametrize(
    "overrides",
    [
        {"aud": "something-else"},
        {"iss": "https://another-project.supabase.co/auth/v1"},
        {"role": "anon"},
        {"sub": "not-a-uuid"},
    ],
)
def test_tokens_with_wrong_claims_are_rejected(make_token, overrides):
    assert rejected(make_token(**overrides)) == "invalid_token"


def test_tampered_token_is_rejected(make_token):
    header, payload, signature = make_token().split(".")
    assert rejected(f"{header}.{payload[:-4]}AAAA.{signature}") == "invalid_token"


def test_garbage_is_rejected(make_token):
    assert rejected("not-a-jwt") == "invalid_token"
