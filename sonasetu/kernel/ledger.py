"""Append-only, hash-chained, double-entry fine-gold ledger.

- Every entry body is immutable once written; its hash chains to the previous one.
- Signatures are separate append-only records over the entry hash (Ed25519).
- An entry that moves metal or money ("postings") counts only once every required
  signer has signed. Agents can never sign: signers must be human parties.
- Postings are double entry: metal postings sum to zero in micrograms of fine
  gold, money postings sum to zero in paise. Gold can move between accounts but
  can never appear or vanish.
- Corrections are new entries that reverse earlier ones; nothing is edited.

Prototype note: signing keys are held by the server for the demo. In production
each party's key lives on their own phone and the server only verifies.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from nacl.encoding import HexEncoder
from nacl.exceptions import BadSignatureError
from nacl.signing import SigningKey, VerifyKey

GENESIS = "0" * 64


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class LedgerError(Exception):
    pass


@dataclass
class Entry:
    seq: int
    id: str
    ts: str
    type: str
    actor: str
    payload: dict
    postings: list  # [[account, ug], ...]
    money: list  # [[account, paise], ...]
    required: list  # party ids who must sign
    prev_hash: str
    hash: str
    signatures: dict = field(default_factory=dict)  # party -> {sig, ts}

    @property
    def locked(self) -> bool:
        return all(p in self.signatures for p in self.required)

    @property
    def status(self) -> str:
        if not self.required:
            return "recorded"
        if self.locked:
            return "locked"
        missing = [p for p in self.required if p not in self.signatures]
        return "pending:" + ",".join(missing)

    def body(self) -> dict:
        return {
            "seq": self.seq, "id": self.id, "ts": self.ts, "type": self.type,
            "actor": self.actor, "payload": self.payload, "postings": self.postings,
            "money": self.money, "required": self.required, "prev_hash": self.prev_hash,
        }

    def to_dict(self) -> dict:
        d = self.body()
        d["hash"] = self.hash
        d["signatures"] = self.signatures
        d["status"] = self.status
        return d


class Ledger:
    HUMAN_ROLES = {"jeweller", "karigar", "subkarigar", "refiner", "staff"}

    def __init__(self, path: str = ":memory:"):
        self.path = path
        self._lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL") if path != ":memory:" else None
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS parties(id TEXT PRIMARY KEY, role TEXT, name TEXT,
                lang TEXT, meta TEXT, sk TEXT, vk TEXT);
            CREATE TABLE IF NOT EXISTS entries(seq INTEGER PRIMARY KEY, id TEXT UNIQUE,
                body TEXT, hash TEXT);
            CREATE TABLE IF NOT EXISTS signatures(entry_id TEXT, party TEXT, sig TEXT, ts TEXT,
                PRIMARY KEY(entry_id, party));
            """
        )
        self.parties: dict[str, dict] = {}
        self.entries: list[Entry] = []
        self.by_id: dict[str, Entry] = {}
        self._load()

    # ------------------------------------------------------------------ parties
    def _load(self):
        for row in self.db.execute("SELECT id, role, name, lang, meta, sk, vk FROM parties"):
            pid, role, name, lang, meta, sk, vk = row
            self.parties[pid] = {"id": pid, "role": role, "name": name, "lang": lang,
                                 "meta": json.loads(meta or "{}"), "_sk": sk, "vk": vk}
        sigs = defaultdict(dict)
        for eid, party, sig, ts in self.db.execute("SELECT entry_id, party, sig, ts FROM signatures"):
            sigs[eid][party] = {"sig": sig, "ts": ts}
        for seq, eid, body, h in self.db.execute("SELECT seq, id, body, hash FROM entries ORDER BY seq"):
            b = json.loads(body)
            e = Entry(hash=h, signatures=sigs.get(eid, {}), **b)
            self.entries.append(e)
            self.by_id[eid] = e

    def add_party(self, pid: str, role: str, name: str, lang: str = "en", **meta) -> dict:
        with self._lock:
            if pid in self.parties:
                return self.public_party(pid)
            sk = SigningKey.generate()
            vk = sk.verify_key.encode(encoder=HexEncoder).decode()
            p = {"id": pid, "role": role, "name": name, "lang": lang, "meta": meta,
                 "_sk": sk.encode(encoder=HexEncoder).decode(), "vk": vk}
            self.parties[pid] = p
            self.db.execute("INSERT INTO parties VALUES (?,?,?,?,?,?,?)",
                            (pid, role, name, lang, json.dumps(meta), p["_sk"], vk))
            self.db.commit()
            return self.public_party(pid)

    def public_party(self, pid: str) -> dict:
        p = self.parties[pid]
        return {k: v for k, v in p.items() if not k.startswith("_")}

    def parties_by_role(self, role: str) -> list[dict]:
        return [self.public_party(p) for p, v in self.parties.items() if v["role"] == role]

    # ------------------------------------------------------------------ append
    def append(self, type: str, actor: str, payload: dict, postings: list | None = None,
               money: list | None = None, required: list | None = None, ts: str | None = None) -> Entry:
        postings = [[a, int(v)] for a, v in (postings or []) if int(v) != 0]
        money = [[a, int(v)] for a, v in (money or []) if int(v) != 0]
        required = list(required or [])
        if sum(v for _, v in postings) != 0:
            raise LedgerError("metal postings must sum to zero (double entry)")
        if sum(v for _, v in money) != 0:
            raise LedgerError("money postings must sum to zero (double entry)")
        if (postings or money) and len(set(required)) < 2:
            raise LedgerError("anything that moves metal or money needs two human signers")
        for p in required:
            if p not in self.parties or self.parties[p]["role"] not in self.HUMAN_ROLES:
                raise LedgerError(f"{p} cannot sign: only human parties sign")
        with self._lock:
            seq = len(self.entries) + 1
            prev = self.entries[-1].hash if self.entries else GENESIS
            e = Entry(seq=seq, id=uuid.uuid4().hex[:12], ts=ts or now_iso(), type=type,
                      actor=actor, payload=payload, postings=postings, money=money,
                      required=required, prev_hash=prev, hash="")
            e.hash = sha256(canonical(e.body()))
            self.entries.append(e)
            self.by_id[e.id] = e
            self.db.execute("INSERT INTO entries VALUES (?,?,?,?)",
                            (seq, e.id, canonical(e.body()), e.hash))
            self.db.commit()
            return e

    def sign(self, entry_id: str, party: str, ts: str | None = None) -> Entry:
        with self._lock:
            e = self.by_id.get(entry_id)
            if not e:
                raise LedgerError("no such entry")
            if party not in e.required:
                raise LedgerError(f"{party} is not a signer of this entry")
            if party in e.signatures:
                return e
            sk = SigningKey(self.parties[party]["_sk"].encode(), encoder=HexEncoder)
            sig = sk.sign(e.hash.encode()).signature.hex()
            ts = ts or now_iso()
            e.signatures[party] = {"sig": sig, "ts": ts}
            self.db.execute("INSERT INTO signatures VALUES (?,?,?,?)", (entry_id, party, sig, ts))
            self.db.commit()
            return e

    def append_signed(self, type: str, actor: str, payload: dict, signers: list, **kw) -> Entry:
        """Convenience for the simulator and for flows where both parties have already
        confirmed on their own devices."""
        e = self.append(type, actor, payload, required=signers, **kw)
        for p in signers:
            self.sign(e.id, p, ts=kw.get("ts"))
        return e

    # ------------------------------------------------------------------ queries
    def balances(self, upto_ts: str | None = None) -> tuple[dict, dict]:
        metal, cash = defaultdict(int), defaultdict(int)
        for e in self.entries:
            if upto_ts and e.ts > upto_ts:
                continue
            if e.locked:
                for a, v in e.postings:
                    metal[a] += v
                for a, v in e.money:
                    cash[a] += v
        return dict(metal), dict(cash)

    def find(self, type: str | None = None, **match) -> list[Entry]:
        out = []
        for e in self.entries:
            if type and e.type != type:
                continue
            if all(e.payload.get(k) == v for k, v in match.items()):
                out.append(e)
        return out

    def verify_chain(self) -> dict:
        prev = GENESIS
        for e in self.entries:
            if e.prev_hash != prev:
                return {"ok": False, "broken_at": e.seq, "reason": "prev_hash mismatch"}
            if sha256(canonical(e.body())) != e.hash:
                return {"ok": False, "broken_at": e.seq, "reason": "body hash mismatch"}
            for p, s in e.signatures.items():
                try:
                    VerifyKey(self.parties[p]["vk"].encode(), encoder=HexEncoder).verify(
                        e.hash.encode(), bytes.fromhex(s["sig"]))
                except (BadSignatureError, KeyError):
                    return {"ok": False, "broken_at": e.seq, "reason": f"bad signature by {p}"}
            prev = e.hash
        return {"ok": True, "entries": len(self.entries), "head": prev}

    def head(self) -> str:
        return self.entries[-1].hash if self.entries else GENESIS

    def receipt(self, entry_id: str) -> dict:
        """What both phones receive: enough to verify the entry without trusting SonaSetu."""
        e = self.by_id[entry_id]
        return {"entry": e.to_dict(), "chain_head": self.head(),
                "verify_keys": {p: self.parties[p]["vk"] for p in e.required}}
