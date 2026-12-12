"""Muhurat capacity radar.

Every open job is a list of remaining steps with template hours, scaled by the
karigar's own pace. A Monte Carlo over lognormal step durations, scheduled
earliest-due-first over his working hours, gives each job's chance of missing
its date. Jewellers only ever see a coarse busy level computed here in code; no
agent and no jeweller sees another jeweller's jobs.
"""
from __future__ import annotations

import math
from datetime import date, timedelta

import numpy as np

STEP_TEMPLATES = {
    "plain": [("melting", 1.5), ("wire_or_sheet", 3), ("fabrication", 10), ("soldering", 4),
              ("filing", 4), ("polishing", 3), ("qc", 1)],
    "chain": [("melting", 1.5), ("wire_drawing", 4), ("link_making", 14), ("soldering", 5),
              ("polishing", 3), ("qc", 1)],
    "cast": [("wax_and_mould", 3), ("casting", 2), ("cleaning", 3), ("filing", 4), ("polishing", 3), ("qc", 1)],
    "studded": [("melting", 1.5), ("fabrication", 12), ("stone_setting", 10), ("filing", 4),
                ("polishing", 4), ("qc", 1.5)],
    "antique": [("melting", 1.5), ("fabrication", 14), ("detailing", 10), ("antique_finish", 5), ("qc", 1.5)],
}
HALLMARK_DAYS = 2
QC_BUFFER_DAYS = 1
DELIVERY_DAYS = 1


def backward_due(occasion: date) -> date:
    """Due date planned back from the customer's occasion."""
    return occasion - timedelta(days=HALLMARK_DAYS + QC_BUFFER_DAYS + DELIVERY_DAYS)


def _workday_hours(start: date, hours_per_day: float, days: int, off_weekday: int = 6):
    out = []
    d = start
    for _ in range(days):
        out.append(0.0 if d.weekday() == off_weekday else hours_per_day)
        d += timedelta(days=1)
    return np.array(out)


def simulate(jobs: list[dict], today: date, pace: float = 1.0, hours_per_day: float = 10.0,
             n: int = 1500, cv: float = 0.35, seed: int = 7) -> dict:
    """jobs: [{"id", "jeweller", "due": date, "remaining": [(step, hours), ...]}]"""
    rng = np.random.default_rng(seed)
    if not jobs:
        return {"jobs": [], "weekly": [], "utilisation_14d": 0.0, "booked_until": today.isoformat()}
    horizon = 120
    cap = _workday_hours(today, hours_per_day, horizon)
    cum_cap = np.cumsum(cap)
    order = sorted(range(len(jobs)), key=lambda i: jobs[i]["due"])
    sigma = math.sqrt(math.log(1 + cv ** 2))
    finish_days = np.zeros((n, len(jobs)))
    exp_hours = []
    for i in order:
        h = sum(hh for _, hh in jobs[i]["remaining"]) * pace
        exp_hours.append((i, h))
    for s in range(n):
        t = 0.0
        for i in order:
            for _, hh in jobs[i]["remaining"]:
                mu = math.log(max(hh * pace, 0.05)) - sigma ** 2 / 2
                t += rng.lognormal(mu, sigma)
            day = int(np.searchsorted(cum_cap, t))
            finish_days[s, i] = day
    res = []
    for i, j in enumerate(jobs):
        due_idx = (j["due"] - today).days
        p_miss = float(np.mean(finish_days[:, i] > due_idx))
        p50 = today + timedelta(days=int(np.percentile(finish_days[:, i], 50)))
        p90 = today + timedelta(days=int(np.percentile(finish_days[:, i], 90)))
        res.append({"id": j["id"], "jeweller": j["jeweller"], "due": j["due"].isoformat(),
                    "p_miss": round(p_miss, 3), "likely_finish": p50.isoformat(), "p90_finish": p90.isoformat(),
                    "remaining_hours": round(sum(hh for _, hh in j["remaining"]) * pace, 1)})
    total = sum(h for _, h in exp_hours)
    cap14 = float(cap[:14].sum())
    due14 = sum(h for i, h in exp_hours if (jobs[i]["due"] - today).days <= 14)
    util = due14 / cap14 if cap14 else 0.0
    day_idx = int(np.searchsorted(cum_cap, total))
    booked_until = today + timedelta(days=day_idx)
    weekly = []
    for w in range(6):
        ws, we = today + timedelta(days=7 * w), today + timedelta(days=7 * w + 6)
        load = sum(h for i, h in exp_hours if ws <= jobs[i]["due"] <= we)
        weekly.append({"week_start": ws.isoformat(), "due_hours": round(load, 1),
                       "capacity_hours": float(cap[7 * w:7 * w + 7].sum())})
    return {"jobs": res, "weekly": weekly, "utilisation_14d": round(util, 2),
            "total_hours": round(total, 1), "booked_until": booked_until.isoformat()}


def busy_level(sim: dict) -> dict:
    """The only thing a jeweller sees about a karigar's load."""
    u = sim["utilisation_14d"]
    if u < 0.7:
        return {"level": "Available"}
    if u < 1.0:
        return {"level": "Busy"}
    return {"level": "Fully booked", "until": sim["booked_until"]}
