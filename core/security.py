"""
Security utilities: secure password hashing and verification using PBKDF2-HMAC-SHA256.
Never stores plaintext passwords.
"""
import hashlib
import hmac
import os
import binascii


def hash_password(password: str) -> str:
    """Hash a password using PBKDF2-HMAC-SHA256 with a secure random salt. Rejects empty passwords."""
    if not password or not isinstance(password, str) or not password.strip():
        raise ValueError("Password cannot be empty.")
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 100000)
    return binascii.hexlify(salt).decode("ascii") + "$" + binascii.hexlify(dk).decode("ascii")


def is_legacy_or_unhashed_password(stored_hash: str) -> bool:
    """Returns True if a stored credential is missing, empty, plaintext, or not valid PBKDF2 salt$hash."""
    if not stored_hash or not isinstance(stored_hash, str) or "$" not in stored_hash:
        return True
    parts = stored_hash.split("$")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return True
    try:
        salt = binascii.unhexlify(parts[0].encode("ascii"))
        expected = binascii.unhexlify(parts[1].encode("ascii"))
        return len(salt) < 8 or len(expected) != 32
    except Exception:
        return True


def verify_password(stored_hash: str, provided_password: str) -> bool:
    """
    Verify a password strictly against stored PBKDF2-HMAC-SHA256 `salt$hash` format.
    Empty, missing, plaintext, or malformed/unsupported hashes always fail closed.
    """
    if not stored_hash or not isinstance(stored_hash, str):
        return False
    if not provided_password or not isinstance(provided_password, str):
        return False
    if "$" not in stored_hash:
        return False

    parts = stored_hash.split("$")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return False

    salt_hex, hash_hex = parts
    try:
        salt = binascii.unhexlify(salt_hex.encode("ascii"))
        expected = binascii.unhexlify(hash_hex.encode("ascii"))
        if len(salt) < 8 or len(expected) != 32:
            return False
        dk = hashlib.pbkdf2_hmac("sha256", provided_password.encode("utf-8"), salt, 100000)
        return hmac.compare_digest(dk, expected)
    except Exception:
        return False

