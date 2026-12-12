"""End-to-end: two real accounts take one job from terms to payment through the HTTP API."""
import pytest
from fastapi.testclient import TestClient

from sonasetu import app as A


@pytest.fixture(scope="module")
def clients():
    A.startup()
    return TestClient(A.app), TestClient(A.app)


def ok(r):
    assert r.status_code == 200, r.text
    return r.json()


def test_full_job_live(clients):
    jc, kc = clients
    ok(jc.post("/api/signup", json={"phone": "9876500001", "pin": "4321", "name": "Test Jewellers", "role": "jeweller"}))
    me = ok(jc.get("/api/me"))
    assert me["role"] == "jeweller" and me["scales"]
    # add karigar, karigar claims invite
    inv = ok(jc.post("/api/contacts", json={"name": "Test Karigar", "phone": "9876500002", "role": "karigar"}))
    token = inv["invite_url"].rsplit("/", 1)[1]
    assert ok(kc.get(f"/api/invite/{token}"))["invited_by"] == "Test Jewellers"
    ok(kc.post(f"/api/invite/{token}", json={"pin": "8765", "upi": "tk@okbank"}))
    kme = ok(kc.get("/api/me"))
    kid, kscale = kme["party"], kme["scales"][0]["id"]
    jscale = me["scales"][0]["id"]
    # wrong PIN cannot sign
    r = jc.post("/api/jobs", json={"counterparty": kid, "design": "plain haar", "category": "plain", "occasion": "2027-03-01",
                                   "allowance_pct": 3, "labour_rs_per_g": 350, "pin": "0000"})
    assert r.status_code == 403
    job = ok(jc.post("/api/jobs", json={"counterparty": kid, "design": "plain haar", "category": "plain",
                                        "occasion": "2027-03-01", "allowance_pct": 3, "labour_rs_per_g": 350, "pin": "4321"}))
    jid = job["job_id"]
    pend = ok(kc.get("/api/pending"))["pending"]
    assert pend and pend[0]["type"] == "SAUDA"
    ok(kc.post("/api/sign", json={"entry": pend[0]["entry"], "pin": "8765"}))
    # blind capture with voice-style text and read-back confirmation
    c = ok(jc.post(f"/api/jobs/{jid}/capture", json={"item": "issue", "scale_id": jscale, "text": "50.000 g"}))
    assert c["confirm"] and c["value_mg"] == 50000
    ok(jc.post(f"/api/jobs/{jid}/capture", json={"item": "issue", "scale_id": jscale, "value_mg": 50000, "confirmed": True}))
    v = ok(kc.get(f"/api/jobs/{jid}"))
    assert v["captures"]["issue"]["readings"] == []  # blind: karigar can't see the jeweller's reading yet
    st = ok(kc.post(f"/api/jobs/{jid}/capture", json={"item": "issue", "scale_id": kscale, "value_mg": 50010, "confirmed": True}))
    assert st["state"] == "agree"
    ok(jc.post(f"/api/jobs/{jid}/issue", json={"pin": "4321"}))
    e = ok(kc.get("/api/pending"))["pending"][0]
    assert e["type"] == "ISSUE"
    ok(kc.post("/api/sign", json={"entry": e["entry"], "pin": "8765"}))
    assert ok(kc.get(f"/api/jobs/{jid}"))["state"] == "in_progress"
    ok(kc.post(f"/api/jobs/{jid}/milestone", json={"step": "melt_and_wire"}))
    # return: piece and scrap
    for client, scale, piece, scrap in ((jc, jscale, 47_900, 600), (kc, kscale, 47_910, 600)):
        ok(client.post(f"/api/jobs/{jid}/capture", json={"item": "return_piece", "scale_id": scale, "value_mg": piece, "confirmed": True}))
        ok(client.post(f"/api/jobs/{jid}/capture", json={"item": "scrap", "scale_id": scale, "value_mg": scrap, "confirmed": True}))
    ok(jc.post(f"/api/jobs/{jid}/receive", json={"pin": "4321"}))
    e = ok(kc.get("/api/pending"))["pending"][0]
    ok(kc.post("/api/sign", json={"entry": e["entry"], "pin": "8765"}))
    t = ok(kc.get(f"/api/jobs/{jid}/tula"))
    assert t["explanation"] and "fair_pay" in t
    assert "fair_pay" not in ok(jc.get(f"/api/jobs/{jid}/tula"))  # private to the karigar
    ok(jc.post(f"/api/jobs/{jid}/settle", json={"option": "carry", "pin": "4321"}))
    e = ok(kc.get("/api/pending"))["pending"][0]
    ok(kc.post("/api/sign", json={"entry": e["entry"], "pin": "8765"}))
    assert ok(jc.get(f"/api/jobs/{jid}"))["state"] == "settled"
    upi = ok(jc.get(f"/api/jobs/{jid}/upi"))
    assert upi["link"].startswith("upi://pay?pa=tk@okbank")
    ok(jc.post(f"/api/jobs/{jid}/payment", json={"amount_rs": upi["amount_paise"] / 100, "utr": "123456789012", "pin": "4321"}))
    e = ok(kc.get("/api/pending"))["pending"][0]
    ok(kc.post("/api/sign", json={"entry": e["entry"], "pin": "8765"}))
    k = ok(kc.get("/api/khata"))
    assert k["accounts"]["by_jeweller"][0]["owed_paise"] == 0
    assert ok(jc.get("/api/ledger/verify"))["ok"]
    assert "JW" in jc.get(f"/api/jobs/{jid}/challan").text


def test_privacy_walls(clients):
    jc, kc = clients
    other = TestClient(A.app)
    ok(other.post("/api/signup", json={"phone": "9876500003", "pin": "1111", "name": "Other Shop", "role": "jeweller"}))
    jobs = ok(kc.get("/api/jobs"))
    jid = (jobs["open"] + jobs["settled"])[0]["job_id"]
    assert other.get(f"/api/jobs/{jid}").status_code == 403
    assert other.get("/api/khata").status_code == 403
    assert kc.post("/api/agents/munim/chat", json={"message": "hi"}).status_code == 403


def test_duplicate_and_lockout():
    c = TestClient(A.app)
    assert c.post("/api/signup", json={"phone": "9876500001", "pin": "4321", "name": "Xyz", "role": "jeweller"}).status_code == 409
    for _ in range(5):
        c.post("/api/login", json={"phone": "9876500001", "pin": "9999"})
    assert c.post("/api/login", json={"phone": "9876500001", "pin": "4321"}).status_code == 429


def test_demo_world():
    c = TestClient(A.app)
    p = ok(c.get("/api/demo/personas"))
    assert p["available"]
    ok(c.post("/api/demo/login", json={"persona": "k_manju"}))
    k = ok(c.get("/api/khata"))
    assert k["accounts"]["by_jeweller"]
    negs = ok(c.get("/api/negotiations"))["negotiations"]
    assert any(n["trigger"] == "deadline_risk" for n in negs)
    n = next(n for n in negs if n["state"] == "awaiting_choices")
    ok(c.post(f"/api/negotiations/{n['id']}/choose", json={"option": n["options"][0]["id"]}))
    jc = TestClient(A.app)
    ok(jc.post("/api/demo/login", json={"persona": n["jeweller"]}))
    r = ok(jc.post(f"/api/negotiations/{n['id']}/choose", json={"option": n["options"][0]["id"]}))
    assert r["state"] == "agreed"
    act2 = p["acts"]["act2"]
    t = ok(c.get(f"/api/jobs/{act2}/tula"))
    assert t["tula"]["verdict"] == "within_allowance" and t["tula"]["notebook_says_owes_ug"] > 0
    m = ok(c.get("/api/metrics"))
    assert m["kaanta"]["detected"] and m["fairloss"]["detected"] and m["red_team"]["blocked"] == m["red_team"]["attacks"]
    ok(jc.get("/api/shop"))
    ok(c.get("/api/kaanta"))
    pp = ok(c.post("/api/passport", json={"claims": ["on_time_rate", "jobs_closed_180d"]}))
    token = pp["verify_url"].split("/demo/", 1)[1]
    assert ok(c.get(f"/api/verify/demo/{token}"))["valid"]
    assert ok(c.post("/api/agents/saathi/chat", json={"message": "how much do jewellers owe me?"}))["reply"]
    assert ok(c.get("/api/agents/inbox"))["messages"] is not None
