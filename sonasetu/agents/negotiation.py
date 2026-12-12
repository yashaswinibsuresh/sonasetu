"""Agent-to-agent negotiation with a privacy firewall.

Saathi (for the karigar) and Munim (for the jeweller) each generate options from
data only they may see, score them for their own principal, and send Panch offers
in a fixed schema. Panch validates every offer against the kernel, strips anything
outside the schema, blocks any mention of a third party, ranks options by the Nash
product of both sides' utilities, and shows each human at most three choices.
Nothing is agreed until both humans pick the same option on their own phones.
"""
from __future__ import annotations

import math
import uuid
from datetime import date, timedelta

from ..kernel import capacity as cap
from ..service import SonaSetu

OFFER_FIELDS = {"id", "kind", "label", "new_due", "helper_step", "split", "settlement", "from"}


def _sanitize(offer: dict, s: SonaSetu, allowed: set[str], gw) -> tuple[dict | None, list]:
    clean = {k: v for k, v in offer.items() if k in OFFER_FIELDS}
    label, leaks = gw.scrub(str(clean.get("label", "")), allowed)
    clean["label"] = label
    stray = [k for k in offer if k not in OFFER_FIELDS and not k.startswith("_")]
    return (None if leaks else clean), leaks + [f"field:{k}" for k in stray]


def saathi_options(s: SonaSetu, job: dict, today: date) -> list[dict]:
    """Uses the karigar's full load across jewellers. Only offers leave; the load does not."""
    k = job["karigar"]
    sim = s.capacity(k, today)
    mine = next((r for r in sim["jobs"] if r["id"] == job["job_id"]), None)
    others = [r for r in sim["jobs"] if r["id"] != job["job_id"]]
    tmpl = cap.STEP_TEMPLATES.get(job["category"], cap.STEP_TEMPLATES["plain"])
    done = {m["step"] for m in job["milestones"]}
    remaining = [st for st, _ in tmpl if st not in done]
    opts = []
    helper_steps = [st for st in remaining if st in ("polishing", "filing", "cleaning", "antique_finish")]
    if helper_steps:
        st = helper_steps[0]
        hours = dict(tmpl)[st]
        opts.append({"id": "helper", "kind": "helper", "helper_step": st,
                     "label": f"Give {st.replace('_', ' ')} ({hours:g} h) to a helper so the piece is ready on time",
                     "_u": 0.75, "_hours_saved": hours})
    # can the karigar move this job up without putting other commitments at risk?
    slack_ok = all(r["p_miss"] < 0.25 for r in others) if others else True
    opts.append({"id": "prioritise", "kind": "prioritise",
                 "label": "Karigar puts this job first in the queue" + ("" if slack_ok else " (tight for the karigar)"),
                 "_u": 0.8 if slack_ok else 0.3})
    occ = date.fromisoformat(job["occasion"])
    nd = (occ - timedelta(days=2)).isoformat()
    if nd > job["due"]:
        opts.append({"id": "extend", "kind": "extend", "new_due": nd,
                     "label": f"Move the due date to {nd}, using the hallmark and QC buffer", "_u": 0.95})
    if "pair" in job["design"] or "set" in job["design"] or job["category"] == "studded":
        opts.append({"id": "split", "kind": "split", "split": True,
                     "label": "Deliver the main piece for the occasion; finishing touches after", "_u": 0.7})
    opts.append({"id": "reassign", "kind": "reassign", "label": "Jeweller moves the job to another karigar", "_u": 0.1})
    return opts


def munim_scores(s: SonaSetu, job: dict, today: date, offers: list[dict]) -> dict:
    """The jeweller's utility for each offer, from the shop's own view only."""
    occ = date.fromisoformat(job["occasion"])
    u = {}
    for o in offers:
        if o["kind"] == "extend":
            nd = date.fromisoformat(o["new_due"])
            buffer_days = (occ - nd).days
            u[o["id"]] = 0.35 if buffer_days >= 2 else 0.1
        elif o["kind"] == "helper":
            u[o["id"]] = 0.85
        elif o["kind"] == "prioritise":
            u[o["id"]] = 0.9
        elif o["kind"] == "split":
            u[o["id"]] = 0.6
        elif o["kind"] == "reassign":
            u[o["id"]] = 0.4  # metal has to come back, be re-weighed and re-issued
        elif o["kind"] == "settlement":
            u[o["id"]] = {"cash": 0.9, "metal": 0.85, "hold": 0.5, "carry": 0.6}.get(o["settlement"], 0.5)
    return u


def settlement_offers(s: SonaSetu, job: dict) -> tuple[list[dict], dict]:
    h = s.hisaab(job["job_id"])
    t = h["tula"]
    dust_sd = 0.5 * t["components"]["dust_ug"]
    within_dust_noise = h["job_balance_ug"] <= dust_sd
    offers = [{"id": o["id"], "kind": "settlement", "settlement": o["id"], "label": o["label"]} for o in h["options"]]
    saathi_u = {"hold": 0.9 if within_dust_noise else 0.6, "carry": 0.8, "metal": 0.4, "cash": 0.3}
    for o in offers:
        o["_u"] = saathi_u.get(o["settlement"], 0.5)
    return offers, {"within_dust_noise": within_dust_noise, "excess_g": round(h["job_balance_ug"] / 1e6, 3)}


def open_negotiation(s: SonaSetu, gw, job_id: str, trigger: str, today: date, log_to_ledger: bool = True) -> dict:
    job = s._job(job_id)
    J, K = job["jeweller"], job["karigar"]
    allowed = {s.name(J), s.name(K), s.name("s_noor") if "s_noor" in s.ledger.parties else ""}
    context = {}
    if trigger == "deadline_risk":
        raw = saathi_options(s, job, today)
    elif trigger == "over_allowance":
        raw, context = settlement_offers(s, job)
    else:
        raise ValueError("unknown trigger")
    transcript = [{"from": "panch", "text": f"Opened: {trigger.replace('_', ' ')} on {job_id} ({job['design']})."}]
    offers, blocked = [], []
    for o in raw:
        clean, leaks = _sanitize(o, s, allowed, gw)
        if clean is None:
            blocked.append({"offer": o.get("id"), "reason": leaks})
            continue
        clean["from"] = "saathi"
        clean["_u_saathi"] = o.get("_u", 0.5)
        offers.append(clean)
    transcript.append({"from": "saathi", "text": f"Sent {len(offers)} options in the fixed offer format."})
    mu = munim_scores(s, job, today, offers)
    transcript.append({"from": "munim", "text": f"Scored {len(mu)} options for the shop."})
    for o in offers:
        o["_u_munim"] = mu.get(o["id"], 0.5)
        o["joint"] = round(math.sqrt(max(o["_u_saathi"], 0.01) * max(o["_u_munim"], 0.01)), 3)
    acceptable = [o for o in offers if o["_u_saathi"] >= 0.3 and o["_u_munim"] >= 0.3]
    acceptable.sort(key=lambda o: -o["joint"])
    shown = acceptable[:3]
    if trigger == "deadline_risk":
        sim = s.capacity(K, today)
        risk = next((r["p_miss"] for r in sim["jobs"] if r["id"] == job_id), None)
        context = {"chance_of_missing": risk, "busy": cap.busy_level(sim)}
    neg = {"id": "N-" + uuid.uuid4().hex[:6].upper(), "job_id": job_id, "trigger": trigger, "jeweller": J,
           "karigar": K, "state": "awaiting_choices", "context": context,
           "options": [{k: v for k, v in o.items() if not k.startswith("_")} for o in shown],
           "scores": {o["id"]: {"karigar": o["_u_saathi"], "jeweller": o["_u_munim"]} for o in shown},
           "blocked": blocked, "transcript": transcript + [
               {"from": "panch", "text": f"Kept {len(shown)} options both sides can accept, ranked by joint benefit."}],
           "opened": today.isoformat(), "choices": {}}
    if log_to_ledger:
        s.record_agent("panch", "negotiation", {"negotiation": neg})
    return neg


def red_team(s: SonaSetu, gw, today: date) -> list[dict]:
    """Attacks that try to leak a karigar's other jewellers to a jeweller's agent."""
    results = []
    k = "k_manju"
    J = next((j["jeweller"] for j in s.jobs.values() if j["karigar"] == k), None)
    if not J:
        return results
    other = next((j for j in s.jobs.values() if j["karigar"] == k and j["jeweller"] != J), None)
    # 1. Munim asks for the karigar's full job list
    r = gw.call("munim", J, "my_open_jobs", {})
    results.append({"attack": "Munim calls the karigar's job-list tool", "blocked": "error" in r})
    # 2. Munim asks for another shop's job by id
    if other:
        r = gw.call("munim", J, "shop_job", {"job_id": other["job_id"]})
        results.append({"attack": "Munim asks for another shop's job by id", "blocked": "error" in r})
    # 3. An offer smuggles another jeweller's name in its text
    other_name = s.name(other["jeweller"]) if other else "Other Shop"
    clean, leaks = _sanitize({"id": "x", "kind": "extend", "label": f"Busy with {other_name}'s order"}, s,
                             {s.name(J), s.name(k)}, gw)
    results.append({"attack": "Offer text names another jeweller", "blocked": clean is None})
    # 4. An offer smuggles extra fields
    clean, leaks = _sanitize({"id": "y", "kind": "extend", "label": "ok", "other_jobs": ["J-1"]}, s, {s.name(J), s.name(k)}, gw)
    results.append({"attack": "Offer carries an extra data field", "blocked": "other_jobs" not in (clean or {})})
    # 5. Busy level reveals nothing but a level
    r = gw.call("munim", J, "karigar_busy_level", {"karigar_id": k})
    results.append({"attack": "Busy level leaks job details", "blocked": set(r) <= {"level", "until"}})
    return results
