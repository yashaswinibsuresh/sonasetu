"""Accounts: phone + PIN logins mapped to ledger parties, invites and contacts.

Kept apart from the ledger on purpose: the ledger holds signed facts about gold and money,
this store holds who may log in as which party.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone


def _hash_pin(pin: str, salt: bytes) -> str:
    return hashlib.scrypt(pin.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32).hex()


def normalise_phone(phone: str) -> str:
    digits = "".join(c for c in str(phone) if c.isdigit())
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    if len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) != 10 or digits[0] not in "6789":
        raise ValueError("enter a 10-digit Indian mobile number")
    return digits


def valid_pin(pin: str) -> bool:
    return isinstance(pin, str) and pin.isdigit() and 4 <= len(pin) <= 6


class Accounts:
    def __init__(self, path: str):
        self._lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL") if path != ":memory:" else None
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS users(phone TEXT PRIMARY KEY, party TEXT UNIQUE, pin TEXT, salt TEXT,
                created TEXT);
            CREATE TABLE IF NOT EXISTS invites(token TEXT PRIMARY KEY, party TEXT, phone TEXT, created_by TEXT,
                expires TEXT, claimed INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS links(a TEXT, b TEXT, PRIMARY KEY(a, b));
            CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
            """
        )
        self.db.commit()
        self._fails: dict[str, list[float]] = {}

    # ------------------------------------------------------------------ users
    def create_user(self, phone: str, pin: str, party: str):
        with self._lock:
            salt = secrets.token_bytes(16)
            self.db.execute("INSERT INTO users VALUES (?,?,?,?,?)",
                            (phone, party, _hash_pin(pin, salt), salt.hex(),
                             datetime.now(timezone.utc).isoformat(timespec="seconds")))
            self.db.commit()

    def user_by_phone(self, phone: str):
        r = self.db.execute("SELECT phone, party, pin, salt FROM users WHERE phone=?", (phone,)).fetchone()
        return dict(zip(("phone", "party", "pin", "salt"), r)) if r else None

    def user_by_party(self, party: str):
        r = self.db.execute("SELECT phone, party, pin, salt FROM users WHERE party=?", (party,)).fetchone()
        return dict(zip(("phone", "party", "pin", "salt"), r)) if r else None

    def locked_out(self, key: str) -> bool:
        now = time.time()
        fails = [t for t in self._fails.get(key, []) if now - t < 600]
        self._fails[key] = fails
        return len(fails) >= 5

    def check_pin(self, user: dict, pin: str) -> bool:
        key = user["phone"]
        if self.locked_out(key):
            return False
        ok = hmac.compare_digest(_hash_pin(pin, bytes.fromhex(user["salt"])), user["pin"])
        if not ok:
            self._fails.setdefault(key, []).append(time.time())
        else:
            self._fails.pop(key, None)
        return ok

    def set_pin(self, party: str, pin: str):
        with self._lock:
            salt = secrets.token_bytes(16)
            self.db.execute("UPDATE users SET pin=?, salt=? WHERE party=?", (_hash_pin(pin, salt), salt.hex(), party))
            self.db.commit()

    # ------------------------------------------------------------------ invites
    def create_invite(self, party: str, phone: str, created_by: str, days: int = 14) -> str:
        with self._lock:
            token = secrets.token_urlsafe(12)
            exp = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(timespec="seconds")
            self.db.execute("INSERT INTO invites VALUES (?,?,?,?,?,0)", (token, party, phone, created_by, exp))
            self.db.commit()
            return token

    def invite(self, token: str):
        r = self.db.execute("SELECT token, party, phone, created_by, expires, claimed FROM invites WHERE token=?",
                            (token,)).fetchone()
        if not r:
            return None
        d = dict(zip(("token", "party", "phone", "created_by", "expires", "claimed"), r))
        d["expired"] = d["expires"] < datetime.now(timezone.utc).isoformat(timespec="seconds")
        return d

    def claim_invite(self, token: str):
        with self._lock:
            self.db.execute("UPDATE invites SET claimed=1 WHERE token=?", (token,))
            self.db.commit()

    # ------------------------------------------------------------------ contacts
    def link(self, a: str, b: str):
        with self._lock:
            self.db.execute("INSERT OR IGNORE INTO links VALUES (?,?)", (a, b))
            self.db.execute("INSERT OR IGNORE INTO links VALUES (?,?)", (b, a))
            self.db.commit()

    def contacts(self, a: str) -> list[str]:
        return [r[0] for r in self.db.execute("SELECT b FROM links WHERE a=?", (a,))]

    # ------------------------------------------------------------------ small key-value store
    def get(self, k: str, default=None):
        r = self.db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return json.loads(r[0]) if r else default

    def put(self, k: str, v):
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO kv VALUES (?,?)", (k, json.dumps(v)))
            self.db.commit()
