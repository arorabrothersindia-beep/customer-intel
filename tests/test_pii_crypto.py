import pytest

from app.pii.crypto import PiiCipher, PiiDecryptError, decode_key, field_context, generate_key


def test_roundtrip(cipher: PiiCipher) -> None:
    context = field_context("t1", "c1", "email")

    token = cipher.encrypt("buyer@acme-jewels.com", context=context)

    assert b"acme" not in token
    assert cipher.decrypt(token, context=context) == "buyer@acme-jewels.com"


def test_same_plaintext_encrypts_differently(cipher: PiiCipher) -> None:
    context = field_context("t1", "c1", "phone")

    assert cipher.encrypt("+14155550100", context=context) != cipher.encrypt(
        "+14155550100", context=context
    )


@pytest.mark.parametrize(
    "other_context",
    [
        field_context("t1", "c2", "email"),  # copied to another customer
        field_context("t1", "c1", "phone"),  # copied to another field
        field_context("t2", "c1", "email"),  # copied to another tenant
    ],
)
def test_ciphertext_bound_to_row_and_field(cipher: PiiCipher, other_context: bytes) -> None:
    token = cipher.encrypt("buyer@acme-jewels.com", context=field_context("t1", "c1", "email"))

    with pytest.raises(PiiDecryptError):
        cipher.decrypt(token, context=other_context)


def test_tampered_ciphertext_rejected(cipher: PiiCipher) -> None:
    context = field_context("t1", "c1", "email")
    token = bytearray(cipher.encrypt("x@y.com", context=context))
    token[-1] ^= 1

    with pytest.raises(PiiDecryptError):
        cipher.decrypt(bytes(token), context=context)


def test_truncated_ciphertext_rejected(cipher: PiiCipher) -> None:
    with pytest.raises(PiiDecryptError):
        cipher.decrypt(b"\x01short", context=b"ctx")


def test_blind_index_deterministic_and_kind_separated(cipher: PiiCipher) -> None:
    assert cipher.blind_index("email", "a@b.com") == cipher.blind_index("email", "a@b.com")
    assert cipher.blind_index("email", "a@b.com") != cipher.blind_index("phone", "a@b.com")
    assert "a@b.com" not in cipher.blind_index("email", "a@b.com")


def test_blind_index_depends_on_key() -> None:
    a = PiiCipher(b"e" * 32, b"i" * 32)
    b = PiiCipher(b"e" * 32, b"j" * 32)

    assert a.blind_index("email", "a@b.com") != b.blind_index("email", "a@b.com")


def test_key_validation() -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        PiiCipher(b"short", b"i" * 32)
    with pytest.raises(ValueError, match="differ"):
        PiiCipher(b"k" * 32, b"k" * 32)
    assert len(decode_key(generate_key())) == 32
