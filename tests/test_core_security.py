from __future__ import annotations

import pytest

from app.core.security import (
    api_key_prefix,
    decrypt_secret,
    encrypt_secret,
    generate_api_key,
    generate_webhook_secret,
    hash_api_key,
    parse_signature_header,
    sign_payload,
    verify_signature,
)

SECRET = "whsec_test_secret_value"
BODY = b'{"id":"evt_1","type":"invoice.paid","data":{"amount":1000}}'
TIMESTAMP = 1_700_000_000


def test_generate_api_key_has_prefix_and_entropy():
    key = generate_api_key("whk_")
    assert key.startswith("whk_")
    assert len(key) > 40
    assert key != generate_api_key("whk_")


def test_api_key_prefix_and_hash():
    key = generate_api_key("whk_")
    assert api_key_prefix(key) == key[:12]
    assert len(hash_api_key(key)) == 64
    assert hash_api_key(key) == hash_api_key(key)
    assert hash_api_key(key) != hash_api_key(generate_api_key("whk_"))


def test_webhook_secret_generation():
    secret = generate_webhook_secret("whsec_")
    assert secret.startswith("whsec_")
    assert secret != generate_webhook_secret("whsec_")


def test_secret_encryption_roundtrip_and_randomized_ciphertext():
    token1 = encrypt_secret(SECRET, "app-secret")
    token2 = encrypt_secret(SECRET, "app-secret")
    assert token1 != token2
    assert SECRET not in token1
    assert decrypt_secret(token1, "app-secret") == SECRET
    assert decrypt_secret(token2, "app-secret") == SECRET


def test_secret_decryption_with_wrong_app_secret_fails():
    token = encrypt_secret(SECRET, "app-secret-1")
    with pytest.raises(ValueError):
        decrypt_secret(token, "app-secret-2")


def test_sign_payload_format_and_verification():
    header = sign_payload(SECRET, TIMESTAMP, BODY)
    assert header.startswith("v1,")
    assert verify_signature(SECRET, TIMESTAMP, BODY, header, now=TIMESTAMP + 10)


def test_verify_rejects_tampered_body_or_wrong_secret_or_old_timestamp():
    header = sign_payload(SECRET, TIMESTAMP, BODY)
    assert not verify_signature(SECRET, TIMESTAMP, BODY + b" ", header, now=TIMESTAMP)
    assert not verify_signature("whsec_other", TIMESTAMP, BODY, header, now=TIMESTAMP)
    assert not verify_signature(SECRET, TIMESTAMP, BODY, header, tolerance_seconds=300, now=TIMESTAMP + 301)
    assert verify_signature(SECRET, TIMESTAMP, BODY, header, tolerance_seconds=300, now=TIMESTAMP + 300)


def test_verify_rejects_malformed_and_empty_headers():
    assert not verify_signature(SECRET, TIMESTAMP, BODY, "", now=TIMESTAMP)
    assert not verify_signature(SECRET, TIMESTAMP, BODY, "garbage", now=TIMESTAMP)
    assert not verify_signature(SECRET, TIMESTAMP, BODY, "v2,deadbeef", now=TIMESTAMP)
    assert not verify_signature("", TIMESTAMP, BODY, sign_payload(SECRET, TIMESTAMP, BODY), now=TIMESTAMP)


def test_verify_supports_multiple_signatures_in_header():
    good = sign_payload(SECRET, TIMESTAMP, BODY)
    wrong = sign_payload("whsec_old", TIMESTAMP, BODY)
    header = f"{wrong} {good}"
    assert verify_signature(SECRET, TIMESTAMP, BODY, header, now=TIMESTAMP)


def test_parse_signature_header():
    good = sign_payload(SECRET, TIMESTAMP, BODY)
    parsed = parse_signature_header(f"v1,abc {good} broken")
    assert parsed[0] == ("v1", "abc")
    assert parsed[1][0] == "v1"
    assert parsed[1][1] == good.split(",", 1)[1]
    assert len(parsed) == 2
