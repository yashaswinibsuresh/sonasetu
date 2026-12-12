"""Tula: reconcile gold like mass in a chemical plant.

Two levels:

1. Reading level. Every item (issued gold, returned piece, scrap) is weighed on at
   least two scales. Each reading is corrected for its scale's learned bias
   (Kaanta network), combined by inverse-variance weighting, and tested: a reading
   whose standardised residual exceeds 3 is a gross error and is set aside.

2. Balance level. Fine gold must balance:
        Issued = Piece + Scrap + Dust + Loss
   Issued, Piece and Scrap are measured. Dust and Loss are only known as priors
   (the dust model and FairLoss). Treating priors as soft measurements gives the
   balance redundancy, so weighted least squares (WLS) can reconcile it, a
   chi-square global test can say whether the job is consistent with normal
   behaviour, and a per-variable test can say which quantity is most likely off.

The output is evidence, in plain language, with every number traceable to a
reading, a scale, or a signed agreement. Tula never decides fault and never
moves a balance; it only explains.

References: Tamhane & Mah (1985) Technometrics; Crowe (1996) J. Process Control;
Narasimhan & Jordache (1999) Data Reconciliation and Gross Error Detection.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy import linalg, stats


# ---------------------------------------------------------------- generic WLS
def reconcile(x: np.ndarray, var: np.ndarray, A: np.ndarray, measured: np.ndarray | None = None) -> dict:
    """Weighted least squares data reconciliation with gross-error tests.

    x        values of all variables (unmeasured ones may be 0)
    var      variances of measured variables (ignored for unmeasured)
    A        constraint matrix, A @ x_true = 0
    measured boolean mask; unmeasured variables are eliminated by projection
             onto the left null space of their columns (Crowe 1983).
    """
    x = np.asarray(x, float)
    var = np.asarray(var, float)
    A = np.atleast_2d(np.asarray(A, float))
    n = len(x)
    measured = np.ones(n, bool) if measured is None else np.asarray(measured, bool)
    Am, Au = A[:, measured], A[:, ~measured]
    xm = x[measured]
    S = np.diag(var[measured])
    if Au.shape[1]:
        Pn = linalg.null_space(Au.T).T          # rows span the left null space of Au
    else:
        Pn = np.eye(A.shape[0])
    B = Pn @ Am
    out = {"x_hat": x.copy(), "adjust": np.zeros(n), "z": np.zeros(n), "gamma": 0.0,
           "dof": 0, "p_value": 1.0, "redundant": B.shape[0] > 0 and np.linalg.matrix_rank(B) > 0}
    if not out["redundant"]:
        xh = x.copy()
        if Au.shape[1]:
            xh[~measured] = -np.linalg.pinv(Au) @ (Am @ xm)
        out["x_hat"] = xh
        return out
    r = B @ xm
    V = B @ S @ B.T
    Vinv = np.linalg.pinv(V)
    a = S @ B.T @ Vinv @ r                      # adjustments to measured variables
    xm_hat = xm - a
    Va = S @ B.T @ Vinv @ B @ S                 # covariance of the adjustments
    z = np.where(np.diag(Va) > 1e-12, a / np.sqrt(np.clip(np.diag(Va), 1e-12, None)), 0.0)
    gamma = float(r @ Vinv @ r)
    dof = int(np.linalg.matrix_rank(B))
    xh = x.copy()
    xh[measured] = xm_hat
    if Au.shape[1]:
        xh[~measured] = -np.linalg.pinv(Au) @ (Am @ xm_hat)
    adj = np.zeros(n)
    adj[measured] = a
    zz = np.zeros(n)
    zz[measured] = z
    # covariance of reconciled measured values
    Sx = S - Va
    out.update({"x_hat": xh, "adjust": adj, "z": zz, "gamma": gamma, "dof": dof,
                "p_value": float(1 - stats.chi2.cdf(gamma, dof)),
                "sd_hat": np.sqrt(np.clip(np.diag(Sx), 0, None))})
    return out


# ---------------------------------------------------------------- readings
@dataclass
class Reading:
    scale: str
    value_mg: int
    party: str
    ts: str
    method: str = "typed"


def combine_readings(readings: list[Reading], kaanta, gross_z: float = 3.0) -> dict:
    """Bias-correct each reading, combine, and set aside gross errors."""
    rows = []
    for r in readings:
        b, bsd = kaanta.bias(r.scale, r.ts) if kaanta and r.scale in kaanta.scales else (0.0, 0.0)
        sig = kaanta.scales[r.scale].sigma if kaanta and r.scale in kaanta.scales else 1.0
        rows.append({"scale": r.scale, "party": r.party, "raw_mg": r.value_mg, "bias_mg": b,
                     "corrected_mg": r.value_mg - b, "var": sig ** 2 + bsd ** 2,
                     "ts": r.ts, "method": r.method, "excluded": False, "z": 0.0})
    active = list(rows)
    for _ in range(len(rows)):
        if not active:
            break
        w = np.array([1 / q["var"] for q in active])
        mu = float(np.sum(w * np.array([q["corrected_mg"] for q in active])) / np.sum(w))
        var_mu = float(1 / np.sum(w))
        worst, worst_z = None, 0.0
        for q in active:
            resid_var = max(q["var"] - var_mu, 1e-9) if len(active) > 1 else q["var"]
            q["z"] = (q["corrected_mg"] - mu) / math.sqrt(resid_var)
            if len(active) > 1 and abs(q["z"]) > abs(worst_z):
                worst, worst_z = q, q["z"]
        if worst is not None and abs(worst_z) > gross_z and len(active) > 2:
            worst["excluded"] = True
            active.remove(worst)
            continue
        break
    if active:
        w = np.array([1 / q["var"] for q in active])
        mu = float(np.sum(w * np.array([q["corrected_mg"] for q in active])) / np.sum(w))
        sd = math.sqrt(1 / float(np.sum(w)))
    else:
        mu, sd = 0.0, 0.0
    # a two-reading disagreement cannot say which one is wrong; flag the pair
    disagreement = None
    if len(active) == 2:
        d = active[0]["corrected_mg"] - active[1]["corrected_mg"]
        dsd = math.sqrt(active[0]["var"] + active[1]["var"])
        if abs(d) / dsd > gross_z:
            disagreement = {"diff_mg": round(d, 1), "z": round(d / dsd, 1)}
    return {"estimate_mg": mu, "sd_mg": sd, "readings": rows, "disagreement": disagreement}


# ---------------------------------------------------------------- job explanation
def explain_job(job: dict, kaanta, fairloss_prior: tuple[float, float], dust_prior: tuple[float, float],
                dust_owner: str = "jeweller") -> dict:
    """Reconcile one job and decompose the gap a notebook would show.

    job keys: issue_readings, piece_readings, scrap_readings (lists of Reading),
              issue_ppt, return_ppt (None if not measured), scrap_ppt,
              stones_mg, allowance_bp, counter_parties (set of party ids whose
              readings a jeweller's notebook would use)
    fairloss_prior: (mean, sd) of expected process loss as a fraction of issued fine
    dust_prior: (mean, sd) of fine gold expected in dust, in ug
    All outputs in micrograms of fine gold unless stated.
    """
    issue_ppt = job["issue_ppt"]
    ret_ppt = job.get("return_ppt") or issue_ppt
    scrap_ppt = job.get("scrap_ppt") or issue_ppt
    stones = job.get("stones_mg", 0)
    counter = set(job.get("counter_parties", []))

    I = combine_readings(job["issue_readings"], kaanta)
    P = combine_readings(job["piece_readings"], kaanta)
    S = combine_readings(job.get("scrap_readings") or [], kaanta)

    def naive(readings):
        vals = [r.value_mg for r in readings if r.party in counter] or [r.value_mg for r in readings]
        return float(vals[0]) if vals else 0.0

    # notebook view: counter scale only, same purity in and out
    nb_I = naive(job["issue_readings"]) * issue_ppt
    nb_P = (naive(job["piece_readings"]) - stones) * issue_ppt
    nb_S = naive(job.get("scrap_readings") or []) * issue_ppt
    notebook_gap = nb_I - nb_P - nb_S

    # corrected weights, issue purity (isolates the scale effect)
    cI = I["estimate_mg"] * issue_ppt
    cP_issue = (P["estimate_mg"] - stones) * issue_ppt
    cS_issue = S["estimate_mg"] * issue_ppt
    gap_corr_issue_ppt = cI - cP_issue - cS_issue
    # corrected weights, measured purity (adds dilution)
    cP = (P["estimate_mg"] - stones) * ret_ppt
    cS = S["estimate_mg"] * scrap_ppt
    physical_gap = cI - cP - cS

    scale_component = notebook_gap - gap_corr_issue_ppt
    dilution_component = physical_gap - gap_corr_issue_ppt

    # balance reconciliation: [I, P, S, D, L]
    fl_mean, fl_sd = fairloss_prior
    d_mean, d_sd = dust_prior
    x = np.array([cI, cP, cS, d_mean, fl_mean * cI])
    var = np.array([(I["sd_mg"] * issue_ppt) ** 2 + 1, (P["sd_mg"] * ret_ppt) ** 2 + 1,
                    (S["sd_mg"] * scrap_ppt) ** 2 + 1, max(d_sd, 1.0) ** 2, max(fl_sd * cI, 1.0) ** 2])
    A = np.array([[1, -1, -1, -1, -1]])
    rec = reconcile(x, var, A)
    names = ["issued", "piece", "scrap", "dust", "loss"]
    tests = [{"variable": n, "prior_or_measured_ug": float(x[i]), "reconciled_ug": float(rec["x_hat"][i]),
              "z": float(rec["z"][i])} for i, n in enumerate(names)]

    dust_hat = float(rec["x_hat"][3])
    dust_hat = min(max(dust_hat, 0.0), max(physical_gap - max(dilution_component, 0), 0.0))
    process_loss = physical_gap - dust_hat - max(dilution_component, 0.0)
    allowance = math.ceil(cI * job.get("allowance_bp", 0) / 10_000)
    counted = process_loss + max(dilution_component, 0.0) + (dust_hat if dust_owner == "karigar" else 0.0)
    margin = allowance - counted
    # uncertainty of the physical gap from reading uncertainty alone
    gap_sd = math.sqrt((I["sd_mg"] * issue_ppt) ** 2 + (P["sd_mg"] * ret_ppt) ** 2 + (S["sd_mg"] * scrap_ppt) ** 2)
    excess = max(-margin, 0.0)
    excess_z = excess / math.sqrt(gap_sd ** 2 + (d_sd if dust_owner == "karigar" else 0) ** 2 + 1)

    if rec["p_value"] < 0.01 and tests[4]["z"] < -3:
        verdict, verdict_text = "review", "Loss is well above this karigar's normal range for this kind of work"
    elif margin >= 0:
        verdict, verdict_text = "within_allowance", "Within the agreed allowance"
    elif excess_z < 2:
        verdict, verdict_text = "within_noise", "Over the allowance by less than measurement noise"
    else:
        verdict, verdict_text = "over_allowance", "Over the agreed allowance"

    flagged = []
    for label, comb in (("issue", I), ("return", P), ("scrap", S)):
        for r in comb["readings"]:
            if r["excluded"]:
                flagged.append({"item": label, "scale": r["scale"], "party": r["party"], "raw_mg": r["raw_mg"],
                                "z": round(r["z"], 1)})
        if comb["disagreement"]:
            flagged.append({"item": label, "pair_disagreement": comb["disagreement"]})

    return {
        "notebook_gap_ug": round(notebook_gap), "physical_gap_ug": round(physical_gap),
        "components": {
            "scale_bias_ug": round(scale_component), "dilution_ug": round(dilution_component),
            "dust_ug": round(dust_hat), "process_loss_ug": round(process_loss),
        },
        "allowance_ug": allowance, "counted_loss_ug": round(counted), "margin_ug": round(margin),
        "gap_sd_ug": round(gap_sd), "excess_z": round(excess_z, 2),
        "global_test": {"gamma": round(rec["gamma"], 2), "dof": rec["dof"], "p_value": round(rec["p_value"], 4)},
        "variable_tests": tests, "verdict": verdict, "verdict_text": verdict_text,
        "items": {"issue": _item(I), "return": _item(P), "scrap": _item(S)},
        "flagged_readings": flagged,
        "checks": _suggest_checks(scale_component, dilution_component, flagged, verdict, job),
    }


def _item(c):
    return {"estimate_mg": round(c["estimate_mg"], 1), "sd_mg": round(c["sd_mg"], 2),
            "readings": [{k: (round(v, 2) if isinstance(v, float) else v) for k, v in r.items() if k != "var"}
                         for r in c["readings"]]}


def _suggest_checks(scale_c, dil_c, flagged, verdict, job):
    checks = []
    if flagged:
        checks.append("Re-weigh the flagged item together on a third scale, with the check weight on the pan first.")
    if abs(scale_c) > 20_000:  # > 20 mg fine
        checks.append("Put the certified check weight on the counter scale; Kaanta suggests it has drifted.")
    if dil_c > 50_000 or (job.get("water_test") or {}).get("verdict") == "request_assay":
        checks.append("Send the piece for an XRF or touchstone purity test before settling.")
    if verdict in ("over_allowance", "review"):
        checks.append("Hold the excess until the refiner's assay of this month's dust comes back.")
    return checks


# ---------------------------------------------------------------- dust lots
def allocate_dust(estimates: list[dict], recovered_ug: int, refiner_loss_frac: float = 0.02) -> dict:
    """Allocate a refiner's recovered fine gold back to jobs by WLS.

    estimates: [{"job": id, "estimate_ug": prior mean, "sd_ug": prior sd}]
    Constraint: sum(true dust) * (1 - refiner_loss) = recovered.
    Jobs whose prior is more uncertain absorb more of the difference, which is
    fairer than a flat proportional split. Integer rounding is distributed by the
    largest-remainder method so the credits add up to the recovered amount exactly.
    """
    if not estimates:
        return {"allocations": [], "gamma": 0.0, "p_value": 1.0}
    n = len(estimates)
    x = np.array([e["estimate_ug"] for e in estimates] + [recovered_ug / (1 - refiner_loss_frac)])
    var = np.array([max(e["sd_ug"], 1.0) ** 2 for e in estimates] + [(0.005 * x[-1]) ** 2 + 1])
    A = np.array([[1.0] * n + [-1.0]])
    rec = reconcile(x, var, A)
    raw = np.clip(rec["x_hat"][:n], 0, None)
    total = recovered_ug
    shares = raw / raw.sum() * total if raw.sum() > 0 else np.full(n, total / n)
    floors = np.floor(shares).astype(int)
    rem = total - floors.sum()
    order = np.argsort(-(shares - floors))
    for i in order[:rem]:
        floors[i] += 1
    allocs = [{"job": e["job"], "estimate_ug": int(e["estimate_ug"]), "credit_ug": int(floors[i]),
               "z": round(float(rec["z"][i]), 2)} for i, e in enumerate(estimates)]
    return {"allocations": allocs, "gamma": round(rec["gamma"], 2), "p_value": round(rec["p_value"], 4),
            "lot_yield_vs_estimate": round(total / max(sum(e["estimate_ug"] for e in estimates), 1), 3)}
