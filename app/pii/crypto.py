"""Encryption and blind indexing for contact fields (phone, email, address, contact name).

Ciphertext layout: 1 version byte | 12-byte nonce | AES-256-GCM ciphertext+tag.
Associated data binds each ciphertext to its tenant, customer and field, so a value
copied to another row or column fails to decrypt.

Blind indexes are keyed HMAC-SHA256 digests of normalized values. They allow exact-match
duplicate detection and suppression checks without decrypting, and a separate key keeps
them useless to anyone holding only the database.
"""

import base64
import hashlib
import hmac
import os
import threading
from typing import TYPE_CHECKING, Literal

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

if TYPE_CHECKING:
    from app.config import Settings

_VERSION = 1
_NONCE_LEN = 12

IndexKind = Literal["email", "phone", "domain", "company"]


class PiiDecryptError(Exception):
    """Ciphertext is corrupt, was tampered with, or belongs to a different row or field."""


def decode_key(value: str) -> bytes:
    key = base64.urlsafe_b64decode(value.encode("ascii"))
    if len(key) != 32:
        raise ValueError("PII keys must decode to exactly 32 bytes")
    return key


def generate_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")


def field_context(tenant_id: str, customer_id: str, field: str) -> bytes:
    return f"{tenant_id}\x1f{customer_id}\x1f{field}".encode()


class PiiCipher:
    def __init__(self, encryption_key: bytes, index_key: bytes) -> None:
        if len(encryption_key) != 32 or len(index_key) != 32:
            raise ValueError("PII keys must be 32 bytes")
        if hmac.compare_digest(encryption_key, index_key):
            raise ValueError("Encryption and index keys must differ")
        self._aead = AESGCM(encryption_key)
        self._index_key = index_key

    def encrypt(self, plaintext: str, *, context: bytes) -> bytes:
        return self.encrypt_bytes(plaintext.encode(), context=context)

    def decrypt(self, token: bytes, *, context: bytes) -> str:
        return self.decrypt_bytes(token, context=context).decode()

    def encrypt_bytes(self, plaintext: bytes, *, context: bytes) -> bytes:
        nonce = os.urandom(_NONCE_LEN)
        return bytes([_VERSION]) + nonce + self._aead.encrypt(nonce, plaintext, context)

    def decrypt_bytes(self, token: bytes, *, context: bytes) -> bytes:
        if len(token) < 1 + _NONCE_LEN + 16 or token[0] != _VERSION:
            raise PiiDecryptError("Unsupported or truncated ciphertext")
        nonce = token[1 : 1 + _NONCE_LEN]
        try:
            return self._aead.decrypt(nonce, token[1 + _NONCE_LEN :], context)
        except InvalidTag as exc:
            raise PiiDecryptError("Ciphertext failed authentication") from exc

    def blind_index(self, kind: IndexKind, normalized_value: str) -> str:
        message = f"{kind}\x1f{normalized_value}".encode()
        return hmac.new(self._index_key, message, hashlib.sha256).hexdigest()


_ciphers: dict[str, "PiiCipher"] = {}
_ciphers_lock = threading.Lock()


def cipher_for(settings: "Settings") -> "PiiCipher":
    """The cipher for the configured keys (one instance per key pair, shared by threads).
    Cached under a fingerprint of the keys, never the keys themselves."""
    keys = (
        settings.pii_encryption_key.get_secret_value(),
        settings.pii_index_key.get_secret_value(),
    )
    fingerprint = hashlib.sha256("\x1f".join(keys).encode()).hexdigest()
    with _ciphers_lock:
        if fingerprint not in _ciphers:
            _ciphers[fingerprint] = PiiCipher(decode_key(keys[0]), decode_key(keys[1]))
        return _ciphers[fingerprint]
