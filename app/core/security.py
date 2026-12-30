from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time

from cryptography.fernet import Fernet, InvalidToken

API_KEY_PREFIX_LEN = 12
SIGNATURE_VERSION = "v1"


# --------------------------------------------------------------------------- API keys


def generate_api_key(prefix: str = "whk_") -> str:
    return f"{prefix}{secrets.token_urlsafe(32)}"


def hash_api_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def api_key_prefix(api_key: str, length: int = API_KEY_PREFIX_LEN) -> str:
    return api_key[:length]


# ---------------------------------------------------------------------- webhook secrets


def generate_webhook_secret(prefix: str = "whsec_") -> str:
    return f"{prefix}{secrets.token_urlsafe(32)}"


def _fernet(app_secret: str) -> Fernet:
    key = base64.urlsafe_b64encode(hashlib.sha256(app_secret.encode("utf-8")).digest())
    return Fernet(key)


def encrypt_secret(secret: str, app_secret: str) -> str:
    return _fernet(app_secret).encrypt(secret.encode("utf-8")).decode("ascii")


def decrypt_secret(token: str, app_secret: str) -> str:
    try:
        return _fernet(app_secret).decrypt(token.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Unable to decrypt webhook secret (was APP_SECRET changed?)") from exc


# ------------------------------------------------------------------------- signatures


def sign_payload(secret: str, timestamp: int, body: bytes) -> str:
    """Return the `X-Webhook-Signature` header value: ``v1,<hex hmac-sha256>``.

    The signed message is ``f"{timestamp}.".encode() + body`` which binds the
    signature to both the exact request body and the timestamp (replay window).
    """
    message = f"{timestamp}.".encode("ascii") + body
    digest = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    return f"{SIGNATURE_VERSION},{digest}"


def parse_signature_header(header: str) -> list[tuple[str, str]]:
    parsed: list[tuple[str, str]] = []
    for part in header.split():
        version, sep, signature = part.partition(",")
        if not sep:
            continue
        version = version.strip()
        signature = signature.strip()
        if version and signature:
            parsed.append((version, signature))
    return parsed


def verify_signature(
    secret: str,
    timestamp: int,
    body: bytes,
    signature_header: str,
    *,
    tolerance_seconds: int = 300,
    now: float | None = None,
) -> bool:
    """Verify a webhook signature the same way a receiver would.

    Supports multiple space separated signatures in the header (useful during
    secret rotation). Returns False for malformed headers, expired timestamps
    or mismatching signatures. Uses a constant-time comparison.
    """
    if not secret or not signature_header:
        return False
    current = time.time() if now is None else now
    if tolerance_seconds >= 0 and abs(current - float(timestamp)) > tolerance_seconds:
        return False
    expected = sign_payload(secret, timestamp, body)
    candidates = [
        f"{version},{signature}"
        for version, signature in parse_signature_header(signature_header)
        if version == SIGNATURE_VERSION
    ]
    return any(hmac.compare_digest(expected, candidate) for candidate in candidates)
