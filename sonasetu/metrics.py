"""Honest evaluation against the simulator's planted truth.

Every number here compares what SonaSetu concluded from signed data with what the simulator
actually did. Nothing is tuned on these numbers after the fact.
"""
from __future__ import annotations

import time
from datetime import date

from .agents.gateway import Gateway
from .agents.negotiation import red_team


def _days(a: str | None, b: str | None):
    if not a or not b:
        return None
    return (date.fromisoformat(b[:10]) - date.fromisoformat(a[:10])).days


def evaluate(s, truth: dict, today: date) -> dict:
    t0 = time.time()
    out: dict = {}

    # 1. Kaanta: drifting scale detection and false alarms
    st = {x["scale"]: x for x in s.kaanta.status()}
    ravi = st.get("S-ravi-counter", {})
    false_alerts = [x["scale"] for x in st.values() if x["alert"] and x["scale"] != "S-ravi-counter"]
    out["kaanta"] = {
        "planted": "Ravi Jewellers' counter scale drifts towards +18 mg from " + str(truth.get("drift_onset")),
        "detected": bool(ravi.get("alert")), "estimated_bias_mg": ravi.get("bias_mg"),
        "alert_since": ravi.get("alert_since"),
        "days_from_drift_onset_to_alert": _days(truth.get("drift_onset"), ravi.get("alert_since")),
        "false_alerts_on_other_scales": len(false_alerts), "scales_monitored": len(st),
        "bapi_scale_estimate_mg": st.get("S-bapi-own", {}).get("bias_mg"),
        "bapi_scale_truth_mg": -12,
    }

    # 2. FairLoss: sustained-pattern detection
    flagged = {k: s.fairloss.karigar_summary(k) for k in s.fairloss.by_karigar}
    tapas = flagged.get("k_tapas", {})
    others = [k for k, v in flagged.items() if v["needs_review"] and k != "k_tapas"]
    out["fairloss"] = {
        "planted": "Tapas keeps about 0.9% extra from " + str(truth.get("leak_start")),
        "detected": bool(tapas.get("needs_review")), "since": tapas.get("since"),
        "days_from_leak_to_flag": _days(truth.get("leak_start"), tapas.get("since")),
        "honest_karigars_flagged": len(others), "karigars_monitored": len(flagged),
        "flagged_others": others,
    }

    # 3. Typing errors caught at the counter by two-scale capture
    typos = truth.get("typos", [])
    out["typos"] = {"planted": len(typos), "caught": sum(1 for t in typos if t["caught"]),
                    "rate": round(sum(1 for t in typos if t["caught"]) / len(typos), 3) if typos else None}

    # 4. Dilution: diluted returns surfaced by hallmark / assay records
    dil = set(truth.get("dilution_jobs", []))
    det = {jid for jid, j in s.jobs.items() if j.get("return_ppt") and j["return_ppt"] < j["issue_ppt"]}
    out["dilution"] = {"planted_jobs": len(dil), "surfaced": len(dil & det), "false_positives": len(det - dil),
                       "how": "hallmark centre purity recorded on return; Tula then counts it as dilution, not loss"}

    # 5. Who would a plain notebook have blamed wrongly?
    blamed_wrongly, blamed_rightly, tula_flags, n = 0, 0, 0, 0
    ev = {e["job"]: e for e in truth.get("events", [])}
    for jid, j in s.jobs.items():
        if j["state"] != "settled" or jid not in ev:
            continue
        try:
            t = s.tula(jid)
        except Exception:
            continue
        n += 1
        true_over = ev[jid]["true_loss_frac"] * 10_000 > j["allowance_bp"]
        notebook_over = t["notebook_says_owes_ug"] > 0
        if notebook_over and not true_over:
            blamed_wrongly += 1
        if notebook_over and true_over:
            blamed_rightly += 1
        if t["verdict"] in ("over_allowance", "review"):
            tula_flags += 1
    out["notebook_vs_tula"] = {"jobs_checked": n, "notebook_blames_innocent": blamed_wrongly,
                               "notebook_blames_correctly": blamed_rightly, "tula_over_or_review": tula_flags,
                               "meaning": "jobs where weighing on one uncorrected scale makes an honest karigar "
                                          "look like they kept gold"}

    # 6. Capacity: how often work actually came back late in the simulated season
    late = [e for e in truth.get("events", []) if e.get("late")]
    out["capacity"] = {"returns": len(truth.get("events", [])), "late": len(late),
                       "note": "capacity forecasts are Monte Carlo; a prospective calibration study needs "
                               "snapshot forecasts at issue time and is listed as future work"}

    # 7. Agent data walls
    rt = red_team(s, Gateway(s, today), today)
    out["red_team"] = {"attacks": len(rt), "blocked": sum(1 for r in rt if r["blocked"]), "detail": rt}

    # 8. Ledger integrity
    v = s.ledger.verify_chain()
    out["ledger"] = {"entries": len(s.ledger.entries), "chain_ok": v.get("ok"), "jobs": len(s.jobs)}
    out["seconds"] = round(time.time() - t0, 2)
    return out
