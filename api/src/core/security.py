"""
Security Utilities

Password hashing and JWT token handling using industry-standard libraries.
Based on FastAPI's official security tutorial patterns.

Uses pwdlib (modern replacement for unmaintained passlib) for password hashing.
"""

import base64
import copy
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

import jwt
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from pwdlib import PasswordHash
from pwdlib.hashers.bcrypt import BcryptHasher

from src.config import get_settings

# Password hashing using pwdlib with bcrypt
# This is the modern replacement for passlib, recommended by FastAPI
# We explicitly use BcryptHasher to avoid requiring argon2 dependency
password_hash = PasswordHash((BcryptHasher(),))


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """
    Verify a plain password against a hashed password.

    Args:
        plain_password: The password to verify
        hashed_password: The hashed password to compare against

    Returns:
        True if password matches, False otherwise
    """
    return password_hash.verify(plain_password, hashed_password)


def get_password_hash(password: str) -> str:
    """
    Hash a password using bcrypt.

    Args:
        password: Plain text password to hash

    Returns:
        Hashed password string
    """
    return password_hash.hash(password)


# Claims only ``tokens.issue_access_token`` may sign: a token carrying them is
# validated as runtime authority, so no other minter may produce one.
RESERVED_RUNTIME_CLAIMS = frozenset({"ver", "av", "credential_kind", "usr", "act", "run", "imp"})


def create_access_token(
    data: dict[str, Any],
    expires_delta: timedelta | None = None
) -> str:
    """
    Create a JWT access token.

    Args:
        data: Dictionary of claims to encode in the token
        expires_delta: Optional custom expiration time

    Returns:
        Encoded JWT token string

    Raises:
        ValueError: ``data`` names a claim reserved for runtime tokens
            (``RESERVED_RUNTIME_CLAIMS``); mint those with
            ``tokens.issue_access_token``.
    """
    reserved = RESERVED_RUNTIME_CLAIMS & data.keys()
    if reserved:
        raise ValueError(f"create_access_token refuses reserved runtime claims: {sorted(reserved)}")
    settings = get_settings()

    to_encode = data.copy()

    if expires_delta:
        expire = datetime.now(timezone.utc) + expires_delta
    else:
        expire = datetime.now(timezone.utc) + timedelta(
            minutes=settings.access_token_expire_minutes
        )

    to_encode.update({
        "exp": expire,
        "type": "access",
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
    })

    encoded_jwt = jwt.encode(
        to_encode,
        settings.secret_key,
        algorithm=settings.algorithm
    )

    return encoded_jwt


def create_refresh_token(
    data: dict[str, Any],
    expires_delta: timedelta | None = None,
    *,
    session_deadline: datetime | None = None,
) -> tuple[str, str]:
    """
    Create a JWT refresh token with JTI for revocation support.

    Refresh tokens have longer expiration and are used to obtain new access tokens.
    Each token has a unique JTI (JWT ID). The human-session service stores its
    hash in the durable session registry before publishing the credential.

    Args:
        data: Dictionary of claims to encode in the token
        expires_delta: Optional custom expiration time

    Returns:
        Tuple of (encoded JWT token string, JTI for the durable session registry)
    """
    import uuid

    settings = get_settings()

    jti = str(uuid.uuid4())
    to_encode = data.copy()

    if expires_delta:
        expire = datetime.now(timezone.utc) + expires_delta
    else:
        expire = datetime.now(timezone.utc) + timedelta(
            days=settings.refresh_token_expire_days
        )

    if session_deadline is not None:
        expire = min(expire, session_deadline)
    to_encode.update({
        "exp": expire,
        "type": "refresh",
        "jti": jti,
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
    })

    encoded_jwt = jwt.encode(
        to_encode,
        settings.secret_key,
        algorithm=settings.algorithm
    )

    return encoded_jwt, jti


class _VerifiedTokens:
    """The tokens one request has verified: each payload, or None for a token
    that failed. Closed when the request ends, so a task that outlives the
    request and inherited its context verifies afresh."""

    def __init__(self) -> None:
        self.payloads: dict[str, dict[str, Any] | None] = {}
        self.open = True


# The request-context middleware opens this for each HTTP request, so the
# middleware, the embed-scope middleware and the auth dependency verify the
# request's token once rather than each in turn.
_verified_in_request: ContextVar[_VerifiedTokens | None] = ContextVar(
    "verified_tokens_in_request", default=None
)


@contextmanager
def verify_tokens_once() -> Iterator[None]:
    """Within this block, ``decode_token`` verifies each token string once."""
    verified = _VerifiedTokens()
    reset = _verified_in_request.set(verified)
    try:
        yield
    finally:
        verified.open = False
        _verified_in_request.reset(reset)


def _now() -> float:
    return datetime.now(tz=timezone.utc).timestamp()


def decode_token(token: str, expected_type: str | None = None) -> dict[str, Any] | None:
    """
    Decode and validate a JWT token.

    Args:
        token: JWT token string to decode
        expected_type: If provided, validates that token type matches (e.g., "access", "refresh")

    Returns:
        Decoded token payload or None if invalid/expired/wrong type
    """
    verified = _verified_in_request.get()
    remembered = verified is not None and verified.open
    if not remembered:
        payload = _verify(token)
    elif token in verified.payloads:
        payload = verified.payloads[token]
        # Expiry is checked on every call, as when each call verified it
        # (PyJWT refuses a token once ``exp <= now``).
        if payload is not None and "exp" in payload and int(payload["exp"]) <= _now():
            payload = None
    else:
        payload = verified.payloads[token] = _verify(token)
    # Validate token type if specified
    if payload is None or (expected_type is not None and payload.get("type") != expected_type):
        return None
    # Each caller gets a payload of its own, nested claims included, as when
    # every call decoded it.
    return copy.deepcopy(payload) if remembered else payload


def _verify(token: str) -> dict[str, Any] | None:
    """The payload of a token with a valid signature, issuer, audience and
    expiry; None for any other."""
    settings = get_settings()

    try:
        return jwt.decode(
            token,
            settings.secret_key,
            algorithms=[settings.algorithm],
            issuer=settings.jwt_issuer,
            audience=settings.jwt_audience,
            # ``iat`` is set from the minting host's clock for JWT hygiene
            # only; nothing compares it, so another host's clock skew must
            # never reject a token.
            options={"verify_iat": False},
        )
    except jwt.ExpiredSignatureError:
        return None
    except jwt.InvalidTokenError:
        return None


def decode_expired_access_token(token: str) -> dict[str, Any] | None:
    """The payload of a signature-valid access token whose ``exp`` has passed.

    None for a token that is still valid, malformed, wrongly signed, from
    another issuer or audience, or not an access token. Authentication
    never accepts what this returns; it only decides whether a 401 carries
    the refresh challenge.
    """
    settings = get_settings()
    try:
        jwt.decode(
            token,
            settings.secret_key,
            algorithms=[settings.algorithm],
            issuer=settings.jwt_issuer,
            audience=settings.jwt_audience,
            options={"verify_iat": False},
        )
        return None
    except jwt.ExpiredSignatureError:
        pass  # Expired is exactly the case this helper reports.
    except jwt.InvalidTokenError:
        return None
    try:
        payload = jwt.decode(
            token,
            settings.secret_key,
            algorithms=[settings.algorithm],
            issuer=settings.jwt_issuer,
            audience=settings.jwt_audience,
            options={"verify_exp": False, "verify_iat": False},
        )
    except jwt.InvalidTokenError:
        return None
    return payload if payload.get("type") == "access" else None


def create_mfa_token(user_id: str, purpose: str = "mfa_verify") -> str:
    """
    Create a short-lived token for MFA verification step.

    This token is returned after password verification and must be
    provided along with the MFA code to complete login.

    Args:
        user_id: User ID
        purpose: Token purpose (mfa_verify, mfa_setup)

    Returns:
        Encoded JWT token string
    """
    settings = get_settings()

    # Use different expiry times based on purpose
    # Setup needs more time for users to install/configure authenticator apps
    if purpose == "mfa_setup":
        expire_minutes = settings.mfa_setup_token_expire_minutes
    else:
        expire_minutes = settings.mfa_verify_token_expire_minutes

    expire = datetime.now(timezone.utc) + timedelta(minutes=expire_minutes)

    to_encode = {
        "sub": user_id,
        "type": purpose,
        "exp": expire,
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
    }

    return jwt.encode(to_encode, settings.secret_key, algorithm=settings.algorithm)


def decode_mfa_token(token: str, expected_purpose: str = "mfa_verify") -> dict[str, Any] | None:
    """
    Decode and validate an MFA token.

    Args:
        token: JWT token string to decode
        expected_purpose: Expected token purpose

    Returns:
        Decoded token payload or None if invalid/expired/wrong type
    """
    settings = get_settings()

    try:
        payload = jwt.decode(
            token,
            settings.secret_key,
            algorithms=[settings.algorithm],
            issuer=settings.jwt_issuer,
            audience=settings.jwt_audience,
        )
        if payload.get("type") != expected_purpose:
            return None
        return payload
    except jwt.ExpiredSignatureError:
        return None
    except jwt.InvalidTokenError:
        return None


def create_embed_access_token(
    *,
    embed_kind: Literal["app", "form"],
    grant: Literal["hmac", "public"],
    resource_id: str,
    org_id: str | None,
    display_name: str | None = None,
    verified_context: dict[str, str] | None = None,
    capability_fingerprint: str | None = None,
    expires_delta: timedelta = timedelta(hours=8),
) -> str:
    """Mint the single access-token contract used by embedded sessions."""
    import uuid

    from src.core.constants import SYSTEM_USER_ID

    data: dict[str, Any] = {
        "sub": SYSTEM_USER_ID,
        "jti": str(uuid.uuid4()),
        "org_id": org_id,
        "email": "embed@internal.gobifrost.com",
        "is_superuser": False,
        "embed": True,
        "embed_kind": embed_kind,
        "grant": grant,
        "is_external": True,
        "roles": ["EmbedUser"],
    }
    data[f"{embed_kind}_id"] = resource_id
    if display_name is not None:
        data["name"] = display_name
    if verified_context:
        data["verified_context"] = verified_context
        if embed_kind == "app":
            data["verified_params"] = verified_context
    if capability_fingerprint is not None:
        data["capability_fingerprint"] = capability_fingerprint

    return create_access_token(data, expires_delta=expires_delta)


# =============================================================================
# Secret Encryption (for storing secrets in database)
# =============================================================================


_FERNET_SALT = b"bifrost_secrets_v1"


def _get_fernet_key() -> bytes:
    """
    Derive a Fernet-compatible key from the application secret using HKDF.

    HKDF (HMAC-based Key Derivation Function) is more appropriate than PBKDF2
    when deriving keys from a high-entropy master key (as opposed to passwords).
    It's faster and provides better key separation with the info parameter.

    Returns:
        32-byte key suitable for Fernet encryption
    """
    settings = get_settings()

    kdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_FERNET_SALT,
        info=b"bifrost-secrets-encryption",
    )

    key = base64.urlsafe_b64encode(kdf.derive(settings.secret_key.encode()))
    return key


def derive_fernet_key(secret_key: str) -> bytes:
    """
    Derive a Fernet-compatible key from an explicit secret key.

    Same HKDF algorithm as _get_fernet_key() but accepts an explicit key
    instead of reading from settings. Used for import re-encryption.
    """
    kdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_FERNET_SALT,
        info=b"bifrost-secrets-encryption",
    )
    return base64.urlsafe_b64encode(kdf.derive(secret_key.encode()))


def decrypt_with_key(encrypted: str, secret_key: str) -> str:
    """
    Decrypt a secret using an explicit key (not current instance settings).

    Used during import to decrypt values encrypted by a different instance.
    """
    key = derive_fernet_key(secret_key)
    f = Fernet(key)
    encrypted_bytes = base64.urlsafe_b64decode(encrypted.encode())
    return f.decrypt(encrypted_bytes).decode()


# What human-facing reads return in place of a stored secret. Only the
# engine-facing /api/sdk/* paths return decrypted values; every other surface
# shows this, so field presence still signals "is set".
SECRET_PLACEHOLDER = "[SECRET]"


def encrypt_secret(plaintext: str) -> str:
    """
    Encrypt a secret value for storage in the database.

    Args:
        plaintext: The secret value to encrypt

    Returns:
        Base64-encoded encrypted value
    """
    key = _get_fernet_key()
    f = Fernet(key)
    encrypted = f.encrypt(plaintext.encode())
    return base64.urlsafe_b64encode(encrypted).decode()


def decrypt_secret(encrypted: str) -> str:
    """
    Decrypt a secret value from the database.

    Args:
        encrypted: Base64-encoded encrypted value

    Returns:
        Decrypted plaintext value
    """
    key = _get_fernet_key()
    f = Fernet(key)
    encrypted_bytes = base64.urlsafe_b64decode(encrypted.encode())
    decrypted = f.decrypt(encrypted_bytes)
    return decrypted.decode()


# =============================================================================
# CSRF Protection
# =============================================================================


def generate_csrf_token() -> str:
    """
    Generate a cryptographically secure CSRF token.

    Returns:
        URL-safe base64 encoded random string (43 characters)
    """
    return secrets.token_urlsafe(32)


def validate_csrf_token(cookie_token: str, header_token: str) -> bool:
    """
    Validate CSRF token using constant-time comparison.

    Args:
        cookie_token: CSRF token from cookie
        header_token: CSRF token from X-CSRF-Token header

    Returns:
        True if tokens match, False otherwise
    """
    if not cookie_token or not header_token:
        return False
    return secrets.compare_digest(cookie_token, header_token)
