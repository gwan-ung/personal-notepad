"""키 유도와 인증 암호화(AES-256-GCM)."""
from __future__ import annotations

import hashlib
import os
import unicodedata
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEY_BYTES = 32
NONCE_BYTES = 12
SALT_BYTES = 16


class DecryptionError(Exception):
    """암호문이 변조되었거나 키가 맞지 않음."""


@dataclass(frozen=True)
class KdfParams:
    salt: bytes
    n: int = 2**17
    r: int = 8
    p: int = 1

    @classmethod
    def generate(cls) -> "KdfParams":
        return cls(salt=os.urandom(SALT_BYTES))


def derive_key(password: str, params: KdfParams) -> bytes:
    normalized = unicodedata.normalize("NFC", password).encode("utf-8")
    maxmem = 128 * params.r * (params.n + params.p + 2) + 1024 * 1024
    return hashlib.scrypt(
        normalized,
        salt=params.salt,
        n=params.n,
        r=params.r,
        p=params.p,
        maxmem=maxmem,
        dklen=KEY_BYTES,
    )


def encrypt(key: bytes, plaintext: bytes, aad: bytes) -> bytes:
    nonce = os.urandom(NONCE_BYTES)
    return nonce + AESGCM(key).encrypt(nonce, plaintext, aad)


def decrypt(key: bytes, blob: bytes, aad: bytes) -> bytes:
    if len(blob) < NONCE_BYTES + 16:
        raise DecryptionError("암호문이 너무 짧습니다")
    nonce, ciphertext = blob[:NONCE_BYTES], blob[NONCE_BYTES:]
    try:
        return AESGCM(key).decrypt(nonce, ciphertext, aad)
    except InvalidTag as exc:
        raise DecryptionError("복호화 실패") from exc
