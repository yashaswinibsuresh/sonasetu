"""SonaSetu web API.

Two worlds run side by side:
  - live: real accounts that people create with a phone number and PIN.
  - demo: the six-month simulated market (3 shops, 10 karigars), resettable, with one-tap persona logins.

Every request runs under its world's lock, because the in-memory views are rebuilt from the ledger.
Run:  uvicorn sonasetu.app:app --host 0.0.0.0 --port 8000
"""
from __future__ import annotations

import io
import json
import os
import secrets
import threading
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from itsdangerous import BadSignature, URLSafeTimedSerializer
from pydantic import BaseModel, Field

from .accounts import Accounts, normalise_phone, valid_pin
from .agents.agents import Agents
from .agents.negotiation import open_negotiation, red_team
from .kernel import capacity as cap
from .kernel import gst
from .kernel.ledger import LedgerError
from .kernel.units import KARAT_PPT, UNIT_MG, ug_to_g_str
from .perception import adapters
from .perception.numbers import parse_weight, readback
from .service import FlowError, SonaSetu

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("SONASETU_DATA", ROOT / "data"))
DATA.mkdir(parents=True, exist_ok=True)
WEB = ROOT / "web"
DEMO_PIN = "1234"
COOKIE = "ss_session"
HUMAN = {"jeweller", "karigar", "subkarigar", "refiner"}


def _secret() -> str:
    env = os.environ.get("SONASETU_SECRET")
    if env:
        return env
    f = DATA / "secret.key"
    if not f.exists():
        f.write_text(secrets.token_hex(32))
    return f.read_text().strip()


SER = URLSafeTimedSerializer(_secret(), salt="sonasetu-session")


# ====================================================================== worlds
class World:
    def __init__(self, name: str):
        self.name = name
        self.lock = threading.RLock()
        self.s: SonaSetu | None = None
        self.acc: Accounts | None = None
        self.meta: dict = {}

    def today(self) -> date:
        if self.name == "demo":
            from .sim.market import TODAY
            return max(TODAY, date.today()) if os.environ.get("SONASETU_DEMO_REALTIME") else TODAY
        return date.today()

    def agents(self) -> Agents:
        return Agents(self.s, self.today())


LIVE, DEMO = World("live"), World("demo")


def _open_live():
    LIVE.s = SonaSetu(str(DATA / "live.db"), platform_seed=_secret() + "live")
    LIVE.acc = Accounts(str(DATA / "live_accounts.db"))


def _build_demo(reset: bool = False):
    from .sim.market import build, save_truth
    db = DATA / "demo.db"
    meta_f = DATA / "demo_meta.json"
    if reset or not db.exists() or not meta_f.exists():
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(db) + suffix)
            if p.exists():
                p.unlink()
        s, truth = build(str(db))
        save_truth(truth, str(DATA / "demo_truth.json"))
        DEMO.s = s
        ag = Agents(s, DEMO.today())
        actions = ag.tick()
        meta = {"demo_jobs": getattr(s, "demo_jobs", {}), "built": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "first_tick": actions}
        try:
            from .metrics import evaluate
            meta["metrics"] = evaluate(s, truth.to_dict(), DEMO.today())
        except Exception as e:  # metrics never block the demo
            meta["metrics_error"] = str(e)
        meta_f.write_text(json.dumps(meta, default=str))
    else:
        DEMO.s = SonaSetu(str(db))
    DEMO.meta = json.loads(meta_f.read_text())
    DEMO.acc = Accounts(":memory:")


def startup():
    _open_live()
    if os.environ.get("SONASETU_NO_DEMO") != "1":
        _build_demo()


# ====================================================================== app
from contextlib import asynccontextmanager


@asynccontextmanager
async def _lifespan(_app):
    if LIVE.s is None:
        startup()
    yield


app = FastAPI(title="SonaSetu", version="1.0", lifespan=_lifespan)


@app.middleware("http")
async def _ensure_started(request, call_next):
    if LIVE.s is None:
        with LIVE.lock:
            if LIVE.s is None:
                startup()
    return await call_next(request)


@app.exception_handler(FlowError)
async def _flow(_, e):
    return JSONResponse({"error": str(e)}, status_code=400)


@app.exception_handler(LedgerError)
async def _ledger(_, e):
    return JSONResponse({"error": str(e)}, status_code=400)


@app.exception_handler(ValueError)
async def _value(_, e):
    return JSONResponse({"error": str(e)}, status_code=400)


class Ctx:
    def __init__(self, world: World, party: str):
        self.w, self.party = world, party
        self.s = world.s
        self.p = world.s.ledger.parties[party]
        self.role = self.p["role"]

    @property
    def today(self):
        return self.w.today()


def _session(request: Request) -> dict | None:
    tok = request.cookies.get(COOKIE)
    if not tok:
        return None
    try:
        return SER.loads(tok, max_age=60 * 60 * 24 * 30)
    except BadSignature:
        return None


@contextmanager
def _locked(world: World):
    with world.lock:
        yield


def ctx(request: Request) -> Ctx:
    sess = _session(request)
    if not sess:
        raise HTTPException(401, "please log in")
    world = DEMO if sess.get("w") == "demo" else LIVE
    if world.s is None or sess["p"] not in world.s.ledger.parties:
        raise HTTPException(401, "please log in again")
    return Ctx(world, sess["p"])


def _set_session(resp: Response, world: str, party: str):
    resp.set_cookie(COOKIE, SER.dumps({"w": world, "p": party}), max_age=60 * 60 * 24 * 30, httponly=True,
                    samesite="lax", secure=os.environ.get("SONASETU_SECURE_COOKIE") == "1")


def _check_sign_pin(c: Ctx, pin: str | None):
    """Signing needs the PIN again, so a borrowed phone with an open session cannot sign."""
    if c.w.name == "demo":
        if pin != DEMO_PIN:
            raise HTTPException(403, f"wrong PIN (demo PIN is {DEMO_PIN})")
        return
    u = c.w.acc.user_by_party(c.party)
    if not u or not pin or not c.w.acc.check_pin(u, pin):
        raise HTTPException(403, "wrong PIN")


def _job_for(c: Ctx, job_id: str) -> dict:
    j = c.s.jobs.get(job_id)
    if not j:
        raise HTTPException(404, "no such job")
    subs = {h["sub"] for h in j["handoffs"]}
    if c.party not in (j["jeweller"], j["karigar"]) and c.party not in subs:
        raise HTTPException(403, "this job is not yours")
    return j


def g(ug: int | None) -> str:
    return ug_to_g_str(int(ug or 0))


# ====================================================================== auth & accounts
class Signup(BaseModel):
    phone: str
    pin: str
    name: str = Field(min_length=2, max_length=60)
    role: str
    lang: str = "en"
    upi: str | None = None
    shop: str | None = None
    city: str | None = None
    gstin: str | None = None


def _new_party(world: World, role: str, name: str, lang: str, phone: str, **meta) -> str:
    pid = ("j_" if role == "jeweller" else "k_" if role == "karigar" else "s_" if role == "subkarigar" else "r_") \
          + uuid.uuid4().hex[:8]
    world.s.add_party(pid, role, name.strip(), lang, phone=phone, **{k: v for k, v in meta.items() if v})
    return pid


def _default_scale(world: World, pid: str, role: str):
    sid = f"S-{pid[2:]}-own" if role != "jeweller" else f"S-{pid[2:]}-counter"
    if sid not in world.s.kaanta.scales:
        label = "Shop counter scale" if role == "jeweller" else "My scale"
        world.s.register_scale(sid, pid, 1 if role == "jeweller" else 10, label,
                               repeat_sd_mg=1.0 if role == "jeweller" else 2.0)


@app.post("/api/signup")
def signup(b: Signup, response: Response):
    if b.role not in HUMAN:
        raise HTTPException(400, "role must be jeweller, karigar, subkarigar or refiner")
    phone = normalise_phone(b.phone)
    if not valid_pin(b.pin):
        raise HTTPException(400, "PIN must be 4 to 6 digits")
    with _locked(LIVE):
        if LIVE.acc.user_by_phone(phone):
            raise HTTPException(409, "this number already has an account; log in instead")
        pid = _new_party(LIVE, b.role, b.name, b.lang, phone, upi=b.upi, shop=b.shop, city=b.city, gstin=b.gstin)
        LIVE.acc.create_user(phone, b.pin, pid)
        _default_scale(LIVE, pid, b.role)
    _set_session(response, "live", pid)
    return {"ok": True, "party": pid}


class Login(BaseModel):
    phone: str
    pin: str


@app.post("/api/login")
def login(b: Login, response: Response):
    phone = normalise_phone(b.phone)
    u = LIVE.acc.user_by_phone(phone)
    if not u:
        raise HTTPException(401, "no account with this number")
    if LIVE.acc.locked_out(phone):
        raise HTTPException(429, "too many wrong PINs; try again in 10 minutes")
    if not LIVE.acc.check_pin(u, b.pin):
        raise HTTPException(401, "wrong PIN")
    _set_session(response, "live", u["party"])
    return {"ok": True}


@app.post("/api/logout")
def logout(response: Response):
    response.delete_cookie(COOKIE)
    return {"ok": True}


@app.get("/api/me")
def me(c: Ctx = Depends(ctx)):
    with _locked(c.w):
        p = c.s.party(c.party)
        scales = [{"id": sid, "label": sc.label, "resolution_mg": sc.resolution_mg}
                  for sid, sc in c.s.kaanta.scales.items() if sc.owner == c.party]
        pend = [e for e in c.s.ledger.entries if e.required and not e.locked and c.party in e.required
                and c.party not in e.signatures]
        return {"party": c.party, "world": c.w.name, "role": c.role, "name": p["name"], "lang": p["lang"],
                "meta": {k: v for k, v in p["meta"].items() if k in ("phone", "upi", "shop", "city", "gstin")},
                "scales": scales, "pending_signatures": len(pend), "today": c.today.isoformat(),
                "ai": adapters.vision_available(), "speech": adapters.speech_available(),
                "demo_pin": DEMO_PIN if c.w.name == "demo" else None}


class Profile(BaseModel):
    name: str | None = None
    lang: str | None = None
    upi: str | None = None
    new_pin: str | None = None
    pin: str


@app.post("/api/profile")
def profile(b: Profile, c: Ctx = Depends(ctx)):
    _check_sign_pin(c, b.pin)
    with _locked(c.w):
        p = c.s.ledger.parties[c.party]
        if b.name:
            p["name"] = b.name.strip()
        if b.lang in ("en", "hi", "kn"):
            p["lang"] = b.lang
        if b.upi is not None:
            p["meta"]["upi"] = b.upi.strip()
        c.s.ledger.db.execute("UPDATE parties SET name=?, lang=?, meta=? WHERE id=?",
                              (p["name"], p["lang"], json.dumps(p["meta"]), c.party))
        c.s.ledger.db.commit()
        if b.new_pin and c.w.name == "live":
            if not valid_pin(b.new_pin):
                raise HTTPException(400, "PIN must be 4 to 6 digits")
            c.w.acc.set_pin(c.party, b.new_pin)
    return {"ok": True}


# ---------------------------------------------------------------- demo
DEMO_PERSONAS = [
    ("k_manju", "Karigar with work from all three shops. Start here."),
    ("j_ravi", "Jeweller whose counter scale has started drifting"),
    ("j_lakshmi", "Jeweller who pays late"),
    ("j_balaji", "Jeweller"),
    ("k_tapas", "Karigar whose losses have crept above the norm"),
    ("k_raju", "Karigar whose returns sometimes test below 916"),
    ("s_noor", "Stone-setter (sub-karigar)"),
    ("r_shakti", "Refiner who assays dust lots"),
]


@app.get("/api/demo/personas")
def personas():
    if DEMO.s is None:
        return {"available": False}
    return {"available": True, "pin": DEMO_PIN, "built": DEMO.meta.get("built"),
            "personas": [{"id": p, "name": DEMO.s.name(p), "role": DEMO.s.ledger.parties[p]["role"], "about": a}
                         for p, a in DEMO_PERSONAS if p in DEMO.s.ledger.parties],
            "acts": DEMO.meta.get("demo_jobs", {})}


class DemoLogin(BaseModel):
    persona: str


@app.post("/api/demo/login")
def demo_login(b: DemoLogin, response: Response):
    if DEMO.s is None or b.persona not in DEMO.s.ledger.parties:
        raise HTTPException(404, "no such demo persona")
    _set_session(response, "demo", b.persona)
    return {"ok": True}


_last_reset = {"t": 0.0}


@app.post("/api/demo/reset")
def demo_reset():
    import time
    if time.time() - _last_reset["t"] < 60:
        raise HTTPException(429, "the demo was reset less than a minute ago")
    _last_reset["t"] = time.time()
    with _locked(DEMO):
        _build_demo(reset=True)
    return {"ok": True, "built": DEMO.meta.get("built")}


# ---------------------------------------------------------------- contacts and invites
class NewContact(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    phone: str
    role: str
    lang: str = "en"


@app.get("/api/contacts")
def contacts(c: Ctx = Depends(ctx)):
    with _locked(c.w):
        ids = set(c.w.acc.contacts(c.party))
        for j in c.s.jobs.values():
            if c.party == j["jeweller"]:
                ids.add(j["karigar"])
            if c.party == j["karigar"]:
                ids.add(j["jeweller"])
                ids |= {h["sub"] for h in j["handoffs"]}
            if c.party in {h["sub"] for h in j["handoffs"]}:
                ids.add(j["karigar"])
        if c.role == "karigar":
            ids |= {p["id"] for p in c.s.ledger.parties_by_role("refiner")} if c.w.name == "demo" else set()
            ids |= {p["id"] for p in c.s.ledger.parties_by_role("subkarigar")} if c.w.name == "demo" else set()
        out = []
        for pid in sorted(ids):
            if pid not in c.s.ledger.parties:
                continue
            p = c.s.ledger.parties[pid]
            has_account = c.w.name == "demo" or bool(c.w.acc.user_by_party(pid))
            out.append({"id": pid, "name": p["name"], "role": p["role"], "on_sonasetu": has_account,
                        "phone_last4": str(p["meta"].get("phone", ""))[-4:]})
        return {"contacts": out}


@app.post("/api/contacts")
def add_contact(b: NewContact, request: Request, c: Ctx = Depends(ctx)):
    if b.role not in HUMAN:
        raise HTTPException(400, "unknown role")
    phone = normalise_phone(b.phone)
    with _locked(c.w):
        if c.w.name == "live":
            u = c.w.acc.user_by_phone(phone)
            if u:
                c.w.acc.link(c.party, u["party"])
                return {"id": u["party"], "name": c.s.name(u["party"]), "already_on_sonasetu": True}
            # someone else may already have invited this number: reuse that party
            existing = next((pid for pid, p in c.s.ledger.parties.items() if p["meta"].get("phone") == phone), None)
            pid = existing or _new_party(c.w, b.role, b.name, b.lang, phone)
        else:
            pid = _new_party(c.w, b.role, b.name, b.lang, phone)
        c.w.acc.link(c.party, pid)
        _default_scale(c.w, pid, b.role)
        token = c.w.acc.create_invite(pid, phone, c.party)
        base = str(request.base_url).rstrip("/")
        url = f"{base}/#/invite/{token}"
        msg = (f"{c.s.name(c.party)} has added you on SonaSetu, the shared gold khata for job-work. "
               f"Your records stay yours. Open this link to set your PIN: {url}")
        return {"id": pid, "name": b.name, "invite_url": url,
                "whatsapp": f"https://wa.me/91{phone}?text={_q(msg)}", "message": msg}


def _q(s: str) -> str:
    from urllib.parse import quote
    return quote(s)


@app.get("/api/invite/{token}")
def invite_info(token: str):
    inv = LIVE.acc.invite(token)
    if not inv or inv["claimed"] or inv["expired"]:
        raise HTTPException(404, "this invite link is used or expired")
    p = LIVE.s.ledger.parties[inv["party"]]
    return {"name": p["name"], "role": p["role"], "invited_by": LIVE.s.name(inv["created_by"]),
            "phone_last4": inv["phone"][-4:]}


class Claim(BaseModel):
    pin: str
    name: str | None = None
    lang: str = "en"
    upi: str | None = None


@app.post("/api/invite/{token}")
def invite_claim(token: str, b: Claim, response: Response):
    with _locked(LIVE):
        inv = LIVE.acc.invite(token)
        if not inv or inv["claimed"] or inv["expired"]:
            raise HTTPException(404, "this invite link is used or expired")
        if not valid_pin(b.pin):
            raise HTTPException(400, "PIN must be 4 to 6 digits")
        if LIVE.acc.user_by_phone(inv["phone"]):
            raise HTTPException(409, "this number already has an account; log in instead")
        pid = inv["party"]
        p = LIVE.s.ledger.parties[pid]
        if b.name:
            p["name"] = b.name.strip()
        p["lang"] = b.lang
        if b.upi:
            p["meta"]["upi"] = b.upi.strip()
        LIVE.s.ledger.db.execute("UPDATE parties SET name=?, lang=?, meta=? WHERE id=?",
                                 (p["name"], p["lang"], json.dumps(p["meta"]), pid))
        LIVE.s.ledger.db.commit()
        LIVE.acc.create_user(inv["phone"], b.pin, pid)
        LIVE.acc.claim_invite(token)
    _set_session(response, "live", pid)
    return {"ok": True}


# ====================================================================== scales and Kaanta
class NewScale(BaseModel):
    label: str = Field(min_length=2, max_length=40)
    resolution_mg: int = 10


@app.post("/api/scales")
def add_scale(b: NewScale, c: Ctx = Depends(ctx)):
    if b.resolution_mg not in (1, 5, 10, 20, 50, 100):
        raise HTTPException(400, "resolution must be 1, 5, 10, 20, 50 or 100 mg")
    with _locked(c.w):
        sid = f"S-{c.party[2:]}-{uuid.uuid4().hex[:4]}"
        c.s.register_scale(sid, c.party, b.resolution_mg, b.label, repeat_sd_mg=max(1.0, b.resolution_mg / 5))
        return {"id": sid}


class CheckWeight(BaseModel):
    ref_mg: int
    reading_mg: int


@app.post("/api/scales/{sid}/check")
def check_weight(sid: str, b: CheckWeight, c: Ctx = Depends(ctx)):
    with _locked(c.w):
        sc = c.s.kaanta.scales.get(sid)
        if not sc or sc.owner != c.party:
            raise HTTPException(404, "not your scale")
        c.s.check_weight(sid, b.ref_mg, b.reading_mg, c.party)
        b_, sd = c.s.kaanta.bias(sid)
        return {"bias_mg": round(b_, 1), "sd_mg": round(sd, 1)}


@app.get("/api/kaanta")
def kaanta(c: Ctx = Depends(ctx)):
    with _locked(c.w):
        st = c.s.kaanta.status()
        mine = {sid for sid, sc in c.s.kaanta.scales.items() if sc.owner == c.party}
        # scales of people I trade with are relevant too: I weigh against them
        partners = set()
        for j in c.s.jobs.values():
            if c.party in (j["jeweller"], j["karigar"]):
                partners |= {j["jeweller"], j["karigar"]}
        rel = {sid for sid, sc in c.s.kaanta.scales.items() if sc.owner in partners} | mine
        rows = []
        for x in st:
            if x["scale"] not in rel:
                continue
            series = c.s.kaanta.series(x["scale"])
            rows.append({**x, "mine": x["scale"] in mine, "owner_name": c.s.name(x["owner"]),
                         "series": series[-200:]})
        return {"scales": rows,
                "how": "Every time two parties weigh the same piece on two scales, the difference teaches "
                       "SonaSetu about both scales. A check weight anchors them. A scale is flagged only when its "
                       "bias is beyond tolerance with more than 3 standard errors of confidence."}


# ====================================================================== rate
class Rate(BaseModel):
    rupees_per_g_fine: float = Field(gt=1000, lt=100000)
    source: str = Field(min_length=3, max_length=80)


@app.post("/api/rate")
def set_rate(b: Rate, c: Ctx = Depends(ctx)):
    if c.role != "jeweller":
        raise HTTPException(403, "only a jeweller sets the shop rate")
    with _locked(c.w):
        c.s.set_rate(int(round(b.rupees_per_g_fine * 100)), b.source, c.party)
        return {"ok": True}


# ====================================================================== jobs
class Sauda(BaseModel):
    counterparty: str
    design: str = Field(min_length=2, max_length=80)
    category: str
    occasion: str
    allowance_pct: float = Field(ge=0, le=25)
    labour_rs_per_g: float = Field(ge=0, le=5000)
    purity: str = "22K"
    dust_owner: str = "jeweller"
    stones_count: int = 0
    stones_mg: int = 0
    customer: str | None = None
    one_sided: bool = False
    pin: str


@app.post("/api/jobs")
def propose(b: Sauda, c: Ctx = Depends(ctx)):
    _check_sign_pin(c, b.pin)
    if b.category not in cap.STEP_TEMPLATES:
        raise HTTPException(400, f"category must be one of {', '.join(cap.STEP_TEMPLATES)}")
    pur = b.purity.upper().replace(" ", "").replace("CT", "K")
    try:
        ppt = KARAT_PPT[int(pur[:-1])] if pur.endswith("K") else int(pur)
    except (ValueError, KeyError):
        raise HTTPException(400, "purity like 22K or 916")
    if not 375 <= ppt <= 999:
        raise HTTPException(400, "purity must be between 375 and 999")
    date.fromisoformat(b.occasion)
    with _locked(c.w):
        other = c.s.ledger.parties.get(b.counterparty)
        if not other:
            raise HTTPException(404, "add this person as a contact first")
        if c.role == "jeweller" and other["role"] == "karigar":
            J, K = c.party, b.counterparty
        elif c.role == "karigar" and other["role"] == "jeweller":
            J, K = b.counterparty, c.party
        else:
            raise HTTPException(400, "a job is between a jeweller and a karigar")
        one_sided = b.one_sided and c.role == "karigar"
        e = c.s.propose_job(J, K, b.design, b.category, b.occasion, int(round(b.allowance_pct * 100)),
                            int(round(b.labour_rs_per_g * 100)), ppt, b.dust_owner,
                            {"count": b.stones_count, "mg": b.stones_mg}, customer=b.customer, one_sided=one_sided)
        if e.required:
            c.s.sign(e.id, c.party)
        c.w.acc.link(J, K)
        return {"job_id": e.payload["job_id"], "entry": e.id}


def _next_actions(c: Ctx, j: dict) -> list[dict]:
    s, me, st = c.s, c.party, j["state"]
    J, K = j["jeweller"], j["karigar"]
    acts = []
    for e in (s.ledger.by_id[x] for x in j["entries"]):
        if e.required and not e.locked and me in e.required and me not in e.signatures:
            acts.append({"do": "sign", "entry": e.id, "type": e.type,
                         "label": f"Sign the {e.type.lower().replace('_', ' ')} entry"})
    if me not in (J, K):
        return acts
    if st == "terms_signed":
        m = s.match_status(j["job_id"], "issue", me)
        if m["state"] == "agree":
            acts.append({"do": "issue", "label": "Book the issue (both readings agree)"})
        else:
            acts.append({"do": "weigh", "item": "issue", "label": "Weigh the gold being issued", "status": m})
    if st == "in_progress":
        if me == K:
            acts.append({"do": "milestone", "label": "Mark a step done"})
            acts.append({"do": "handoff", "label": "Hand to a sub-karigar / take back"})
        for item in ("return_piece", "scrap"):
            m = s.match_status(j["job_id"], item, me)
            if m["state"] != "agree":
                acts.append({"do": "weigh", "item": item,
                             "label": "Weigh the finished piece" if item == "return_piece" else "Weigh the scrap (lal)",
                             "status": m})
        if s.match_status(j["job_id"], "return_piece")["state"] == "agree":
            acts.append({"do": "receive", "label": "Book the return"})
        acts.append({"do": "water", "label": "Water test (optional purity check)"})
    if st == "returned":
        acts.append({"do": "settle", "label": "See Tula and settle"})
    if st == "settled" and not j.get("paid_ts") and (j.get("labour_paise") or 0) > 0:
        acts.append({"do": "pay", "label": "Pay labour by UPI" if me == J else "Record payment received"})
    return acts


@app.get("/api/jobs")
def my_jobs(c: Ctx = Depends(ctx)):
    with _locked(c.w):
        rows = []
        for j in c.s.jobs.values():
            subs = {h["sub"] for h in j["handoffs"]}
            if c.party in (j["jeweller"], j["karigar"]) or c.party in subs:
                r = c.s.job_summary(j)
                r["needs_me"] = any(a["do"] == "sign" for a in _next_actions(c, j))
                rows.append(r)
        rows.sort(key=lambda r: (not r["needs_me"], r["state"] == "settled", r["created"]), reverse=False)
        open_ = [r for r in rows if r["state"] != "settled"]
        done = sorted([r for r in rows if r["state"] == "settled"], key=lambda r: r["created"], reverse=True)
        return {"open": open_, "settled": done[:100], "settled_total": len(done)}


@app.get("/api/jobs/{job_id}")
def job(job_id: str, c: Ctx = Depends(ctx)):
    with _locked(c.w):
        j = _job_for(c, job_id)
        v = c.s.job_view(job_id, c.party)
        v["next_actions"] = _next_actions(c, j)
        v["steps_all"] = [s for s, _ in cap.STEP_TEMPLATES.get(j["category"], cap.STEP_TEMPLATES["plain"])]
        v["issued_g"] = g(j.get("issued_fine_ug"))
        v["negotiations"] = [n for n in c.s.negotiations.values() if n["job_id"] == job_id]
        v["my_scales"] = [{"id": sid, "label": sc.label} for sid, sc in c.s.kaanta.scales.items() if sc.owner == c.party]
        v["subkarigars"] = [{"id": p["id"], "name": p["name"]} for p in c.s.ledger.parties_by_role("subkarigar")
                            if p["id"] in set(c.w.acc.contacts(c.party)) or c.w.name == "demo"]
        v["entries_detail"] = [{"id": e.id, "type": e.type, "ts": e.ts, "status": e.status,
                                "signed_by": [c.s.name(p) for p in e.signatures]}
                               for e in (c.s.ledger.by_id[x] for x in j["entries"])]
        if j["state"] in ("returned", "settle_pending_signatures", "settled"):
            v["has_tula"] = True
        v.pop("sauda_entry", None)
        return json.loads(json.dumps(v, default=str))


class Capture(BaseModel):
    item: str
    scale_id: str
    value_mg: int | None = None
    text: str | None = None
    method: str = "typed"
    confirmed: bool = False


@app.post("/api/parse")
def parse(b: dict, c: Ctx = Depends(ctx)):
    """Number-safe voice: parse spoken or typed weight, then read it back digit by digit."""
    r = _parse(b.get("text", ""))
    if r["ok"]:
        r["readback"] = readback(r["mg"], r.get("ppt"), c.p["lang"])
    return r


def _parse(text: str) -> dict:
    r = parse_weight(text or "")
    mg = r.get("value_mg")
    return {**r, "ok": bool(mg), "mg": mg, "error": None if mg else f"could not read a weight in '{text}'"}


@app.post("/api/jobs/{job_id}/capture")
def capture(job_id: str, b: Capture, c: Ctx = Depends(ctx)):
    with _locked(c.w):
        j = _job_for(c, job_id)
        sc = c.s.kaanta.scales.get(b.scale_id)
        if not sc or sc.owner != c.party:
            raise HTTPException(400, "use one of your own scales")
        val = b.value_mg
        if val is None and b.text:
            r = _parse(b.text)
            if not r["ok"]:
                raise HTTPException(400, r.get("error", "could not read the weight"))
            val = r["mg"]
        if val is None or not (10 <= val <= 5_000_000):
            raise HTTPException(400, "weight must be between 0.01 g and 5 kg")
        if not b.confirmed:
            return {"confirm": True, "value_mg": val, "readback": readback(val, None, c.p["lang"])}
        res = c.s.capture(job_id, b.item, c.party, b.scale_id, val, b.method)
        if res["state"] == "waiting":
            res = {"state": "waiting", "waiting_for": res["waiting_for"]}
        return res


class Signed(BaseModel):
    pin: str


@app.post("/api/jobs/{job_id}/issue")
def do_issue(job_id: str, b: Signed, c: Ctx = Depends(ctx)):
    _check_sign_pin(c, b.pin)
    with _locked(c.w):
        _job_for(c, job_id)
        e = c.s.issue(job_id, c.party)
        c.s.sign(e.id, c.party)
        return {"entry": e.id, "challan": e.payload["challan"], "fine_g": g(e.payload["fine_ug"])}


class Milestone(BaseModel):
    step: str


@app.post("/api/jobs/{job_id}/milestone")
def do_milestone(job_id: str, b: Milestone, c: Ctx = Depends(ctx)):
    with _locked(c.w):
        j = _job_for(c, job_id)
        if c.party != j["karigar"]:
            raise HTTPException(403, "the karigar marks steps")
        c.s.milestone(job_id, b.step, c.party, via="app")
        return {"ok": True}


class Handoff(BaseModel):
    sub: str
    gross_mg: int = Field(gt=0)
    direction: str
    pin: str


@app.post("/api/jobs/{job_id}/handoff")
def do_handoff(job_id: str, b: Handoff, c: Ctx = Depends(ctx)):
    _check_sign_pin(c, b.pin)
    with _locked(c.w):
        j = _job_for(c, job_id)
        if c.party != j["karigar"]:
            raise HTTPException(403, "the karigar hands work to a sub-karigar")
        if b.direction not in ("out", "back"):
            raise HTTPException(400, "direction is out or back")
        e = c.s.handoff(job_id, c.party, b.sub, b.gross_mg, b.direction)
        c.s.sign(e.id, c.party)
        return {"entry": e.id, "waiting_for": c.s.name(b.sub)}


class Receive(BaseModel):
    pin: str
    huid: str | None = None


@app.post("/api/jobs/{job_id}/receive")
def do_receive(job_id: str, b: Receive, c: Ctx = Depends(ctx)):
    _check_sign_pin(c, b.pin)
    with _locked(c.w):
        _job_for(c, job_id)
        e = c.s.receive(job_id, c.party, huid=b.huid)
        c.s.sign(e.id, c.party)
        return {"entry": e.id}


class SignEntry(BaseModel):
    entry: str
    pin: str


@app.post("/api/sign")
def sign(b: SignEntry, c: Ctx = Depends(ctx)):
    _check_sign_pin(c, b.pin)
    with _locked(c.w):
        e = c.s.ledger.by_id.get(b.entry)
        if not e or c.party not in e.required:
            raise HTTPException(404, "nothing to sign here")
        e = c.s.sign(b.entry, c.party)
        return {"entry": e.id, "status": e.status, "locked": e.locked}


@app.get("/api/pending")
def pending(c: Ctx = Depends(ctx)):
    with _locked(c.w):
        out = []
        for e in c.s.ledger.entries:
            if e.required and not e.locked and c.party in e.required and c.party not in e.signatures:
                jid = e.payload.get("job_id")
                j = c.s.jobs.get(jid) if jid else None
                out.append({"entry": e.id, "type": e.type, "ts": e.ts, "job": jid,
                            "design": j["design"] if j else None, "from": c.s.name(e.actor) if e.actor in c.s.ledger.parties else e.actor,
                            "summary": _entry_summary(c.s, e)})
        return {"pending": out}


def _entry_summary(s: SonaSetu, e) -> str:
    p = e.payload
    if e.type == "SAUDA":
        return (f"{p['design']} ({p['category']}), purity {p['issue_ppt']}, allowance {p['allowance_bp'] / 100:.2f}%, "
                f"labour Rs {p['labour_paise_per_g'] / 100:,.0f}/g, occasion {p['occasion']}, due {p['due']}")
    if e.type == "ISSUE":
        return f"Issue {p['gross_mg'] / 1000:.3f} g at {p['ppt']} = {g(p['fine_ug'])} g fine. Challan {p['challan']}"
    if e.type == "RETURN":
        return (f"Return piece {p['gross_mg'] / 1000:.3f} g (stones {p['stones_mg'] / 1000:.3f} g) at {p['ppt']}, "
                f"scrap {p['scrap_mg'] / 1000:.3f} g")
    if e.type == "SETTLE":
        return (f"Settle: labour Rs {p['labour_paise'] / 100:,.0f}; allowance {g(p['allowance_ug'])} g; "
                f"dust pending {g(p['dust_ug'])} g; balance {g(p['job_balance_ug'])} g ({p['option']})")
    if e.type == "PAYMENT":
        return f"Payment Rs {p['amount_paise'] / 100:,.2f}, UTR {p['utr']}"
    if e.type == "HANDOFF":
        return f"{'Hand over' if p['direction'] == 'out' else 'Take back'} {p['gross_mg'] / 1000:.3f} g"
    if e.type == "ADVANCE":
        return f"Advance Rs {p['amount_paise'] / 100:,.0f}"
    if e.type == "ALLOCATE":
        return f"Dust lot {p['lot_id']}: allocate refiner's recovery"
    if e.type == "DISPUTE_RESOLVED":
        return f"Dispute outcome: {p['outcome']}"
    return e.type


# ---------------------------------------------------------------- Tula, Hisaab, settle, pay
@app.get("/api/jobs/{job_id}/tula")
def tula(job_id: str, c: Ctx = Depends(ctx)):
    with _locked(c.w):
        j = _job_for(c, job_id)
        if not j.get("return_entry"):
            raise HTTPException(400, "Tula runs once the piece is returned")
        h = c.s.hisaab(job_id)
        if c.party != j["karigar"]:
            h.pop("fair_pay", None)  # private to the karigar
        h["explanation"] = h["tula"].get("explanation", [])
        return json.loads(json.dumps(h, default=str))


class Settle(BaseModel):
    option: str = "carry"
    pin: str


@app.post("/api/jobs/{job_id}/settle")
def do_settle(job_id: str, b: Settle, c: Ctx = Depends(ctx)):
    _check_sign_pin(c, b.pin)
    with _locked(c.w):
        _job_for(c, job_id)
        if b.option not in ("metal", "cash", "hold", "carry", "pay_margin_cash"):
            raise HTTPException(400, "unknown option")
        e = c.s.settle(job_id, b.option, c.party)
        c.s.sign(e.id, c.party)
        return {"entry": e.id}


@app.get("/api/jobs/{job_id}/upi")
def upi(job_id: str, c: Ctx = Depends(ctx)):
    with _locked(c.w):
        j = _job_for(c, job_id)
        r = c.s.upi_link(job_id)
        paid = sum(p["amount_paise"] for p in j.get("payments", []))
        r["already_paid_paise"] = paid
        return r


class Payment(BaseModel):
    amount_rs: float = Field(gt=0)
    utr: str = Field(min_length=6, max_length=30)
    pin: str


@app.post("/api/jobs/{job_id}/payment")
def do_payment(job_id: str, b: Payment, c: Ctx = Depends(ctx)):
    _check_sign_pin(c, b.pin)
    with _locked(c.w):
        _job_for(c, job_id)
        e = c.s.record_payment(job_id, int(round(b.amount_rs * 100)), b.utr.strip(), c.party)
        c.s.sign(e.id, c.party)
        return {"entry": e.id}


class Advance(BaseModel):
    counterparty: str
    amount_rs: float = Field(gt=0)
    pin: str


@app.post("/api/advance")
def do_advance(b: Advance, c: Ctx = Depends(ctx)):
    _check_sign_pin(c, b.pin)
    with _locked(c.w):
        if c.role == "jeweller":
            J, K = c.party, b.counterparty
        else:
            J, K = b.counterparty, c.party
        e = c.s.advance(J, K, int(round(b.amount_rs * 100)), c.party)
        c.s.sign(e.id, c.party)
        return {"entry": e.id}


# ---------------------------------------------------------------- water test, hallmark, disputes
class Water(BaseModel):
    dips: list[dict]
    process: str = "mixed"
    temp_c: float = 27.0
    resolution_mg: float = 1.0
    reference: dict | None = None
    stage: str = "return"
    has_stones: bool = False
    hollow: bool = False


@app.post("/api/jobs/{job_id}/water")
def water(job_id: str, b: Water, c: Ctx = Depends(ctx)):
    with _locked(c.w):
        j = _job_for(c, job_id)
        dips = [{"air_mg": int(d["air_mg"]), "displaced_mg": int(d["displaced_mg"])} for d in b.dips]
        if not dips:
            raise HTTPException(400, "add at least one dip")
        res = c.s.water_test(job_id, c.party, dips, b.process, b.temp_c, b.resolution_mg, b.reference, b.stage,
                             b.has_stones or bool(j["stones"].get("mg")), b.hollow)
        return json.loads(json.dumps(res, default=str))


class Hallmark(BaseModel):
    huid: str = Field(min_length=6, max_length=6)
    ppt: int = Field(ge=375, le=999)


@app.post("/api/jobs/{job_id}/hallmark")
def do_hallmark(job_id: str, b: Hallmark, c: Ctx = Depends(ctx)):
    with _locked(c.w):
        j = _job_for(c, job_id)
        if c.party != j["jeweller"]:
            raise HTTPException(403, "the jeweller records the hallmark")
        c.s.hallmark(job_id, b.huid.upper(), b.ppt, c.party)
        return {"ok": True}


class Dispute(BaseModel):
    statement: str = Field(min_length=5, max_length=500)


@app.post("/api/jobs/{job_id}/dispute")
def dispute(job_id: str, b: Dispute, c: Ctx = Depends(ctx)):
    with _locked(c.w):
        _job_for(c, job_id)
        c.s.raise_dispute(job_id, c.party, b.statement)
        n = None
        j = c.s.jobs[job_id]
        if j.get("return_entry"):
            h = c.s.hisaab(job_id)
            if h["job_balance_ug"] > 0:
                n = open_negotiation(c.s, c.w.agents().gw, job_id, "over_allowance", c.today)
        return {"ok": True, "negotiation": n["id"] if n else None}


class Resolve(BaseModel):
    outcome: str = Field(min_length=3, max_length=300)
    pin: str


@app.post("/api/jobs/{job_id}/resolve")
def resolve(job_id: str, b: Resolve, c: Ctx = Depends(ctx)):
    _check_sign_pin(c, b.pin)
    with _locked(c.w):
        j = _job_for(c, job_id)
        e = c.s.resolve_dispute(job_id, b.outcome, c.party, [j["jeweller"], j["karigar"]])
        c.s.sign(e.id, c.party)
        return {"entry": e.id}


@app.get("/api/jobs/{job_id}/challan", response_class=PlainTextResponse)
def challan(job_id: str, c: Ctx = Depends(ctx)):
    with _locked(c.w):
        j = _job_for(c, job_id)
        if not j.get("issue_entry"):
            raise HTTPException(400, "no issue yet")
        ie = c.s.ledger.by_id[j["issue_entry"]]
        row = {"challan": ie.payload["challan"], "date": ie.ts, "gross_mg": ie.payload["gross_mg"],
               "ppt": ie.payload["ppt"], "description": f"Gold {ie.payload['ppt']} for job work ({j['design']})",
               "value_paise": int(ie.payload["fine_ug"] * ie.payload.get("rate_paise_per_g", c.s.rate_paise_per_g) / 1e6),
               "job": job_id, "entry": ie.id}
        meta = c.s.ledger.parties[j["jeweller"]]["meta"]
        txt = gst.challan_text(row, c.s.name(j["jeweller"]), c.s.name(j["karigar"]))
        if meta.get("gstin"):
            txt = f"GSTIN: {meta['gstin']}\n" + txt
        return txt


# ---------------------------------------------------------------- negotiations
@app.get("/api/negotiations")
def negotiations(c: Ctx = Depends(ctx)):
    with _locked(c.w):
        rows = []
        for n in c.s.negotiations.values():
            if c.party in (n["jeweller"], n["karigar"]):
                j = c.s.jobs.get(n["job_id"], {})
                rows.append({**n, "design": j.get("design"), "due": j.get("due"),
                             "jeweller_name": c.s.name(n["jeweller"]), "karigar_name": c.s.name(n["karigar"]),
                             "my_choice": n.get("choices", {}).get(c.party),
                             "other_chose": any(p != c.party for p in n.get("choices", {}))})
        rows.sort(key=lambda n: (n["state"] != "awaiting_choices", n["opened"]), reverse=False)
        return {"negotiations": json.loads(json.dumps(rows, default=str))}


class Choose(BaseModel):
    option: str


@app.post("/api/negotiations/{nid}/choose")
def choose(nid: str, b: Choose, c: Ctx = Depends(ctx)):
    with _locked(c.w):
        n = c.s.negotiations.get(nid)
        if not n or c.party not in (n["jeweller"], n["karigar"]):
            raise HTTPException(404, "no such negotiation")
        if b.option not in {o["id"] for o in n["options"]} | {"none"}:
            raise HTTPException(400, "pick one of the options shown")
        c.s.record_choice(nid, c.party, b.option)
        n = c.s.negotiations[nid]
        return {"state": n["state"], "agreed_option": n.get("agreed_option")}


class Negotiate(BaseModel):
    trigger: str


@app.post("/api/jobs/{job_id}/negotiate")
def negotiate(job_id: str, b: Negotiate, c: Ctx = Depends(ctx)):
    with _locked(c.w):
        _job_for(c, job_id)
        if b.trigger not in ("deadline_risk", "over_allowance"):
            raise HTTPException(400, "unknown trigger")
        n = open_negotiation(c.s, c.w.agents().gw, job_id, b.trigger, c.today)
        return {"negotiation": n["id"], "options": len(n["options"])}


# ====================================================================== khata, shop, capacity, credit, record
@app.get("/api/khata")
def khata(c: Ctx = Depends(ctx)):
    with _locked(c.w):
        if c.role != "karigar":
            raise HTTPException(403, "Mera Khata is the karigar's own book")
        a = c.s.karigar_accounts(c.party)
        sim = c.s.capacity(c.party, c.today)
        rec = c.s.record(c.party, c.today)
        fl = c.s.fairloss.karigar_summary(c.party)
        return json.loads(json.dumps({"accounts": a, "capacity": sim, "busy": cap.busy_level(sim), "record": rec,
                                      "fairloss": fl, "credit": c.s.credit(c.party, None, c.today)}, default=str))


@app.get("/api/shop")
def shop(c: Ctx = Depends(ctx)):
    with _locked(c.w):
        if c.role != "jeweller":
            raise HTTPException(403, "shop view is for jewellers")
        s = c.s.shop(c.party, c.today)
        s["scale_alerts"] = [x for x in c.s.kaanta.status() if x["owner"] == c.party and x["alert"]]
        s["gst_alerts"] = [r for r in c.s.gst_register(c.party, c.today) if r.get("alert")]
        s["rate"] = {"rupees_per_g_fine": c.s.rate_paise_per_g / 100, "source": c.s.rate_source}
        return json.loads(json.dumps(s, default=str))


@app.get("/api/karigar/{kid}")
def karigar_card(kid: str, c: Ctx = Depends(ctx)):
    """What a jeweller may see about a karigar: own history, busy level, and the full record only if shared."""
    with _locked(c.w):
        if c.role != "jeweller":
            raise HTTPException(403, "for jewellers")
        if not any(j["jeweller"] == c.party and j["karigar"] == kid for j in c.s.jobs.values()) \
                and kid not in c.w.acc.contacts(c.party):
            raise HTTPException(403, "not your karigar")
        shared = c.s.has_consent(kid, c.party, "record", c.today.isoformat())
        cr = c.s.credit(kid, c.party, c.today, full_record=shared)
        sim = c.s.capacity(kid, c.today)
        fl = c.s.fairloss.karigar_summary(kid)
        # FairLoss shown only for this shop's jobs: the band is per category, the flag is a pattern
        return json.loads(json.dumps({"credit": cr, "busy": cap.busy_level(sim), "record_shared": shared,
                                      "fairloss": {k: v for k, v in fl.items() if k != "history"},
                                      "jobs": [c.s.job_summary(j) for j in c.s.jobs.values()
                                               if j["jeweller"] == c.party and j["karigar"] == kid][-50:]},
                                     default=str))


class WhatIf(BaseModel):
    karigar: str
    category: str
    occasion: str


@app.post("/api/capacity/whatif")
def whatif(b: WhatIf, c: Ctx = Depends(ctx)):
    """Before offering a job: would it fit? Returns only a coarse answer to the jeweller."""
    with _locked(c.w):
        due = cap.backward_due(date.fromisoformat(b.occasion))
        tmpl = cap.STEP_TEMPLATES.get(b.category, cap.STEP_TEMPLATES["plain"])
        sim = c.s.capacity(b.karigar, c.today, {"id": "NEW", "jeweller": c.party, "due": due, "remaining": tmpl,
                                                "design": "new"})
        r = next(x for x in sim["jobs"] if x["id"] == "NEW")
        out = {"due": due.isoformat(), "chance_of_missing": r["p_miss"], "busy": cap.busy_level(sim)}
        if c.party == b.karigar:
            out["detail"] = sim
        return json.loads(json.dumps(out, default=str))


@app.get("/api/credit")
def credit(c: Ctx = Depends(ctx)):
    with _locked(c.w):
        if c.role != "karigar":
            raise HTTPException(403, "for karigars")
        return json.loads(json.dumps(c.s.credit(c.party, None, c.today), default=str))


class Consent(BaseModel):
    to: str
    scope: list[str] = ["record"]
    days: int = Field(default=30, ge=1, le=365)


@app.post("/api/consent")
def consent(b: Consent, c: Ctx = Depends(ctx)):
    with _locked(c.w):
        if c.role != "karigar":
            raise HTTPException(403, "only the karigar shares their own record")
        c.s.grant_consent(c.party, b.to, b.scope, b.days)
        return {"ok": True}


class Passport(BaseModel):
    claims: list[str]
    days: int = Field(default=30, ge=1, le=180)


@app.post("/api/passport")
def passport(b: Passport, request: Request, c: Ctx = Depends(ctx)):
    with _locked(c.w):
        if c.role != "karigar":
            raise HTTPException(403, "for karigars")
        p = c.s.passport(c.party, b.claims, b.days, c.today)
        base = str(request.base_url).rstrip("/")
        p["verify_url"] = f"{base}/#/verify/{c.w.name}/{p['token']}"
        return json.loads(json.dumps(p, default=str))


@app.get("/api/verify/{world}/{token}")
def verify(world: str, token: str):
    w = DEMO if world == "demo" else LIVE
    with _locked(w):
        return w.s.verify_passport(token, w.today())


# ====================================================================== dust lots and refiner
class NewLot(BaseModel):
    jobs: list[str]
    gross_mg: int = Field(gt=0)
    refiner: str


@app.get("/api/lots")
def lots(c: Ctx = Depends(ctx)):
    with _locked(c.w):
        rows = []
        for lot in c.s.lots.values():
            js = {e["jeweller"] for e in lot["estimates"]}
            if c.party in (lot["karigar"], lot["refiner"]) or c.party in js:
                rows.append({**lot, "karigar_name": c.s.name(lot["karigar"]), "refiner_name": c.s.name(lot["refiner"])})
        eligible = []
        if c.role == "karigar":
            in_lot = {jid for lot in c.s.lots.values() for jid in lot["jobs"]}
            for j in c.s.jobs.values():
                if j["karigar"] == c.party and j.get("settle_entry") and j["job_id"] not in in_lot:
                    e = c.s.ledger.by_id[j["settle_entry"]]
                    if e.locked and e.payload.get("dust_ug", 0) > 0:
                        eligible.append({"job_id": j["job_id"], "design": j["design"],
                                         "jeweller": c.s.name(j["jeweller"]), "dust_g": g(e.payload["dust_ug"])})
        return json.loads(json.dumps({"lots": rows[-50:], "eligible_jobs": eligible}, default=str))


@app.post("/api/lots")
def new_lot(b: NewLot, c: Ctx = Depends(ctx)):
    with _locked(c.w):
        if c.role != "karigar":
            raise HTTPException(403, "the karigar sends the dust (lal) to the refiner")
        for jid in b.jobs:
            if c.s.jobs.get(jid, {}).get("karigar") != c.party:
                raise HTTPException(403, "only your own jobs")
        e = c.s.create_lot(c.party, b.jobs, b.gross_mg, b.refiner, c.party)
        return {"lot_id": e.payload["lot_id"]}


class Assay(BaseModel):
    recovered_g_fine: float = Field(ge=0)
    charges_rs: float = Field(ge=0)


@app.post("/api/lots/{lot_id}/assay")
def assay(lot_id: str, b: Assay, c: Ctx = Depends(ctx)):
    with _locked(c.w):
        lot = c.s.lots.get(lot_id)
        if not lot or lot["refiner"] != c.party:
            raise HTTPException(403, "only the refiner enters the assay")
        c.s.assay(lot_id, int(round(b.recovered_g_fine * 1e6)), int(round(b.charges_rs * 100)), c.party)
        return c.s.lots[lot_id]["allocation"]


@app.post("/api/lots/{lot_id}/allocate")
def allocate(lot_id: str, b: Signed, c: Ctx = Depends(ctx)):
    _check_sign_pin(c, b.pin)
    with _locked(c.w):
        lot = c.s.lots.get(lot_id)
        if not lot or c.party != lot["karigar"]:
            raise HTTPException(403, "the karigar proposes the allocation")
        e = c.s.allocate_lot(lot_id, c.party)
        c.s.sign(e.id, c.party)
        return {"entry": e.id}


# ====================================================================== GST
@app.get("/api/gst/register")
def gst_register(c: Ctx = Depends(ctx)):
    with _locked(c.w):
        if c.role != "jeweller":
            raise HTTPException(403, "for jewellers")
        rows = c.s.gst_register(c.party, c.today)
        return json.loads(json.dumps({"rows": rows[-300:], "total": len(rows),
                                      "note": "Section 143 CGST Act: inputs sent for job work must come back within "
                                              "one year. Job-work services on gold (Chapter 71, other than "
                                              "diamonds) are taxed at 5% (2.5% CGST + 2.5% SGST) from 22 Sept 2025."},
                                     default=str))


@app.get("/api/gst/itc04.csv")
def itc04(c: Ctx = Depends(ctx)):
    with _locked(c.w):
        if c.role != "jeweller":
            raise HTTPException(403, "for jewellers")
        rows = c.s.gst_register(c.party, c.today)
        csv = gst.itc04_csv(rows, c.p["meta"].get("gstin", ""))
        return Response(csv, media_type="text/csv",
                        headers={"Content-Disposition": f"attachment; filename=itc04-{c.today.isoformat()}.csv"})


# ====================================================================== ledger
@app.get("/api/ledger/verify")
def ledger_verify(c: Ctx = Depends(ctx)):
    with _locked(c.w):
        r = c.s.ledger.verify_chain()
        r["head"] = c.s.ledger.head()
        r["entries"] = len(c.s.ledger.entries)
        return r


@app.get("/api/ledger/mine")
def ledger_mine(c: Ctx = Depends(ctx), limit: int = 100):
    with _locked(c.w):
        out = []
        for e in reversed(c.s.ledger.entries):
            if e.actor == c.party or c.party in e.required:
                out.append({"seq": e.seq, "id": e.id, "ts": e.ts, "type": e.type, "status": e.status,
                            "job": e.payload.get("job_id"), "summary": _entry_summary(c.s, e), "hash": e.hash[:16]})
                if len(out) >= min(limit, 500):
                    break
        return {"entries": out}


@app.get("/api/receipt/{entry_id}")
def receipt(entry_id: str, c: Ctx = Depends(ctx)):
    with _locked(c.w):
        e = c.s.ledger.by_id.get(entry_id)
        if not e or (c.party not in e.required and e.actor != c.party):
            raise HTTPException(404, "no such receipt")
        r = c.s.ledger.receipt(entry_id)
        r["summary"] = _entry_summary(c.s, e)
        return json.loads(json.dumps(r, default=str))


# ====================================================================== agents
class Chat(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    history: list[dict] = []
    job_id: str | None = None


@app.post("/api/agents/{agent}/chat")
def chat(agent: str, b: Chat, c: Ctx = Depends(ctx)):
    with _locked(c.w):
        if agent == "saathi" and c.role != "karigar":
            raise HTTPException(403, "Saathi works only for karigars")
        if agent == "munim" and c.role != "jeweller":
            raise HTTPException(403, "Munim works only for jewellers")
        if agent == "panch":
            if not b.job_id:
                raise HTTPException(400, "Panch works on one job; give job_id")
            _job_for(c, b.job_id)
            principal = b.job_id
        elif agent in ("saathi", "munim"):
            principal = c.party
        else:
            raise HTTPException(404, "unknown agent")
        hist = [{"role": h["role"], "content": str(h["content"])[:2000]} for h in b.history[-10:]
                if h.get("role") in ("user", "assistant")]
        return json.loads(json.dumps(c.w.agents().chat(agent, principal, b.message, hist), default=str))


@app.get("/api/agents/inbox")
def inbox(c: Ctx = Depends(ctx)):
    """Run one pass of the agents and return what they want to tell me. Agents propose; they never sign."""
    with _locked(c.w):
        acts = c.w.agents().tick()
        mine = []
        my_jobs = {j["job_id"] for j in c.s.jobs.values() if c.party in (j["jeweller"], j["karigar"])}
        for a in acts:
            if a.get("to") == c.party or (a["kind"] == "negotiation" and a.get("job") in my_jobs):
                if a["kind"] == "pattern" and c.role == "jeweller":
                    if not any(j["jeweller"] == c.party and j["karigar"] == a["to"] for j in c.s.jobs.values()):
                        continue
                mine.append(a)
            elif a["kind"] == "pattern" and c.role == "jeweller" and any(
                    j["jeweller"] == c.party and j["karigar"] == a.get("to") for j in c.s.jobs.values()):
                mine.append(a)
        return {"messages": mine}


@app.get("/api/agents/redteam")
def redteam(c: Ctx = Depends(ctx)):
    with _locked(c.w):
        if c.w.name != "demo":
            raise HTTPException(400, "the red-team suite runs on the demo world")
        return {"results": red_team(c.s, c.w.agents().gw, c.today)}


# ====================================================================== perception
@app.post("/api/speech")
async def speech(file: UploadFile = File(...), lang: str = Form("hi"), c: Ctx = Depends(ctx)):
    if not adapters.speech_available():
        raise HTTPException(503, "speech service not configured; type the weight instead")
    data = await file.read()
    if len(data) > 5_000_000:
        raise HTTPException(413, "audio too long")
    r = adapters.transcribe(data, file.filename or "audio.webm", lang)
    if r.get("transcript"):
        p = _parse(r["transcript"])
        r["parsed"] = p
        if p.get("ok"):
            r["readback"] = readback(p["mg"], p.get("ppt"), c.p["lang"])
    return r


@app.post("/api/scale-photo")
async def scale_photo(file: UploadFile = File(...), c: Ctx = Depends(ctx)):
    if not adapters.vision_available():
        raise HTTPException(503, "photo reading not configured; type the weight instead")
    data = await file.read()
    if len(data) > 8_000_000:
        raise HTTPException(413, "photo too large")
    r = adapters.read_scale_photo(data, file.content_type or "image/jpeg")
    r["mg"] = r.get("value_mg")
    if r.get("mg"):
        r["readback"] = readback(r["mg"], None, c.p["lang"])
    return r


# ====================================================================== metrics, health, static
@app.get("/api/metrics")
def metrics():
    m = DEMO.meta.get("metrics") if DEMO.s else None
    if not m:
        raise HTTPException(404, "metrics are computed when the demo world is built")
    return m


@app.get("/api/health")
def health():
    return {"ok": True, "live_entries": len(LIVE.s.ledger.entries) if LIVE.s else 0,
            "demo": DEMO.s is not None}


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(WEB / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/sw.js")
def sw():
    return FileResponse(WEB / "sw.js", media_type="application/javascript")


@app.get("/")
def index():
    return FileResponse(WEB / "index.html")


if WEB.exists():
    app.mount("/static", StaticFiles(directory=WEB), name="static")
