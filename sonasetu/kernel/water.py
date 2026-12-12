"""Paani Pariksha 2.0: a guarded hydrostatic density screen.

Why guarded: GIA found hydrostatic karat tests read low in 8 of 10 samples
(bubbles, droplets on the wire), and casting porosity lowers density without any
change in purity. So this test:
  - calibrates each session with a reference piece of known purity,
  - repeats the dip and uses the spread as part of the error,
  - widens the expected band for porosity on cast work,
  - compares against the issue-time density of the same gold when available,
  - and can only ever say "consistent" or "request an assay". It never changes
    a balance or a settlement; the kernel refuses any posting from it.
"""
from __future__ import annotations

import math
import statistics

RHO = {"Au": 19.32, "Ag": 10.49, "Cu": 8.96}
POROSITY_MAX = {"cast": 0.03, "mixed": 0.015, "wire": 0.003, "sheet": 0.003, "bar": 0.001}


def water_density(t_c: float) -> float:
    """Density of air-free water in g/cm3 (Tanaka et al. 2001)."""
    a1, a2, a3, a4, a5 = -3.983035, 301.797, 522528.9, 69.34881, 999.974950
    return a5 * (1 - (t_c + a1) ** 2 * (t_c + a2) / (a3 * (t_c + a4))) / 1000


def alloy_density(fine_frac: float, ag_share: float) -> float:
    """Density of an Au-Ag-Cu alloy. ag_share is silver's share of the non-gold part."""
    rest = 1 - fine_frac
    return 1 / (fine_frac / RHO["Au"] + rest * ag_share / RHO["Ag"] + rest * (1 - ag_share) / RHO["Cu"])


def expected_band(ppt: int, process: str, ag_lo: float = 0.2, ag_hi: float = 0.8) -> tuple[float, float]:
    f = ppt / 1000
    hi = max(alloy_density(f, ag_lo), alloy_density(f, ag_hi))
    lo = min(alloy_density(f, ag_lo), alloy_density(f, ag_hi)) * (1 - POROSITY_MAX.get(process, 0.015))
    return lo, hi


def _measure(dips: list[dict], t_c: float, res_mg: float) -> tuple[float, float]:
    rho_w = water_density(t_c)
    vals = [d["air_mg"] / d["displaced_mg"] * rho_w for d in dips if d["displaced_mg"] > 0]
    if not vals:
        raise ValueError("need at least one dip with displaced weight")
    mean = statistics.fmean(vals)
    sr = res_mg / math.sqrt(12)
    d0 = statistics.fmean(d["displaced_mg"] for d in dips)
    w0 = statistics.fmean(d["air_mg"] for d in dips)
    rel_res = math.sqrt((sr / d0) ** 2 + (sr / w0) ** 2)
    rel_rep = (statistics.stdev(vals) / mean / math.sqrt(len(vals))) if len(vals) > 1 else rel_res
    rel = math.sqrt(rel_res ** 2 + rel_rep ** 2)
    return mean, mean * rel


def karat_range(density: float, process: str) -> tuple[int, int]:
    """Purity range (ppt) consistent with a density, over alloy recipes and porosity."""
    lo_ppt, hi_ppt = 1000, 0
    for ppt in range(375, 1000, 1):
        lo, hi = expected_band(ppt, process)
        if lo <= density <= hi:
            lo_ppt, hi_ppt = min(lo_ppt, ppt), max(hi_ppt, ppt)
    if hi_ppt == 0:
        return (0, 0)
    return lo_ppt, hi_ppt


def run_test(dips: list[dict], claimed_ppt: int, process: str = "mixed", t_c: float = 27.0,
             res_mg: float = 1.0, reference: dict | None = None, issue_density: float | None = None,
             has_stones: bool = False, hollow: bool = False) -> dict:
    if has_stones or hollow:
        return {"verdict": "not_applicable",
                "message": "Water test is only valid for solid pieces without stones, enamel, lac or hollow parts."}
    dens, sd = _measure(dips, t_c, res_mg)
    k, k_note = 1.0, "No reference piece used; results are less reliable."
    if reference:
        rd, rsd = _measure(reference["dips"], t_c, res_mg)
        lo, hi = expected_band(reference["ppt"], reference.get("process", "bar"))
        theory = (lo + hi) / 2
        k = theory / rd
        sd = math.sqrt(sd ** 2 + (dens * rsd / rd) ** 2)
        k_note = f"Calibrated with a {reference['ppt']} reference piece (setup factor {k:.3f})."
    dens_c = dens * k
    sd_c = sd * k
    lo, hi = expected_band(claimed_ppt, process)
    band_lo, band_hi = dens_c - 2 * sd_c, dens_c + 2 * sd_c
    kr = karat_range(dens_c, process)
    drop = None
    if issue_density:
        drop = (issue_density - dens_c) / issue_density
    below = band_hi < lo
    drop_flag = drop is not None and drop - 2 * sd_c / dens_c > POROSITY_MAX.get(process, 0.015)
    verdict = "request_assay" if (below or drop_flag) else "consistent"
    msg = ("Density is lower than this purity allows even with porosity. Send for an XRF or touchstone test."
           if verdict == "request_assay" else
           "Density is consistent with the stated purity. This is a screen, not an assay.")
    return {
        "verdict": verdict, "message": msg, "density": round(dens_c, 3), "density_sd": round(sd_c, 3),
        "measured_band": [round(band_lo, 3), round(band_hi, 3)],
        "expected_band_for_claim": [round(lo, 3), round(hi, 3)], "claimed_ppt": claimed_ppt,
        "consistent_ppt_range": list(kr), "calibration": k_note,
        "drop_vs_issue": None if drop is None else round(drop, 4),
        "water_density": round(water_density(t_c), 5),
        "rule": "This result can request an assay. It never changes a balance or a settlement.",
    }
