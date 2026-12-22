"""Password hashing and a tiny in-memory rate limiter."""
import hashlib
import hmac
import os
import time
from collections import defaultdict, deque

SCRYPT = dict(n=2**14, r=8, p=1)


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **SCRYPT)
    return f"scrypt${salt.hex()}${digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    if stored.startswith("scrypt$"):
        _, salt, digest = stored.split("$")
        new = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), **SCRYPT)
        return hmac.compare_digest(new.hex(), digest)
    # accounts created before salted hashing used plain SHA-256; they are upgraded at login
    return hmac.compare_digest(stored, hashlib.sha256(password.encode()).hexdigest())


def is_legacy_hash(stored: str) -> bool:
    return not stored.startswith("scrypt$")


class Throttle:
    """At most `limit` events per `seconds` for each key (per process, in memory)."""
    # ponytail: one process only and keys are never pruned; use Redis if you run several workers

    def __init__(self, limit: int, seconds: int):
        self.limit, self.seconds = limit, seconds
        self.events = defaultdict(deque)

    def allowed(self, key) -> bool:
        queue, now = self.events[key], time.monotonic()
        while queue and now - queue[0] > self.seconds:
            queue.popleft()
        return len(queue) < self.limit

    def record(self, key):
        self.events[key].append(time.monotonic())

    def hit(self, key) -> bool:
        """Record an event; False if the key is over its limit."""
        ok = self.allowed(key)
        if ok:
            self.record(key)
        return ok
