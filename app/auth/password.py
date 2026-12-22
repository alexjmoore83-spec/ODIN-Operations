"""
Cryptographic Password Hashing and Verification.
Implements modern, memory-hard key derivation using Python standard library hashlib.scrypt
with constant-time verification to prevent timing side-channel attacks.
"""

import hashlib
import hmac
import secrets
from typing import Tuple


DEFAULT_SCRYPT_N = 16384
DEFAULT_SCRYPT_R = 8
DEFAULT_SCRYPT_P = 1
DEFAULT_DKLEN = 32
DEFAULT_PBKDF2_ITERATIONS = 600000


def hash_password(password: str, algorithm: str = "scrypt") -> str:
    """
    Hash a plaintext password using a modern key derivation function.
    
    Generates a cryptographically secure 16-byte random salt.
    Returns format:
      scrypt$<N>$<r>$<p>$<salt_hex>$<hash_hex>
    or
      pbkdf2$<iterations>$<salt_hex>$<hash_hex>
    """
    if not password:
        raise ValueError("Password cannot be empty.")

    salt = secrets.token_bytes(16)
    salt_hex = salt.hex()

    if algorithm == "scrypt":
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=DEFAULT_SCRYPT_N,
            r=DEFAULT_SCRYPT_R,
            p=DEFAULT_SCRYPT_P,
            dklen=DEFAULT_DKLEN,
        )
        return f"scrypt${DEFAULT_SCRYPT_N}${DEFAULT_SCRYPT_R}${DEFAULT_SCRYPT_P}${salt_hex}${derived.hex()}"
    elif algorithm == "pbkdf2":
        derived = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt,
            DEFAULT_PBKDF2_ITERATIONS,
            dklen=DEFAULT_DKLEN,
        )
        return f"pbkdf2${DEFAULT_PBKDF2_ITERATIONS}${salt_hex}${derived.hex()}"
    else:
        raise ValueError(f"Unsupported hashing algorithm: {algorithm}")


def verify_password(password: str, stored_hash: str) -> bool:
    """
    Verify a plaintext password against a stored password hash in constant time.
    Supports both scrypt and pbkdf2 hash representations.
    Returns False on any format mismatch, corrupt hash, or incorrect password.
    """
    if not password or not stored_hash:
        return False

    try:
        parts = stored_hash.split("$")
        algo = parts[0].lower()

        if algo == "scrypt":
            if len(parts) != 6:
                return False
            n = int(parts[1])
            r = int(parts[2])
            p = int(parts[3])
            salt = bytes.fromhex(parts[4])
            expected_hash = bytes.fromhex(parts[5])

            derived = hashlib.scrypt(
                password.encode("utf-8"),
                salt=salt,
                n=n,
                r=r,
                p=p,
                dklen=len(expected_hash),
            )
            return hmac.compare_digest(derived, expected_hash)

        elif algo == "pbkdf2":
            if len(parts) != 4:
                return False
            iterations = int(parts[1])
            salt = bytes.fromhex(parts[2])
            expected_hash = bytes.fromhex(parts[3])

            derived = hashlib.pbkdf2_hmac(
                "sha256",
                password.encode("utf-8"),
                salt,
                iterations,
                dklen=len(expected_hash),
            )
            return hmac.compare_digest(derived, expected_hash)

        return False
    except Exception:
        return False
