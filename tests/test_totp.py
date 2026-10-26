import base64

import pytest

from app.auth import totp

# RFC 6238 Appendix B test vectors for HMAC-SHA1 (ASCII secret "12345678901234567890"),
# truncated to 6 digits.
RFC_SECRET = base64.b32encode(b"12345678901234567890").decode().rstrip("=")


@pytest.mark.parametrize(
    ("unix_time", "expected"),
    [(59, "287082"), (1111111109, "081804"), (1111111111, "050471"),
     (1234567890, "005924"), (2000000000, "279037"), (20000000000, "353130")],
)  # fmt: skip
def test_rfc6238_vectors(unix_time: int, expected: str) -> None:
    assert totp.code_at(RFC_SECRET, totp.counter_now(unix_time)) == expected


def test_verify_accepts_drift_and_rejects_replay() -> None:
    secret = totp.new_secret()
    now = 1_700_000_000.0
    counter = totp.counter_now(now)
    previous = totp.code_at(secret, counter - 1)

    assert totp.verify(secret, previous, last_counter=None, now=now) == counter - 1
    assert totp.verify(secret, f"{previous[:3]} {previous[3:]}", last_counter=None, now=now)
    assert totp.verify(secret, previous, last_counter=counter - 1, now=now) is None  # replay
    assert (
        totp.verify(secret, totp.code_at(secret, counter - 2), last_counter=None, now=now) is None
    )
    assert totp.verify(secret, "12345", last_counter=None, now=now) is None


def test_secret_uri_and_recovery_codes() -> None:
    secret = totp.new_secret()
    uri = totp.otpauth_uri(secret, "admin@lgd.test", "Customer Intelligence")

    assert len(secret) == 32
    assert uri.startswith("otpauth://totp/Customer%20Intelligence%3Aadmin%40lgd.test?")
    assert f"secret={secret}" in uri
    codes = totp.new_recovery_codes()
    assert len(set(codes)) == 10
    assert totp.hash_recovery(codes[0].upper().replace("-", " ")) == totp.hash_recovery(codes[0])
