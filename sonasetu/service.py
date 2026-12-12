"""SonaSetu domain service.

Every view (jobs, balances, Kaanta biases, FairLoss bands, credit, GST register)
is rebuilt by replaying the signed ledger, so nothing exists outside the chain.

Accounts (metal, micrograms of fine gold; positive = debit):
  vault:J              jeweller J's own metal at the shop
  custody:K:J          J's metal currently with karigar K
  sub:S:K:J            J's metal passed by K to sub-karigar S (setter, polisher)
  finished:J           finished pieces received back
  scrap:J              scrap and katran received back
  dust_pending:K:J     J's gold expected in K's dust, awaiting the refiner
  allowance:J          wastage allowance J has paid as part of the karigar's wage
  metal:K:J            job balance: positive = K owes J metal, negative = J owes K
  held:K:J             excess held until the refiner's assay
  refiner_loss:J       difference between expected and recovered dust
Money (paise): owed:J>K (J owes K), labour:J, paid:J>K, advance:J>K, cash:K
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from nacl.encoding import HexEncoder
from nacl.signing import SigningKey, VerifyKey

from .kernel import capacity as cap
from .kernel import gst
from .kernel.fairloss import DUST_FRACTION, FairLoss
from .kernel.kaanta import KaantaNetwork, Scale
from .kernel.ledger import Ledger, LedgerError, canonical, now_iso
from .kernel.tula import Reading, allocate_dust, explain_job
from .kernel.units import KARAT_PPT, allowance_ug, fine_ug, ug_value_paise
from .kernel import water as water_mod


class FlowError(Exception):
    pass


def _d(ts: str) -> date:
    return date.fromisoformat(ts[:10])


class SonaSetu:
    def __init__(self, db_path: str = ":memory:", platform_seed: str | None = None):
        self.ledger = Ledger(db_path)
        seed = hashlib.sha256((platform_seed or "sonasetu-platform").encode()).digest()
        self.platform_key = SigningKey(seed)
        self.rebuild()

    # ================================================================ replay
    def rebuild(self):
        self.kaanta = KaantaNetwork()
        self.fairloss = FairLoss()
        self.jobs: dict[str, dict] = {}
        self.lots: dict[str, dict] = {}
        self.negotiations: dict[str, dict] = {}
        self.consents: list[dict] = []
        self.disputes: list[dict] = []
        self.challan_seq: dict[str, int] = defaultdict(int)
        self.rate_paise_per_g = 1_300_000  # fallback bhav, Rs 13,000 / g fine (stated with its source on use)
        self.rate_source = "default demo rate"
        self._pending_pairs: dict = {}
        for e in self.ledger.entries:
            self._apply(e)

    def _apply(self, e):
        h = getattr(self, f"_on_{e.type.lower()}", None)
        if h:
            h(e)

    def _append(self, type, actor, payload, signers=None, sign_now=None, **kw):
        e = self.ledger.append(type, actor, payload, required=signers or [], **kw)
        for p in (sign_now or []):
            self.ledger.sign(e.id, p, ts=kw.get("ts"))
        self._apply(e)
        return e

    def sign(self, entry_id: str, party: str, ts: str | None = None):
        e = self.ledger.sign(entry_id, party, ts=ts)
        if e.locked:
            h = getattr(self, f"_on_locked_{e.type.lower()}", None)
            if h:
                h(e)
        return e

    # ================================================================ parties & scales
    def add_party(self, pid, role, name, lang="en", **meta):
        return self.ledger.add_party(pid, role, name, lang, **meta)

    def party(self, pid):
        return self.ledger.public_party(pid)

    def name(self, pid):
        return self.ledger.parties.get(pid, {}).get("name", pid)

    def register_scale(self, scale_id, owner, resolution_mg=1, label="", repeat_sd_mg=1.0, ts=None):
        if scale_id in self.kaanta.scales:
            return
        self._append("SCALE", owner, {"scale_id": scale_id, "owner": owner, "resolution_mg": resolution_mg,
                                      "label": label, "repeat_sd_mg": repeat_sd_mg}, ts=ts)

    def _on_scale(self, e):
        p = e.payload
        self.kaanta.add_scale(Scale(p["scale_id"], p["owner"], p["resolution_mg"], p.get("repeat_sd_mg", 1.0),
                                    p.get("label", "")))

    def check_weight(self, scale_id, ref_mg, reading_mg, actor, ts=None, photo=None):
        return self._append("CHECKWEIGHT", actor, {"scale_id": scale_id, "ref_mg": ref_mg,
                                                   "reading_mg": reading_mg, "photo": photo}, ts=ts)

    def _on_checkweight(self, e):
        p = e.payload
        self.kaanta.observe_check(e.ts, p["scale_id"], p["reading_mg"], p["ref_mg"], ref=e.id)

    def set_rate(self, paise_per_g_fine: int, source: str, actor: str, ts=None):
        return self._append("RATE", actor, {"paise_per_g_fine": paise_per_g_fine, "source": source}, ts=ts)

    def _on_rate(self, e):
        self.rate_paise_per_g = e.payload["paise_per_g_fine"]
        self.rate_source = f"{e.payload['source']} ({e.ts[:10]})"

    # ================================================================ Sauda Patra (job terms)
    def propose_job(self, jeweller, karigar, design, category, occasion, allowance_bp, labour_paise_per_g,
                    issue_ppt=916, dust_owner="jeweller", stones=None, customer=None, ts=None, one_sided=False,
                    settlement_rule="choose_at_close", job_id=None):
        occ = date.fromisoformat(occasion)
        due = cap.backward_due(occ)
        job_id = job_id or "J-" + uuid.uuid4().hex[:6].upper()
        payload = {"job_id": job_id, "jeweller": jeweller, "karigar": karigar, "design": design,
                   "category": category, "occasion": occasion, "due": due.isoformat(),
                   "allowance_bp": allowance_bp, "labour_paise_per_g": labour_paise_per_g,
                   "issue_ppt": issue_ppt, "dust_owner": dust_owner, "stones": stones or {"count": 0, "mg": 0},
                   "customer": customer, "settlement_rule": settlement_rule, "one_sided": one_sided,
                   "steps": [s for s, _ in cap.STEP_TEMPLATES.get(category, cap.STEP_TEMPLATES["plain"])]}
        signers = [karigar] if one_sided else [jeweller, karigar]
        if one_sided:
            # a karigar logging work from a jeweller who is not on SonaSetu: the karigar's own record
            return self._append("SAUDA", karigar, payload, ts=ts)
        return self._append("SAUDA", jeweller, payload, signers=signers, ts=ts)

    def _on_sauda(self, e):
        p = dict(e.payload)
        p.update({"state": "terms_pending" if e.required else "one_sided", "sauda_entry": e.id,
                  "captures": defaultdict(list), "milestones": [], "handoffs": [], "created": e.ts,
                  "entries": [e.id], "water_tests": [], "hallmark": None, "return_ppt": None})
        self.jobs[p["job_id"]] = p
        if e.locked:
            self._on_locked_sauda(e)

    def _on_locked_sauda(self, e):
        j = self.jobs[e.payload["job_id"]]
        if j["state"] == "terms_pending":
            j["state"] = "terms_signed"

    # ================================================================ Do-Kaanta capture
    def capture(self, job_id, item, party, scale_id, value_mg, method="typed", ts=None, evidence=None):
        """One side's independent reading. Neither side sees the other's until both are in."""
        j = self._job(job_id)
        if item not in ("issue", "return_piece", "scrap", "workshop_issue") and not item.startswith("handoff"):
            raise FlowError("unknown item")
        if scale_id not in self.kaanta.scales:
            raise FlowError("register the scale first")
        e = self._append("CAPTURE", party, {"job_id": job_id, "item": item, "party": party, "scale_id": scale_id,
                                            "value_mg": int(value_mg), "method": method, "evidence": evidence},
                         ts=ts)
        return self.match_status(job_id, item)

    def _on_capture(self, e):
        p = e.payload
        j = self.jobs.get(p["job_id"])
        if not j:
            return
        j["captures"][p["item"]].append({**p, "ts": e.ts, "entry": e.id})
        j["entries"].append(e.id)
        caps = j["captures"][p["item"]]
        # feed Kaanta with the latest reading from the other side, on a different scale.
        # A gate keeps typing errors (hundreds of mg) out of the calibration network.
        if p["item"] == "workshop_issue":
            others = [c for c in j["captures"]["issue"] if c["party"] == j["jeweller"]]
        else:
            others = [c for c in caps[:-1] if c["party"] != p["party"]]
        if others:
            c = others[-1]
            if c["scale_id"] != p["scale_id"]:
                b1, _ = self.kaanta.bias(p["scale_id"])
                b2, _ = self.kaanta.bias(c["scale_id"])
                if abs((p["value_mg"] - b1) - (c["value_mg"] - b2)) < 60:
                    self.kaanta.observe_pair(e.ts, p["scale_id"], p["value_mg"], c["scale_id"], c["value_mg"],
                                             ref=p["job_id"])

    def match_status(self, job_id, item, viewer=None):
        """Compare the two sides' readings using Kaanta-aware tolerance."""
        j = self._job(job_id)
        caps = j["captures"].get(item, [])
        J, K = j["jeweller"], j["karigar"]
        side = {J: None, K: None}
        for c in caps:
            if c["party"] in side:
                side[c["party"]] = c  # latest reading per side wins; earlier ones stay in history
        if not (side[J] and side[K]):
            waiting = [self.name(p) for p, c in side.items() if not c]
            return {"state": "waiting", "waiting_for": waiting,
                    "your_reading": (side.get(viewer) or {}).get("value_mg") if viewer else None}
        a, b = side[J], side[K]
        ba, sa = self.kaanta.bias(a["scale_id"], a["ts"])
        bb, sb = self.kaanta.bias(b["scale_id"], b["ts"])
        ra = self.kaanta.scales[a["scale_id"]]
        rb = self.kaanta.scales[b["scale_id"]]
        raw_diff = a["value_mg"] - b["value_mg"]
        corr_diff = (a["value_mg"] - ba) - (b["value_mg"] - bb)
        sd = math.sqrt(ra.sigma ** 2 + rb.sigma ** 2 + sa ** 2 + sb ** 2)
        tol = max(3 * sd, 2 * max(ra.resolution_mg, rb.resolution_mg))
        ok = abs(corr_diff) <= tol
        wa, wb = 1 / (ra.sigma ** 2 + sa ** 2), 1 / (rb.sigma ** 2 + sb ** 2)
        est = ((a["value_mg"] - ba) * wa + (b["value_mg"] - bb) * wb) / (wa + wb)
        note = None
        if ok and abs(raw_diff) > tol:
            note = (f"Raw readings differ by {abs(raw_diff)} mg, but Kaanta knows "
                    f"{ra.label or a['scale_id']} reads {ba:+.0f} mg and {rb.label or b['scale_id']} reads {bb:+.0f} mg.")
        return {"state": "agree" if ok else "mismatch", "jeweller_mg": a["value_mg"], "karigar_mg": b["value_mg"],
                "raw_diff_mg": raw_diff, "bias_corrected_diff_mg": round(corr_diff, 1), "tolerance_mg": round(tol, 1),
                "booked_mg": int(round(est)), "note": note,
                "message": None if ok else f"Readings differ by {abs(corr_diff) / 1000:.3f} g. Please re-weigh together now."}

    # ================================================================ issue
    def issue(self, job_id, actor, ts=None, sign_now=None):
        """Create the issue entry from matched readings. Both must sign before it counts."""
        j = self._job(job_id)
        if j["state"] not in ("terms_signed",):
            raise FlowError(f"job is {j['state']}; terms must be signed first")
        m = self.match_status(job_id, "issue")
        if m["state"] != "agree":
            raise FlowError(m.get("message") or "both readings are needed")
        J, K = j["jeweller"], j["karigar"]
        net = m["booked_mg"]
        f = fine_ug(net, j["issue_ppt"])
        d = _d(ts or now_iso())
        self.challan_seq[J] += 1
        challan = gst.challan_no(J.upper()[:6], d, self.challan_seq[J])
        payload = {"job_id": job_id, "gross_mg": net, "ppt": j["issue_ppt"], "fine_ug": f, "match": m,
                   "challan": challan, "rate_paise_per_g": self.rate_paise_per_g, "rate_source": self.rate_source}
        return self._append("ISSUE", actor, payload, signers=[J, K], sign_now=sign_now,
                            postings=[[f"vault:{J}", -f], [f"custody:{K}:{J}", f]], ts=ts)

    def _on_issue(self, e):
        j = self.jobs[e.payload["job_id"]]
        j["issue_entry"] = e.id
        j["entries"].append(e.id)
        j["challan"] = e.payload["challan"]
        n = int(e.payload["challan"].split("/")[-1])
        self.challan_seq[j["jeweller"]] = max(self.challan_seq[j["jeweller"]], n)
        if e.locked:
            self._on_locked_issue(e)
        else:
            j["state"] = "issue_pending_signatures"

    def _on_locked_issue(self, e):
        j = self.jobs[e.payload["job_id"]]
        j["state"] = "in_progress"
        j["issued_ts"] = e.ts
        j["issued_fine_ug"] = e.payload["fine_ug"]
        j["issued_mg"] = e.payload["gross_mg"]

    # ================================================================ milestones & handoffs
    def milestone(self, job_id, step, karigar, ts=None, via="voice"):
        j = self._job(job_id)
        return self._append("MILESTONE", karigar, {"job_id": job_id, "step": step, "via": via}, ts=ts)

    def _on_milestone(self, e):
        j = self.jobs.get(e.payload["job_id"])
        if j:
            j["milestones"].append({"step": e.payload["step"], "ts": e.ts})

    def handoff(self, job_id, karigar, sub, gross_mg, direction, ts=None, sign_now=None, scale_id=None):
        """Pass metal to a sub-karigar (stone setter, polisher) and back. Two signatures each way."""
        j = self._job(job_id)
        J = j["jeweller"]
        ppt = j["issue_ppt"]
        f = fine_ug(int(gross_mg), ppt)
        acct_k, acct_s = f"custody:{karigar}:{J}", f"sub:{sub}:{karigar}:{J}"
        postings = [[acct_k, -f], [acct_s, f]] if direction == "out" else [[acct_s, -f], [acct_k, f]]
        return self._append("HANDOFF", karigar, {"job_id": job_id, "sub": sub, "gross_mg": int(gross_mg), "ppt": ppt,
                                                 "fine_ug": f, "direction": direction, "scale_id": scale_id},
                            signers=[karigar, sub], sign_now=sign_now, postings=postings, ts=ts)

    def _on_handoff(self, e):
        j = self.jobs.get(e.payload["job_id"])
        if j:
            j["handoffs"].append({**e.payload, "ts": e.ts, "entry": e.id, "locked": e.locked})

    # ================================================================ return
    def receive(self, job_id, actor, return_ppt=None, ts=None, sign_now=None, huid=None):
        j = self._job(job_id)
        if j["state"] != "in_progress":
            raise FlowError(f"job is {j['state']}")
        m = self.match_status(job_id, "return_piece")
        if m["state"] != "agree":
            raise FlowError(m.get("message") or "both readings of the piece are needed")
        ms = self.match_status(job_id, "scrap")
        scrap_mg = ms["booked_mg"] if ms["state"] == "agree" else 0
        if ms["state"] == "mismatch":
            raise FlowError("scrap readings differ; re-weigh scrap together")
        J, K = j["jeweller"], j["karigar"]
        stones = int(j["stones"].get("mg", 0))
        net = m["booked_mg"] - stones
        ppt = int(return_ppt or j["issue_ppt"])
        f_piece = fine_ug(net, ppt)
        f_scrap = fine_ug(scrap_mg, j["issue_ppt"])
        postings = [[f"custody:{K}:{J}", -(f_piece + f_scrap)], [f"finished:{J}", f_piece], [f"scrap:{J}", f_scrap]]
        return self._append("RETURN", actor, {"job_id": job_id, "gross_mg": m["booked_mg"], "stones_mg": stones,
                                              "net_mg": net, "ppt": ppt, "fine_ug": f_piece, "scrap_mg": scrap_mg,
                                              "scrap_fine_ug": f_scrap, "match": m, "huid": huid,
                                              "return_ppt_measured": return_ppt is not None},
                            signers=[J, K], sign_now=sign_now, postings=postings, ts=ts)

    def _on_return(self, e):
        j = self.jobs[e.payload["job_id"]]
        j["return_entry"] = e.id
        j["entries"].append(e.id)
        if e.payload.get("return_ppt_measured"):
            j["return_ppt"] = e.payload["ppt"]
        if e.payload.get("huid"):
            j["hallmark"] = {"huid": e.payload["huid"]}
        if e.locked:
            self._on_locked_return(e)
        else:
            j["state"] = "return_pending_signatures"

    def _on_locked_return(self, e):
        j = self.jobs[e.payload["job_id"]]
        j["state"] = "returned"
        j["returned_ts"] = e.ts
        j["returned_fine_ug"] = e.payload["fine_ug"] + e.payload["scrap_fine_ug"]
        j["piece_net_mg"] = e.payload["net_mg"]

    # ================================================================ Tula
    def _readings(self, j, item):
        return [Reading(c["scale_id"], c["value_mg"], c["party"], c["ts"], c.get("method", "typed"))
                for c in j["captures"].get(item, [])]

    def tula(self, job_id) -> dict:
        j = self._job(job_id)
        if "issued_fine_ug" not in j:
            raise FlowError("job has not been issued")
        issue_r = self._readings(j, "issue") + self._readings(j, "workshop_issue")
        cat = j["category"]
        I = j["issued_fine_ug"]
        fl_mean, fl_sd = self.fairloss.predictive(cat)
        dfrac = DUST_FRACTION.get(cat, 0.007)
        dust_prior = (dfrac * I, 0.5 * dfrac * I)
        wt = j["water_tests"][-1] if j["water_tests"] else None
        res = explain_job({
            "issue_readings": issue_r, "piece_readings": self._readings(j, "return_piece"),
            "scrap_readings": self._readings(j, "scrap"), "issue_ppt": j["issue_ppt"],
            "return_ppt": j.get("return_ppt"), "stones_mg": int(j["stones"].get("mg", 0)),
            "allowance_bp": j["allowance_bp"], "counter_parties": [j["jeweller"]], "water_test": wt,
        }, self.kaanta, (fl_mean, fl_sd), dust_prior, j["dust_owner"])
        res["fairloss"] = self.fairloss.band(cat, max(res["components"]["process_loss_ug"], 0) / I) if I else None
        res["explanation"] = self._tula_words(j, res)
        res["job_id"] = job_id
        return res

    def _tula_words(self, j, r):
        g = lambda ug: f"{abs(ug) / 1e6:.3f} g"
        c = r["components"]
        lines = [f"A single-scale notebook would show {g(r['notebook_gap_ug'])} of fine gold "
                 f"{'short' if r['notebook_gap_ug'] >= 0 else 'extra'}."]
        if r["notebook_gap_ug"] > r["allowance_ug"]:
            over = r["notebook_gap_ug"] - r["allowance_ug"]
            lines[0] += (f" Against the {g(r['allowance_ug'])} allowance, the notebook would say the karigar owes "
                         f"{g(over)} (Rs {ug_value_paise(over, self.rate_paise_per_g) / 100:,.0f}).")
        r["notebook_says_owes_ug"] = max(r["notebook_gap_ug"] - r["allowance_ug"], 0)
        if abs(c["scale_bias_ug"]) >= 5_000:
            scales = {rd["scale"]: rd["bias_mg"] for it in r["items"].values() for rd in it["readings"]
                      if abs(rd["bias_mg"]) >= 5}
            who = ", ".join(f"{self.kaanta.scales[s].label or s} reads {b:+.0f} mg" for s, b in scales.items())
            lines.append(f"{g(c['scale_bias_ug'])} of that {'is not real' if c['scale_bias_ug'] > 0 else 'is hidden'}: "
                         f"scale bias learned by the Kaanta network ({who}).")
        lines.append(f"The real fine-gold gap is {g(r['physical_gap_ug'])}.")
        if c["dust_ug"] > 0:
            lines.append(f"About {g(c['dust_ug'])} is in dust and polishing water, "
                         f"{'owed back to the jeweller after the refiner assay' if j['dust_owner'] == 'jeweller' else 'which the karigar keeps under the agreed terms'}.")
        if c["dilution_ug"] > 1000:
            lines.append(f"{g(c['dilution_ug'])} is dilution: the piece came back at a lower purity "
                         f"({j.get('return_ppt')} vs {j['issue_ppt']}), as from lower-karat solder.")
        lines.append(f"Process loss is {g(c['process_loss_ug'])} against an agreed allowance of {g(r['allowance_ug'])}.")
        if r["margin_ug"] >= 0:
            lines.append(f"The karigar saved {g(r['margin_ug'])} under the allowance; under the signed terms that metal belongs to the karigar.")
        else:
            lines.append(f"Loss is over the allowance by {g(-r['margin_ug'])} ({r['verdict_text'].lower()}).")
        for fr in r["flagged_readings"]:
            if "pair_disagreement" in fr:
                lines.append(f"The two {fr['item']} readings disagree by {fr['pair_disagreement']['diff_mg']} mg after "
                             f"bias correction; one of them is wrong.")
            else:
                lines.append(f"The {fr['item']} reading on {fr['scale']} ({fr['raw_mg']} mg) does not fit the others "
                             f"(z = {fr['z']}); it was set aside.")
        return lines

    # ================================================================ Hisaab (close and settle)
    def hisaab(self, job_id) -> dict:
        j = self._job(job_id)
        t = self.tula(job_id)
        J, K = j["jeweller"], j["karigar"]
        metal, _ = self.ledger.balances()
        # job custody left = issued - returned (from booked values)
        gap = j["issued_fine_ug"] - j.get("returned_fine_ug", 0)
        allow = allowance_ug(j["issued_fine_ug"], j["allowance_bp"])
        dust = max(0, min(t["components"]["dust_ug"], gap)) if j["dust_owner"] == "jeweller" else 0
        job_balance = gap - dust - allow   # >0: karigar owes metal; <0: jeweller owes karigar (his saving)
        labour = (j.get("piece_net_mg", 0) * j["labour_paise_per_g"] + 500) // 1000
        margin_value = ug_value_paise(-job_balance, self.rate_paise_per_g)
        sankey = [
            {"source": "Issued", "target": "Finished piece", "ug": j.get("returned_fine_ug", 0) - self._scrap_fine(j)},
            {"source": "Issued", "target": "Scrap returned", "ug": self._scrap_fine(j)},
            {"source": "Issued", "target": "Dust (pending refiner)", "ug": t["components"]["dust_ug"]},
            {"source": "Issued", "target": "Process loss", "ug": max(t["components"]["process_loss_ug"], 0)},
        ]
        if t["components"]["dilution_ug"] > 0:
            sankey.append({"source": "Issued", "target": "Dilution", "ug": t["components"]["dilution_ug"]})
        options = []
        if job_balance > 0:
            options = [
                {"id": "metal", "label": "Karigar returns the excess in metal"},
                {"id": "cash", "label": f"Deduct at the stated rate (Rs {self.rate_paise_per_g / 100:,.0f}/g fine, {self.rate_source})",
                 "value_paise": ug_value_paise(job_balance, self.rate_paise_per_g)},
                {"id": "hold", "label": "Hold the excess until the refiner's assay comes back"},
                {"id": "carry", "label": "Carry forward on the karigar's metal account with this jeweller"},
            ]
        return {"job_id": job_id, "tula": t, "gap_ug": gap, "allowance_ug": allow, "dust_pending_ug": dust,
                "job_balance_ug": job_balance, "labour_paise": labour,
                "wastage_margin_ug": -job_balance, "wastage_margin_paise": margin_value,
                "effective_earnings_paise": labour + max(margin_value, 0) if job_balance <= 0 else labour,
                "rate": {"paise_per_g_fine": self.rate_paise_per_g, "source": self.rate_source},
                "sankey": sankey, "options": options, "fair_pay": self.fair_pay(job_id, labour, margin_value)}

    # Illustrative benchmark; replace with the state's notified minimum wage for skilled work.
    WAGE_BENCHMARK_PAISE_PER_HOUR = 8_000
    WAGE_BENCHMARK_SOURCE = "illustrative benchmark, set your state's notified skilled minimum wage"

    def fair_pay(self, job_id, labour_paise, margin_paise) -> dict:
        """Private to the karigar: what this job really paid per hour of work."""
        j = self._job(job_id)
        tmpl = sum(h for _, h in cap.STEP_TEMPLATES.get(j["category"], cap.STEP_TEMPLATES["plain"]))
        hours = tmpl * self.pace(j["karigar"])
        earned = labour_paise + margin_paise
        per_hour = int(earned / hours) if hours else 0
        return {"hours_estimated": round(hours, 1), "earned_paise": earned, "per_hour_paise": per_hour,
                "benchmark_per_hour_paise": self.WAGE_BENCHMARK_PAISE_PER_HOUR,
                "benchmark_source": self.WAGE_BENCHMARK_SOURCE,
                "below_benchmark": per_hour < self.WAGE_BENCHMARK_PAISE_PER_HOUR,
                "visible_to": "karigar only"}

    def _scrap_fine(self, j):
        e = self.ledger.by_id.get(j.get("return_entry", ""))
        return e.payload.get("scrap_fine_ug", 0) if e else 0

    def settle(self, job_id, option, actor, ts=None, sign_now=None):
        j = self._job(job_id)
        if j["state"] != "returned":
            raise FlowError(f"job is {j['state']}")
        h = self.hisaab(job_id)
        J, K = j["jeweller"], j["karigar"]
        gap, dust, allow, bal = h["gap_ug"], h["dust_pending_ug"], h["allowance_ug"], h["job_balance_ug"]
        postings = [[f"custody:{K}:{J}", -gap], [f"dust_pending:{K}:{J}", dust], [f"allowance:{J}", allow]]
        money = [[f"owed:{J}>{K}", h["labour_paise"]], [f"labour:{J}", -h["labour_paise"]]]
        if bal > 0 and option == "hold":
            postings.append([f"held:{K}:{J}", bal])
        else:
            postings.append([f"metal:{K}:{J}", bal])
        if bal > 0 and option == "cash":
            v = ug_value_paise(bal, self.rate_paise_per_g)
            postings[-1] = [f"metal:{K}:{J}", 0]
            postings.append([f"vault:{J}", bal])  # converted: jeweller books the metal as paid for in cash
            money += [[f"owed:{J}>{K}", -v], [f"labour:{J}", v]]
        if bal < 0 and option == "pay_margin_cash":
            v = ug_value_paise(-bal, self.rate_paise_per_g)
            postings[-1] = [f"metal:{K}:{J}", 0]
            postings.append([f"vault:{J}", bal])
            money += [[f"owed:{J}>{K}", v], [f"labour:{J}", -v]]
        payload = {"job_id": job_id, "option": option, "labour_paise": h["labour_paise"], "gap_ug": gap,
                   "dust_ug": dust, "allowance_ug": allow, "job_balance_ug": bal,
                   "rate": h["rate"], "tula_verdict": h["tula"]["verdict"],
                   "process_loss_ug": h["tula"]["components"]["process_loss_ug"], "category": j["category"],
                   "issued_fine_ug": j["issued_fine_ug"]}
        return self._append("SETTLE", actor, payload, signers=[J, K], sign_now=sign_now, postings=postings,
                            money=money, ts=ts)

    def _on_settle(self, e):
        j = self.jobs[e.payload["job_id"]]
        j["settle_entry"] = e.id
        j["entries"].append(e.id)
        if e.locked:
            self._on_locked_settle(e)
        else:
            j["state"] = "settle_pending_signatures"

    def _on_locked_settle(self, e):
        p = e.payload
        j = self.jobs[p["job_id"]]
        j["state"] = "settled"
        j["settled_ts"] = e.ts
        j["labour_paise"] = p["labour_paise"]
        j["job_balance_ug"] = p["job_balance_ug"]
        j["held"] = p["option"] == "hold" and p["job_balance_ug"] > 0
        frac = max(p["process_loss_ug"], 0) / p["issued_fine_ug"] if p["issued_fine_ug"] else 0
        j["loss_frac"] = frac
        j["fairloss"] = self.fairloss.observe(j["karigar"], p["category"], frac, e.ts[:10])

    # ================================================================ payment & advances
    def upi_link(self, job_id) -> dict:
        j = self._job(job_id)
        K = self.ledger.parties[j["karigar"]]
        amt = j.get("labour_paise", 0)
        vpa = K["meta"].get("upi", "karigar@upi")
        link = (f"upi://pay?pa={vpa}&pn={K['name'].replace(' ', '%20')}&am={amt / 100:.2f}&cu=INR"
                f"&tn=SonaSetu%20{job_id}")
        return {"link": link, "amount_paise": amt, "vpa": vpa}

    def record_payment(self, job_id, amount_paise, utr, actor, ts=None, sign_now=None):
        j = self._job(job_id)
        J, K = j["jeweller"], j["karigar"]
        return self._append("PAYMENT", actor, {"job_id": job_id, "amount_paise": amount_paise, "utr": utr,
                                               "digital": True},
                            signers=[J, K], sign_now=sign_now,
                            money=[[f"owed:{J}>{K}", -amount_paise], [f"paid:{J}>{K}", amount_paise]], ts=ts)

    def _on_payment(self, e):
        j = self.jobs.get(e.payload["job_id"])
        if j:
            j.setdefault("payments", []).append({"ts": e.ts, "amount_paise": e.payload["amount_paise"],
                                                 "entry": e.id, "locked": e.locked})
            if e.locked:
                j["paid_ts"] = e.ts

    def _on_locked_payment(self, e):
        self._on_payment_lock(e)

    def _on_payment_lock(self, e):
        j = self.jobs.get(e.payload["job_id"])
        if j:
            j["paid_ts"] = e.ts
            for p in j.get("payments", []):
                if p["entry"] == e.id:
                    p["locked"] = True

    def advance(self, jeweller, karigar, amount_paise, actor, ts=None, sign_now=None):
        return self._append("ADVANCE", actor, {"jeweller": jeweller, "karigar": karigar, "amount_paise": amount_paise},
                            signers=[jeweller, karigar], sign_now=sign_now,
                            money=[[f"owed:{jeweller}>{karigar}", -amount_paise],
                                   [f"advance:{jeweller}>{karigar}", amount_paise]], ts=ts)

    # ================================================================ dust lots and refiner
    def create_lot(self, karigar, jobs, gross_mg, refiner, actor, ts=None):
        lot = "LOT-" + uuid.uuid4().hex[:5].upper()
        ests = []
        for jid in jobs:
            j = self._job(jid)
            e = self.ledger.by_id.get(j.get("settle_entry", ""))
            d = e.payload["dust_ug"] if e else 0
            ests.append({"job": jid, "jeweller": j["jeweller"], "estimate_ug": d, "sd_ug": max(d * 0.5, 1000)})
        return self._append("LOT", actor, {"lot_id": lot, "karigar": karigar, "jobs": jobs, "gross_mg": gross_mg,
                                           "refiner": refiner, "estimates": ests}, ts=ts)

    def _on_lot(self, e):
        self.lots[e.payload["lot_id"]] = {**e.payload, "ts": e.ts, "state": "with_refiner"}

    def assay(self, lot_id, recovered_ug, charges_paise, refiner, ts=None):
        lot = self.lots[lot_id]
        return self._append("ASSAY", refiner, {"lot_id": lot_id, "recovered_ug": recovered_ug,
                                               "charges_paise": charges_paise}, ts=ts)

    def _on_assay(self, e):
        lot = self.lots[e.payload["lot_id"]]
        lot.update({"state": "assayed", "recovered_ug": e.payload["recovered_ug"],
                    "charges_paise": e.payload["charges_paise"],
                    "allocation": allocate_dust(lot["estimates"], e.payload["recovered_ug"])})

    def allocate_lot(self, lot_id, actor, ts=None, sign_now=None):
        lot = self.lots[lot_id]
        if lot["state"] != "assayed":
            raise FlowError("waiting for the refiner's assay")
        K = lot["karigar"]
        postings, js = [], set()
        for a, est in zip(lot["allocation"]["allocations"], lot["estimates"]):
            J = est["jeweller"]
            js.add(J)
            postings += [[f"dust_pending:{K}:{J}", -est["estimate_ug"]], [f"vault:{J}", a["credit_ug"]],
                         [f"refiner_loss:{J}", est["estimate_ug"] - a["credit_ug"]]]
        signers = [K] + sorted(js)
        return self._append("ALLOCATE", actor, {"lot_id": lot_id, "allocation": lot["allocation"]},
                            signers=signers, sign_now=sign_now, postings=postings, ts=ts)

    def _on_allocate(self, e):
        lot = self.lots[e.payload["lot_id"]]
        lot["state"] = "allocated" if e.locked else "allocation_pending"
        for a in e.payload["allocation"]["allocations"]:
            j = self.jobs.get(a["job"])
            if j:
                j["dust_credit_ug"] = a["credit_ug"]
                if j.get("held"):
                    j["held"] = False

    def _on_locked_allocate(self, e):
        self.lots[e.payload["lot_id"]]["state"] = "allocated"

    # ================================================================ water test, hallmark, disputes
    def water_test(self, job_id, actor, dips, process="mixed", t_c=27.0, res_mg=1.0, reference=None,
                   stage="return", has_stones=False, hollow=False, ts=None):
        j = self._job(job_id)
        issue_density = None
        for w in j["water_tests"]:
            if w["stage"] == "issue" and w["result"].get("density"):
                issue_density = w["result"]["density"]
        res = water_mod.run_test(dips, j["issue_ppt"], process, t_c, res_mg, reference,
                                 issue_density if stage == "return" else None, has_stones, hollow)
        self._append("WATER_TEST", actor, {"job_id": job_id, "stage": stage, "dips": dips, "process": process,
                                           "t_c": t_c, "reference": reference, "result": res})
        return res

    def _on_water_test(self, e):
        j = self.jobs.get(e.payload["job_id"])
        if j:
            j["water_tests"].append({"stage": e.payload["stage"], "result": e.payload["result"], "ts": e.ts,
                                     "verdict": e.payload["result"].get("verdict")})

    def hallmark(self, job_id, huid, ppt, actor, ts=None):
        return self._append("HALLMARK", actor, {"job_id": job_id, "huid": huid, "ppt": ppt}, ts=ts)

    def _on_hallmark(self, e):
        j = self.jobs.get(e.payload["job_id"])
        if j:
            j["hallmark"] = {"huid": e.payload["huid"], "ppt": e.payload["ppt"]}
            if e.payload["ppt"] < j["issue_ppt"]:
                j["return_ppt"] = e.payload["ppt"]

    def raise_dispute(self, job_id, party, statement, ts=None):
        return self._append("DISPUTE", party, {"job_id": job_id, "party": party, "statement": statement}, ts=ts)

    def _on_dispute(self, e):
        self.disputes.append({**e.payload, "ts": e.ts, "entry": e.id, "state": "open"})
        j = self.jobs.get(e.payload["job_id"])
        if j:
            j["disputed"] = True

    def resolve_dispute(self, job_id, outcome, actor, signers, ts=None, sign_now=None):
        return self._append("DISPUTE_RESOLVED", actor, {"job_id": job_id, "outcome": outcome},
                            signers=signers, sign_now=sign_now, ts=ts)

    def _on_dispute_resolved(self, e):
        for d in self.disputes:
            if d["job_id"] == e.payload["job_id"]:
                d["state"] = "resolved"

    # ================================================================ agent records & negotiation log
    def record_agent(self, agent, kind, payload, ts=None):
        return self._append("AGENT", f"agent:{agent}", {"kind": kind, **payload}, ts=ts)

    def _on_agent(self, e):
        if e.payload.get("kind") == "negotiation":
            n = e.payload["negotiation"]
            self.negotiations[n["id"]] = n

    def record_choice(self, neg_id, party, option_id, ts=None):
        return self._append("CHOICE", party, {"negotiation": neg_id, "party": party, "option": option_id}, ts=ts)

    def _on_choice(self, e):
        n = self.negotiations.get(e.payload["negotiation"])
        if n:
            n.setdefault("choices", {})[e.payload["party"]] = e.payload["option"]
            ch = n["choices"]
            if len(ch) >= 2 and len(set(ch.values())) == 1:
                n["state"] = "agreed"
                n["agreed_option"] = list(ch.values())[0]
                self._apply_agreement(n)

    def _apply_agreement(self, n):
        opt = next((o for o in n["options"] if o["id"] == n.get("agreed_option")), None)
        if not opt:
            return
        j = self.jobs.get(n.get("job_id"))
        if j and opt.get("new_due"):
            j["due"] = opt["new_due"]
        if j and opt.get("helper_step"):
            j.setdefault("delegated_steps", []).append(opt["helper_step"])

    # ================================================================ consent & passport
    def grant_consent(self, karigar, to, scope, days=30, ts=None):
        return self._append("CONSENT", karigar, {"karigar": karigar, "to": to, "scope": scope,
                                                 "expires": (_d(ts or now_iso()) + timedelta(days=days)).isoformat()},
                            ts=ts)

    def _on_consent(self, e):
        self.consents.append({**e.payload, "ts": e.ts, "entry": e.id})

    def has_consent(self, karigar, to, scope, today=None):
        today = today or date.today().isoformat()
        return any(c["karigar"] == karigar and c["to"] in (to, "*") and scope in c["scope"] and c["expires"] >= today
                   for c in self.consents)

    # ================================================================ views
    def _job(self, job_id):
        j = self.jobs.get(job_id)
        if not j:
            raise FlowError("no such job")
        return j

    def job_view(self, job_id, viewer=None) -> dict:
        j = self._job(job_id)
        out = {k: v for k, v in j.items() if k != "captures"}
        caps = {}
        for item, cs in j["captures"].items():
            st = self.match_status(job_id, item, viewer) if item != "workshop_issue" else None
            # blind: before both sides submit, a viewer sees only their own reading
            if st and st["state"] == "waiting":
                caps[item] = {"status": st, "readings": [c for c in cs if c["party"] == viewer]}
            else:
                caps[item] = {"status": st, "readings": cs}
        out["captures"] = caps
        out["jeweller_name"] = self.name(j["jeweller"])
        out["karigar_name"] = self.name(j["karigar"])
        out["pending_signatures"] = [
            {"entry": eid, "type": self.ledger.by_id[eid].type, "missing": [p for p in self.ledger.by_id[eid].required
                                                                            if p not in self.ledger.by_id[eid].signatures]}
            for eid in j["entries"] if self.ledger.by_id[eid].required and not self.ledger.by_id[eid].locked]
        return out

    def karigar_accounts(self, karigar, viewer_jeweller=None) -> dict:
        """Mera Khata: metal and money with every jeweller."""
        metal, cash = self.ledger.balances()
        rows = defaultdict(lambda: {"custody_ug": 0, "with_subs_ug": 0, "metal_balance_ug": 0, "held_ug": 0,
                                    "dust_pending_ug": 0, "owed_paise": 0, "paid_paise": 0, "advance_paise": 0})
        for a, v in metal.items():
            parts = a.split(":")
            if parts[0] in ("custody", "metal", "held", "dust_pending") and parts[1] == karigar:
                key = {"custody": "custody_ug", "metal": "metal_balance_ug", "held": "held_ug",
                       "dust_pending": "dust_pending_ug"}[parts[0]]
                rows[parts[2]][key] += v
            if parts[0] == "sub" and parts[2] == karigar:
                rows[parts[3]]["with_subs_ug"] += v
        for a, v in cash.items():
            kind, _, pair = a.partition(":")
            if ">" in pair:
                J, K = pair.split(">")
                if K == karigar:
                    rows[J][{"owed": "owed_paise", "paid": "paid_paise", "advance": "advance_paise"}.get(kind, "x")] = v
        jobs = [self.job_summary(j) for j in self.jobs.values() if j["karigar"] == karigar
                and (viewer_jeweller is None or j["jeweller"] == viewer_jeweller)]
        out = []
        for J, r in rows.items():
            if viewer_jeweller and J != viewer_jeweller:
                continue
            r.pop("x", None)
            out.append({"jeweller": J, "jeweller_name": self.name(J), **r})
        return {"karigar": karigar, "name": self.name(karigar), "by_jeweller": out,
                "jobs": sorted(jobs, key=lambda x: x["created"], reverse=True)}

    def job_summary(self, j) -> dict:
        return {k: j.get(k) for k in ("job_id", "jeweller", "karigar", "design", "category", "occasion", "due",
                                      "state", "created", "issued_fine_ug", "issued_mg", "loss_frac", "labour_paise",
                                      "one_sided", "disputed", "held", "settled_ts", "paid_ts", "challan")} | {
            "jeweller_name": self.name(j["jeweller"]), "karigar_name": self.name(j["karigar"])}

    # ================================================================ capacity
    def capacity(self, karigar, today: date, extra_job: dict | None = None) -> dict:
        jobs = []
        pace = self.pace(karigar)
        for j in self.jobs.values():
            if j["karigar"] != karigar or j["state"] not in ("terms_signed", "issue_pending_signatures", "in_progress",
                                                               "one_sided"):
                continue
            done = {m["step"] for m in j["milestones"]} | set(j.get("delegated_steps", []))
            tmpl = cap.STEP_TEMPLATES.get(j["category"], cap.STEP_TEMPLATES["plain"])
            rem = [(s, h) for s, h in tmpl if s not in done]
            jobs.append({"id": j["job_id"], "jeweller": j["jeweller"], "due": date.fromisoformat(j["due"]),
                         "remaining": rem, "design": j["design"]})
        if extra_job:
            jobs.append(extra_job)
        sim = cap.simulate(jobs, today, pace=pace)
        sim["pace"] = round(pace, 2)
        for r in sim["jobs"]:
            r["design"] = next((x.get("design") for x in jobs if x["id"] == r["id"]), None)
        return sim

    def pace(self, karigar) -> float:
        """Karigar's actual days per template-day on closed jobs (median), 1.0 by default."""
        done = [j for j in self.jobs.values() if j["karigar"] == karigar and j.get("issued_ts") and j.get("returned_ts")]
        ratios = []
        for j in done:
            a, b = _d(j["issued_ts"]), _d(j["returned_ts"])
            # jobs running at the same time share the karigar's hours
            conc = 1 + sum(1 for o in done if o is not j and _d(o["issued_ts"]) < b and _d(o["returned_ts"]) > a)
            tmpl = sum(h for _, h in cap.STEP_TEMPLATES.get(j["category"], cap.STEP_TEMPLATES["plain"]))
            days = max((b - a).days, 1)
            if tmpl:
                ratios.append(days * 10 * 6 / 7 / (tmpl * conc))
        if len(ratios) < 5:
            return 1.0
        ratios.sort()
        return max(0.8, min(1.6, ratios[len(ratios) // 2]))

    # ================================================================ gold credit
    def credit(self, karigar, jeweller=None, today: date | None = None, full_record: bool = False) -> dict:
        """Gold out with a karigar and a transparent suggested exposure.

        Suggested exposure = 20 g base
                           + 1.5 x average fine gold returned per month (last 180 days)
                             x on-time rate x within-allowance rate
                           capped at 500 g. Every factor is shown; nothing is hidden or sold.
        """
        today = today or date.today()
        metal, cash = self.ledger.balances()
        out_by_j = defaultdict(int)
        for a, v in metal.items():
            p = a.split(":")
            if p[0] == "custody" and p[1] == karigar:
                out_by_j[p[2]] += v
            if p[0] == "sub" and p[2] == karigar:
                out_by_j[p[3]] += v
        ageing = defaultdict(int)
        for j in self.jobs.values():
            if j["karigar"] == karigar and j["state"] in ("in_progress", "return_pending_signatures"):
                if jeweller and j["jeweller"] != jeweller:
                    continue
                days = (today - _d(j["issued_ts"])).days
                b = "0-15 days" if days <= 15 else "16-30 days" if days <= 30 else "31-60 days" if days <= 60 else "over 60 days"
                ageing[b] += j["issued_fine_ug"]
        # A jeweller sees only their own history with the karigar unless the karigar has shared the full record.
        scope = None if (jeweller is None or full_record) else jeweller
        rec = self.record(karigar, today, jeweller=scope)
        monthly = rec["fine_returned_180d_ug"] / 6
        base = 20_000_000
        suggested = base + 1.5 * monthly * rec["on_time_rate"] * rec["within_allowance_rate"]
        suggested = int(min(suggested, 500_000_000))
        current = out_by_j.get(jeweller, 0) if jeweller else sum(out_by_j.values())
        return {"karigar": karigar, "name": self.name(karigar),
                "gold_out_ug": current, "ageing": dict(ageing),
                "gold_out_all_jewellers_ug": sum(out_by_j.values()) if not jeweller else None,
                "record": rec, "suggested_exposure_ug": suggested,
                "formula": {"base_ug": base, "avg_monthly_returned_ug": int(monthly),
                            "on_time_rate": rec["on_time_rate"], "within_allowance_rate": rec["within_allowance_rate"],
                            "multiplier": 1.5, "cap_ug": 500_000_000},
                "headroom_ug": suggested - current,
                "record_scope": "all jewellers (shared by the karigar)" if scope is None else "your shop only",
                "note": "Suggested from signed facts only. No blacklists; the karigar can see and appeal every number."}

    def record(self, karigar, today: date | None = None, jeweller: str | None = None) -> dict:
        """Signed facts about a karigar's work. With `jeweller`, only jobs done for that shop."""
        today = today or date.today()
        since = (today - timedelta(days=180)).isoformat()
        closed = [j for j in self.jobs.values() if j["karigar"] == karigar and j.get("settled_ts")
                  and j["settled_ts"][:10] >= since and not j.get("one_sided")
                  and (jeweller is None or j["jeweller"] == jeweller)]
        n = len(closed)
        on_time = sum(1 for j in closed if j.get("returned_ts", "9")[:10] <= j["due"])
        within = sum(1 for j in closed if j.get("job_balance_ug", 0) <= 0)
        disputes = sum(1 for d in self.disputes if self.jobs.get(d["job_id"], {}).get("karigar") == karigar)
        paid = [j for j in closed if j.get("paid_ts")]
        days_to_pay = [(_d(j["paid_ts"]) - _d(j["settled_ts"])).days for j in paid]
        return {"jobs_closed_180d": n, "on_time_rate": round(on_time / n, 3) if n else 0.0,
                "within_allowance_rate": round(within / n, 3) if n else 0.0, "disputes": disputes,
                "fine_returned_180d_ug": sum(j.get("returned_fine_ug", 0) for j in closed),
                "digital_payments": sum(len([p for p in j.get("payments", []) if p.get("locked")]) for j in closed),
                "avg_days_to_payment": round(sum(days_to_pay) / len(days_to_pay), 1) if days_to_pay else None,
                "by_category": {c: sum(1 for j in closed if j["category"] == c) for c in {j["category"] for j in closed}}}

    def jeweller_record(self, jeweller, today: date | None = None) -> dict:
        """The mirror: jewellers are scored too, on paying on time and honouring terms."""
        today = today or date.today()
        closed = [j for j in self.jobs.values() if j["jeweller"] == jeweller and j.get("settled_ts")]
        paid = [j for j in closed if j.get("paid_ts")]
        days = [(_d(j["paid_ts"]) - _d(j.get("returned_ts", j["settled_ts"]))).days for j in paid]
        unpaid = [j for j in closed if not j.get("paid_ts") and j.get("labour_paise", 0) > 0]
        return {"jobs_settled": len(closed), "avg_days_delivery_to_payment": round(sum(days) / len(days), 1) if days else None,
                "unpaid_jobs": len(unpaid),
                "disputes": sum(1 for d in self.disputes if self.jobs.get(d["job_id"], {}).get("jeweller") == jeweller)}

    def passport(self, karigar, claims: list[str], days=30, today: date | None = None) -> dict:
        """Sona Patra: a signed, time-limited summary the karigar chooses to share."""
        today = today or date.today()
        rec = self.record(karigar, today)
        allowed = {"jobs_closed_180d", "on_time_rate", "within_allowance_rate", "disputes", "digital_payments",
                   "fine_returned_180d_ug", "by_category"}
        body = {"karigar": self.name(karigar), "karigar_id": karigar, "issued": today.isoformat(),
                "expires": (today + timedelta(days=days)).isoformat(),
                "claims": {c: rec[c] for c in claims if c in allowed}, "chain_head": self.ledger.head()}
        msg = canonical(body).encode()
        sig = self.platform_key.sign(msg).signature
        token = base64.urlsafe_b64encode(msg).decode() + "." + base64.urlsafe_b64encode(sig).decode()
        return {"body": body, "token": token,
                "platform_key": self.platform_key.verify_key.encode(encoder=HexEncoder).decode()}

    def verify_passport(self, token: str, today: date | None = None) -> dict:
        try:
            m, s = token.split(".")
            msg = base64.urlsafe_b64decode(m)
            self.platform_key.verify_key.verify(msg, base64.urlsafe_b64decode(s))
            body = json.loads(msg)
        except Exception:
            return {"valid": False, "reason": "signature does not verify"}
        today = today or date.today()
        if body["expires"] < today.isoformat():
            return {"valid": False, "reason": "expired", "body": body}
        return {"valid": True, "body": body}

    # ================================================================ GST
    def gst_register(self, jeweller, today: date | None = None) -> list[dict]:
        today = today or date.today()
        issues, returns = [], []
        for j in self.jobs.values():
            if j["jeweller"] != jeweller or not j.get("issue_entry"):
                continue
            ie = self.ledger.by_id[j["issue_entry"]]
            if not ie.locked:
                continue
            issues.append({"challan": ie.payload["challan"], "date": ie.ts, "karigar": self.name(j["karigar"]),
                           "job": j["job_id"], "gross_mg": ie.payload["gross_mg"], "ppt": ie.payload["ppt"],
                           "description": f"Gold {ie.payload['ppt']} for job work ({j['design']})",
                           "value_paise": ug_value_paise(ie.payload["fine_ug"], ie.payload.get("rate_paise_per_g", self.rate_paise_per_g)),
                           "entry": ie.id})
            if j.get("return_entry") and self.ledger.by_id[j["return_entry"]].locked:
                re_ = self.ledger.by_id[j["return_entry"]]
                returns.append({"challan": ie.payload["challan"], "date": re_.ts, "job": j["job_id"],
                                "gross_mg": re_.payload["gross_mg"], "scrap_mg": re_.payload["scrap_mg"]})
        return gst.register_rows(sorted(issues, key=lambda x: x["date"]), returns, today)

    # ================================================================ shop overview
    def shop(self, jeweller, today: date | None = None) -> dict:
        today = today or date.today()
        metal, _ = self.ledger.balances()
        karigars = sorted({j["karigar"] for j in self.jobs.values() if j["jeweller"] == jeweller})
        rows = []
        for k in karigars:
            cr = self.credit(k, jeweller, today)
            sim = self.capacity(k, today)
            rows.append({"karigar": k, "name": self.name(k), "gold_out_ug": cr["gold_out_ug"],
                         "suggested_exposure_ug": cr["suggested_exposure_ug"], "ageing": cr["ageing"],
                         "busy": cap.busy_level(sim), "fairloss": {k2: v for k2, v in self.fairloss.karigar_summary(k).items()
                                                                  if k2 != "history"},
                         "open_jobs": sum(1 for j in self.jobs.values() if j["karigar"] == k and j["jeweller"] == jeweller
                                          and j["state"] not in ("settled",))})
        pend = []
        for e in self.ledger.entries:
            if e.required and not e.locked and jeweller in e.required:
                pend.append({"entry": e.id, "type": e.type, "job": e.payload.get("job_id"),
                             "missing": [p for p in e.required if p not in e.signatures]})
        return {"jeweller": jeweller, "name": self.name(jeweller), "vault_ug": metal.get(f"vault:{jeweller}", 0),
                "karigars": rows, "pending": pend[-50:], "record": self.jeweller_record(jeweller, today),
                "jobs": [self.job_summary(j) for j in sorted(self.jobs.values(), key=lambda x: x["created"], reverse=True)
                         if j["jeweller"] == jeweller][:200]}
