"""Market simulator with seeded faults and known ground truth.

Builds six months of job-work between 3 jewellers and 10 karigars by calling the
real service (every entry is signed and hash-chained), and records the truth it
planted so every metric can be measured honestly:

  - Ravi Jewellers' counter scale drifts to about +18 mg from day 150
  - Bapi's own workshop scale reads about -12 mg throughout
  - Tapas starts keeping about 0.9% extra of issued gold from day 100
  - Raju's work from day 60 often comes back at 905 instead of 916 (solder dilution)
  - 3% of typed readings carry a typing error, caught (or not) at the counter
  - Oct to Dec is wedding season: twice the orders

All names are fictional.
"""
from __future__ import annotations

import json
import math
import random
from datetime import date, datetime, timedelta

from ..kernel.capacity import STEP_TEMPLATES
from ..kernel.fairloss import DUST_FRACTION, SEED_PRIOR
from ..service import SonaSetu

START = date(2026, 6, 15)
DAYS = 180
TODAY = START + timedelta(days=DAYS)  # 2026-12-12

JEWELLERS = [("j_ravi", "Ravi Jewellers", "kn"), ("j_lakshmi", "Lakshmi Gold House", "en"),
             ("j_balaji", "Sri Balaji Jewels", "hi")]
KARIGARS = [("k_manju", "Manjunath", "kn", 0.95), ("k_bapi", "Bapi Das", "hi", 1.0), ("k_salma", "Salma Begum", "hi", 0.9),
            ("k_subhash", "Subhash Pal", "hi", 1.05), ("k_anita", "Anita Shetty", "kn", 0.85),
            ("k_raju", "Raju Achari", "kn", 1.0), ("k_gopal", "Gopal Karmakar", "hi", 1.1),
            ("k_tapas", "Tapas Mondal", "hi", 1.0), ("k_imran", "Imran Shaikh", "hi", 0.95), ("k_lata", "Lata Naik", "kn", 1.0)]
SUBS = [("s_noor", "Noor (stone setter)"), ("s_dev", "Dev (polisher)")]
REFINER = ("r_shakti", "Shakti Refiners")
ALLOW_BP = {"plain": 300, "chain": 250, "cast": 280, "studded": 350, "antique": 400}
LABOUR = {"plain": 1500, "chain": 1100, "cast": 1200, "studded": 2600, "antique": 2800}
DESIGNS = {"plain": ["bangle pair", "plain ring", "kada"], "chain": ["rope chain", "box chain"],
           "cast": ["cast pendant", "cast ring"], "studded": ["kundan necklace", "stone earrings", "studded ring"],
           "antique": ["temple necklace", "antique jhumka"]}


def ts_of(d: date, hour: int = 11, minute: int = 0) -> str:
    return datetime(d.year, d.month, d.day, hour, minute).isoformat() + "+05:30"


class Truth:
    def __init__(self):
        self.scale_bias = {}
        self.events = []
        self.typos = []
        self.dilution_jobs = []
        self.leak_start = None
        self.drift_onset = None

    def to_dict(self):
        return {"events": self.events, "typos": self.typos, "dilution_jobs": self.dilution_jobs,
                "leak_start": self.leak_start, "drift_onset": self.drift_onset}


def bias_on(scale: str, day: int) -> float:
    if scale == "S-ravi-counter":
        if day < 150:
            return 1.0
        return 1.0 + min(17.0, (day - 150) * 1.7)
    if scale == "S-bapi-own":
        return -12.0
    return {"S-lakshmi-counter": -2.0, "S-balaji-counter": 2.5}.get(scale, 0.0)


def build(db_path: str = ":memory:", seed: int = 11, light: bool = False) -> tuple[SonaSetu, Truth]:
    rng = random.Random(seed)
    s = SonaSetu(db_path)
    truth = Truth()
    truth.drift_onset = (START + timedelta(days=150)).isoformat()
    truth.leak_start = (START + timedelta(days=100)).isoformat()
    t0 = ts_of(START, 9)
    for pid, name, lang in JEWELLERS:
        s.add_party(pid, "jeweller", name, lang, phone=f"9{rng.randint(100000000, 999999999)}",
                    city="Bengaluru", gstin=f"29ABCDE{rng.randint(1000, 9999)}F1Z{rng.randint(1, 9)}")
    for pid, name, lang, _ in KARIGARS:
        s.add_party(pid, "karigar", name, lang, phone=f"9{rng.randint(100000000, 999999999)}",
                    upi=f"{pid[2:]}@okbank")
    for pid, name in SUBS:
        s.add_party(pid, "subkarigar", name, "hi")
    s.add_party(REFINER[0], "refiner", REFINER[1], "en")
    s.set_rate(1_310_000, "Demo bullion rate, Rs 13,100 per g fine", "j_ravi", ts=t0)
    for pid, name, _ in JEWELLERS:
        short = pid[2:]
        s.register_scale(f"S-{short}-counter", pid, 1, f"{name} counter scale", ts=t0)
    for pid, name, _, _ in KARIGARS:
        short = pid[2:]
        res = 1 if pid in ("k_manju", "k_anita", "k_lata") else 10
        s.register_scale(f"S-{short}-own", pid, res, f"{name}'s scale", repeat_sd_mg=1.0 if res == 1 else 2.0, ts=t0)

    def read(scale, true_mg, day, typo_ok=True):
        sc = s.kaanta.scales[scale]
        v = true_mg + bias_on(scale, day) + rng.gauss(0, sc.repeat_sd_mg)
        v = int(round(v / sc.resolution_mg) * sc.resolution_mg)
        typo = None
        if typo_ok and rng.random() < 0.03:
            typo = rng.choice([1, -1]) * rng.choice([100, 200, 500, 900, 1000])
            v += typo
        return v, typo

    # which jewellers each karigar works for
    links = {}
    for i, (k, *_r) in enumerate(KARIGARS):
        js = [JEWELLERS[i % 3][0], JEWELLERS[(i + 1) % 3][0]]
        if i % 3 == 0:
            js.append(JEWELLERS[(i + 2) % 3][0])
        links[k] = js
    links["k_manju"] = ["j_ravi", "j_lakshmi", "j_balaji"]
    skill = {k: sk for k, _, _, sk in KARIGARS}
    open_jobs: list[dict] = []
    settled_for_lot: dict[str, list] = {k: [] for k, *_ in KARIGARS}

    for day in range(DAYS):
        d = START + timedelta(days=day)
        season = 2.0 if d.month in (10, 11, 12) else 1.0
        # daily check weight on counter scales
        for pid, _, _ in JEWELLERS:
            if rng.random() < 0.8:
                sc = f"S-{pid[2:]}-counter"
                v, _ = read(sc, 50_000, day, typo_ok=False)
                s.check_weight(sc, 50_000, v, pid, ts=ts_of(d, 9, 30))
        if d.weekday() == 6:
            pass
        # new jobs
        for k, kname, _, _ in KARIGARS:
            if d.weekday() == 6:
                continue
            if rng.random() < 0.22 * season * (0.5 if light else 1):
                J = rng.choice(links[k])
                cat = rng.choices(list(SEED_PRIOR), weights=[30, 20, 15, 25, 10])[0]
                occasion = d + timedelta(days=rng.randint(14, 30))
                W = rng.randint(8_000, 90_000) if cat != "chain" else rng.randint(15_000, 60_000)
                stones = {"count": rng.randint(4, 40), "mg": rng.randint(1_500, 7_000)} if cat == "studded" else {"count": 0, "mg": 0}
                e = s.propose_job(J, k, rng.choice(DESIGNS[cat]), cat, occasion.isoformat(), ALLOW_BP[cat], LABOUR[cat],
                                  916, "jeweller" if rng.random() < 0.7 else "karigar", stones,
                                  customer=f"Customer {rng.randint(100, 999)}", ts=ts_of(d, 10))
                jid = e.payload["job_id"]
                s.sign(e.id, J, ts=ts_of(d, 10, 1))
                s.sign(e.id, k, ts=ts_of(d, 10, 2))
                # Do-Kaanta capture; typos are caught by the mismatch and re-weighed
                ctr, own = f"S-{J[2:]}-counter", f"S-{k[2:]}-own"
                for attempt in range(3):
                    vj, tj = read(ctr, W, day)
                    vk, tk = read(own, W, day)
                    s.capture(jid, "issue", J, ctr, vj, "photo", ts=ts_of(d, 10, 5 + attempt * 3))
                    st = s.capture(jid, "issue", k, own, vk, "voice", ts=ts_of(d, 10, 6 + attempt * 3))
                    for t, who in ((tj, J), (tk, k)):
                        if t:
                            truth.typos.append({"job": jid, "item": "issue", "party": who, "error_mg": t,
                                                "caught": st["state"] == "mismatch"})
                    if st["state"] == "agree":
                        break
                if st["state"] != "agree":
                    continue
                ie = s.issue(jid, J, ts=ts_of(d, 10, 20), sign_now=[J, k])
                if rng.random() < 0.7:
                    vw, _ = read(own, W, day, typo_ok=False)
                    s.capture(jid, "workshop_issue", k, own, vw, "voice", ts=ts_of(d, 18))
                pace = skill[k] * rng.uniform(0.85, 1.25)
                load = sum(1 for o in open_jobs if o["k"] == k)
                hours = sum(h for _, h in STEP_TEMPLATES[cat])
                dur = max(2, int(round(hours * pace / 10 * (1 + 0.35 * load) * rng.uniform(0.8, 1.3))))
                open_jobs.append({"id": jid, "k": k, "J": J, "cat": cat, "W": W, "stones": stones["mg"],
                                  "ret_day": day + dur, "issued_day": day, "pace": pace})
        # progress and returns
        still = []
        for o in open_jobs:
            if o["ret_day"] > day:
                if rng.random() < 0.3:
                    j = s.jobs[o["id"]]
                    done = {m["step"] for m in j["milestones"]}
                    nxt = [st for st, _ in STEP_TEMPLATES[o["cat"]] if st not in done]
                    frac = (day - o["issued_day"]) / max(1, o["ret_day"] - o["issued_day"])
                    target = int(frac * len(STEP_TEMPLATES[o["cat"]]))
                    for st in nxt[:max(0, target - len(done))]:
                        s.milestone(o["id"], st, o["k"], ts=ts_of(d, 17))
                still.append(o)
                continue
            _return_job(s, o, day, d, rng, truth, read, settled_for_lot)
        open_jobs = [o for o in still if o["id"] in s.jobs and s.jobs[o["id"]]["state"] == "in_progress"]
        # payments trickle in
        for j in list(s.jobs.values()):
            if j["state"] == "settled" and not j.get("paid_ts") and j.get("labour_paise", 0) > 0:
                lag = {"j_ravi": 1, "j_lakshmi": 12, "j_balaji": 4}[j["jeweller"]]
                if (d - date.fromisoformat(j["settled_ts"][:10])).days >= lag and rng.random() < 0.6:
                    pe = s.record_payment(j["job_id"], j["labour_paise"], f"UTR{rng.randint(10**11, 10**12)}",
                                          j["jeweller"], ts=ts_of(d, 15), sign_now=[j["jeweller"], j["karigar"]])
        # monthly dust lots
        if d.day == 28:
            for k, items in settled_for_lot.items():
                if not items:
                    continue
                jobs = [x["job"] for x in items]
                true_dust = sum(x["true_dust_ug"] for x in items)
                lot = s.create_lot(k, jobs, rng.randint(200_000, 900_000), REFINER[0], k, ts=ts_of(d, 16))
                lid = lot.payload["lot_id"]
                rec = int(true_dust * 0.98 * rng.gauss(1, 0.03))
                s.assay(lid, rec, rng.randint(150_000, 400_000), REFINER[0], ts=ts_of(d + timedelta(days=1), 12))
                signers = [k] + sorted({s.jobs[j]["jeweller"] for j in jobs})
                s.allocate_lot(lid, k, ts=ts_of(d + timedelta(days=1), 13), sign_now=signers)
                settled_for_lot[k] = []
    _seed_demo(s, rng, read)
    s.truth = truth
    return s, truth


def _return_job(s, o, day, d, rng, truth, read, settled_for_lot):
    jid, k, J, cat, W = o["id"], o["k"], o["J"], o["cat"], o["W"]
    I = W * 916
    m0, sd0 = SEED_PRIOR[cat]
    loss_frac = max(0.004, rng.gauss(m0 * (0.9 + 0.2 * (o["pace"] - 1)), sd0 * 0.7))
    if k == "k_tapas" and day >= 100:
        loss_frac += 0.009
    dust_frac = max(0.001, DUST_FRACTION[cat] * rng.gauss(1, 0.25))
    scrap_frac = rng.uniform(0.02, 0.07)
    ret_ppt = 916
    if k == "k_raju" and day >= 60 and rng.random() < 0.5:
        ret_ppt = 905
        truth.dilution_jobs.append(jid)
    L = int(I * loss_frac)
    D = int(I * dust_frac)
    S_mg = int(W * scrap_frac)
    S = S_mg * 916
    P = I - L - D - S
    piece_net_mg = int(P / ret_ppt)
    gross = piece_net_mg + o["stones"]
    # studded work passes through the stone setter and back
    if cat == "studded":
        s.handoff(jid, k, "s_noor", int(W * 0.9), "out", ts=ts_of(d - timedelta(days=2), 12), sign_now=[k, "s_noor"])
        s.handoff(jid, k, "s_noor", int(W * 0.9), "back", ts=ts_of(d - timedelta(days=1), 12), sign_now=[k, "s_noor"])
    ctr, own = f"S-{J[2:]}-counter", f"S-{k[2:]}-own"
    for item, true in (("return_piece", gross), ("scrap", S_mg)):
        for attempt in range(3):
            vj, tj = read(ctr, true, day)
            vk, tk = read(own, true, day)
            s.capture(jid, item, J, ctr, vj, "photo", ts=ts_of(d, 12, attempt * 3))
            st = s.capture(jid, item, k, own, vk, "voice", ts=ts_of(d, 12, 1 + attempt * 3))
            for t, who in ((tj, J), (tk, k)):
                if t:
                    truth.typos.append({"job": jid, "item": item, "party": who, "error_mg": t,
                                        "caught": st["state"] == "mismatch"})
            if st["state"] == "agree":
                break
    measured_ppt = ret_ppt if rng.random() < 0.6 else None
    huid = "".join(rng.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6)) if measured_ppt else None
    try:
        s.receive(jid, J, return_ppt=measured_ppt, ts=ts_of(d, 12, 30), sign_now=[J, k], huid=huid)
    except Exception:
        return
    if huid:
        s.hallmark(jid, huid, measured_ppt, J, ts=ts_of(d + timedelta(days=1), 11))
    h = s.hisaab(jid)
    opt = "carry"
    if h["job_balance_ug"] > 0 and rng.random() < 0.3:
        opt = "hold"
    s.settle(jid, opt, J, ts=ts_of(d, 13), sign_now=[J, k])
    truth.events.append({"job": jid, "karigar": k, "jeweller": J, "category": cat, "true_loss_frac": loss_frac,
                         "true_dust_ug": D, "ret_ppt": ret_ppt, "day": day,
                         "late": d.isoformat() > s.jobs[jid]["due"]})
    if s.jobs[jid]["dust_owner"] == "jeweller":
        settled_for_lot[k].append({"job": jid, "true_dust_ug": D})


def _seed_demo(s: SonaSetu, rng, read):
    """Open jobs for the three demo acts, all for Manjunath (k_manju)."""
    day = DAYS - 1
    d = START + timedelta(days=day)
    k = "k_manju"
    # Act 3: three jewellers' jobs due the same week
    acts = [("j_ravi", "studded", "kundan necklace", 6, 62_000, {"count": 24, "mg": 5_200}),
            ("j_lakshmi", "plain", "bangle pair", 7, 38_000, {"count": 0, "mg": 0}),
            ("j_balaji", "antique", "temple necklace", 8, 54_000, {"count": 0, "mg": 0})]
    for J, cat, design, occ_in, W, stones in acts:
        occ = TODAY + timedelta(days=occ_in)
        e = s.propose_job(J, k, design, cat, occ.isoformat(), ALLOW_BP[cat], LABOUR[cat], 916, "jeweller", stones,
                          customer="Wedding order", ts=ts_of(d - timedelta(days=6), 10))
        jid = e.payload["job_id"]
        s.sign(e.id, J, ts=ts_of(d - timedelta(days=6), 10, 1))
        s.sign(e.id, k, ts=ts_of(d - timedelta(days=6), 10, 2))
        ctr, own = f"S-{J[2:]}-counter", f"S-{k[2:]}-own"
        vj, _ = read(ctr, W, day - 6, typo_ok=False)
        vk, _ = read(own, W, day - 6, typo_ok=False)
        s.capture(jid, "issue", J, ctr, vj, "photo", ts=ts_of(d - timedelta(days=6), 10, 5))
        s.capture(jid, "issue", k, own, vk, "voice", ts=ts_of(d - timedelta(days=6), 10, 6))
        s.issue(jid, J, ts=ts_of(d - timedelta(days=6), 10, 10), sign_now=[J, k])
        steps = [st for st, _ in STEP_TEMPLATES[cat]]
        for st in steps[:1]:
            s.milestone(jid, st, k, ts=ts_of(d - timedelta(days=3), 17))
    # Act 2: a necklace returned to Ravi Jewellers today, weighed on the drifted counter scale
    J, cat, W = "j_ravi", "plain", 100_000
    e = s.propose_job(J, k, "plain haar (necklace)", cat, (TODAY + timedelta(days=12)).isoformat(), 300, 1500, 916,
                      "jeweller", None, customer="Wedding order", ts=ts_of(d - timedelta(days=12), 10))
    jid = e.payload["job_id"]
    s.sign(e.id, J, ts=ts_of(d - timedelta(days=12), 10, 1))
    s.sign(e.id, k, ts=ts_of(d - timedelta(days=12), 10, 2))
    ctr, own = "S-ravi-counter", "S-manju-own"
    vj, _ = read(ctr, W, day - 12, typo_ok=False)
    vk, _ = read(own, W, day - 12, typo_ok=False)
    s.capture(jid, "issue", J, ctr, vj, "photo", ts=ts_of(d - timedelta(days=12), 10, 5))
    s.capture(jid, "issue", k, own, vk, "voice", ts=ts_of(d - timedelta(days=12), 10, 6))
    s.issue(jid, J, ts=ts_of(d - timedelta(days=12), 10, 10), sign_now=[J, k])
    I = W * 916
    L, D, S_mg = int(I * 0.0245), int(I * 0.0075), 3_400
    P = I - L - D - S_mg * 916
    gross = P // 916
    for item, true in (("return_piece", gross), ("scrap", S_mg)):
        vj, _ = read(ctr, true, day, typo_ok=False)
        vk, _ = read(own, true, day, typo_ok=False)
        s.capture(jid, item, J, ctr, vj, "photo", ts=ts_of(d, 12))
        s.capture(jid, item, k, own, vk, "voice", ts=ts_of(d, 12, 1))
    s.receive(jid, J, return_ppt=None, ts=ts_of(d, 12, 30), sign_now=[J, k])
    s.demo_jobs = {"act2": jid}


def save_truth(truth: Truth, path: str):
    with open(path, "w") as f:
        json.dump(truth.to_dict(), f, indent=1)
