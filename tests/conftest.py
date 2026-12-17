import os
import time
from uuid import uuid4

import pytest

# Configure the app before any Basic_Rag module reads its settings. Database tests
# run against TEST_DATABASE_URL (a throwaway database, wiped between tests) and are
# skipped when it is not set. Files go to a temporary local folder, never Supabase.
TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")
os.environ["DATABASE_URL"] = TEST_DATABASE_URL or ""
os.environ["SUPABASE_URL"] = ""
os.environ["SUPABASE_SERVICE_ROLE_KEY"] = ""
os.environ.setdefault("LOG_LEVEL", "WARNING")

requires_database = pytest.mark.skipif(not TEST_DATABASE_URL, reason="TEST_DATABASE_URL is not set")

TEST_SUPABASE_URL = "https://test-project.supabase.co"


@pytest.fixture
def clean_database():
    from Basic_Rag import db

    with db.connection() as conn:
        conn.execute("TRUNCATE chats, messages, documents, chunks RESTART IDENTITY CASCADE")
    yield


class FakeJwksClient:
    """Stands in for Supabase's JWKS endpoint with a locally generated ES256 key."""

    def __init__(self, private_key):
        self.public_key = private_key.public_key()

    def get_signing_key_from_jwt(self, token):
        return type("SigningKey", (), {"key": self.public_key})()


@pytest.fixture
def signing_key():
    from cryptography.hazmat.primitives.asymmetric import ec

    return ec.generate_private_key(ec.SECP256R1())


@pytest.fixture
def make_token(signing_key, monkeypatch):
    """Returns a function that issues Supabase-style access tokens trusted by the app."""
    import jwt

    from Basic_Rag import auth

    monkeypatch.setattr(auth.config, "SUPABASE_URL", TEST_SUPABASE_URL)
    monkeypatch.setattr(auth, "_jwks_client", FakeJwksClient(signing_key))

    def make(user_id=None, expires_in=3600, key=None, algorithm="ES256", **overrides):
        claims = {
            "sub": str(user_id or uuid4()),
            "aud": "authenticated",
            "role": "authenticated",
            "iss": f"{TEST_SUPABASE_URL}/auth/v1",
            "email": "user@example.com",
            "exp": int(time.time()) + expires_in,
            **overrides,
        }
        return jwt.encode(claims, key or signing_key, algorithm=algorithm)

    return make
