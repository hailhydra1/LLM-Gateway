import hashlib
import secrets

KEY_PREFIX = "gw-"


def generate_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


def hash_key(key: str) -> str:
    # Keys are 256 bits of randomness, so a fast unsalted hash is safe (no dictionary to attack);
    # it also lets us look a key up by hash with a plain indexed query.
    return hashlib.sha256(key.encode()).hexdigest()
