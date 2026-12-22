from __future__ import annotations

import asyncio

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

MIN_LENGTH = 12
MAX_LENGTH = 128
# Each hash uses 64 MiB, on a server that also runs the gateway.
MAX_PARALLEL_HASHES = 2
COMMON_PASSWORDS = frozenset({
    "123456789012", "1234567890123", "111111111111", "000000000000", "123123123123",
    "password1234", "password12345", "passwordpassword", "password123!", "passw0rd1234",
    "qwertyuiop12", "qwertyuiop123", "qwerty123456", "1q2w3e4r5t6y", "abcdefghijkl",
    "adminadminadmin", "administrator", "administrator1", "changemenow1", "changeme1234",
    "letmeinplease", "welcome12345", "iloveyou1234", "tomatotomato", "tomatoai1234",
})

_hasher = PasswordHasher()
_slots = asyncio.Semaphore(MAX_PARALLEL_HASHES)
# Checked when there is no real hash, so an unknown email takes as long as a known one.
_DUMMY_HASH = _hasher.hash("no-such-user")


def problem_with(password: str) -> str | None:
    """Why this password is not acceptable, or None."""
    if not MIN_LENGTH <= len(password) <= MAX_LENGTH:
        return f"Password must be {MIN_LENGTH} to {MAX_LENGTH} characters"
    lowered = password.lower()
    if lowered in COMMON_PASSWORDS or len(set(lowered)) < 4:
        return "This password is too easy to guess"
    return None


async def hash_password(password: str) -> str:
    async with _slots:
        return await asyncio.to_thread(_hasher.hash, password)


async def verify_password(password_hash: str, password: str) -> bool:
    async with _slots:
        matches = await asyncio.to_thread(_matches, password_hash or _DUMMY_HASH, password)
    return matches and bool(password_hash)


def _matches(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False
