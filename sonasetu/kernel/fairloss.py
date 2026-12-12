"""FairLoss v2: is this loss normal for this kind of work?

- Starts from a shop prior that the jeweller and karigar sign at onboarding
  (expected process loss by work type). Seed values are illustrative and must be
  replaced by the signed table.
- Learns from signed history with conjugate normal updates (partial pooling):
  categories with little data lean on the prior; categories with a lot of data
  lean on the data.
- A single job only ever gets a band (Normal, Borderline, High). "Needs review"
  requires a sustained pattern, detected with a one-sided CUSUM on the karigar's
  standardised residuals. Panch flags numbers, never people.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field

from scipy import stats

# Illustrative seed priors: process loss (excluding recoverable dust) as a fraction
# of issued fine gold. Acceptable wastage reported for karigars is 3-4% plain and
# 15-20% studded (Varkkey & Jha, IIMA/XLRI); physical loss sits below the allowance.
SEED_PRIOR = {
    "plain": (0.022, 0.006),
    "chain": (0.015, 0.005),
    "cast": (0.018, 0.006),
    "studded": (0.025, 0.008),
    "antique": (0.028, 0.008),
}
# Expected share of issued fine gold that ends up in dust, sweepings and polishing water.
DUST_FRACTION = {"plain": 0.007, "chain": 0.005, "cast": 0.006, "studded": 0.008, "antique": 0.009}


@dataclass
class FairLoss:
    prior: dict = field(default_factory=lambda: dict(SEED_PRIOR))
    prior_strength: float = 8.0      # the prior counts like this many jobs
    cusum_k: float = 0.5
    cusum_h: float = 4.0

    def __post_init__(self):
        self.obs = defaultdict(list)            # category -> [loss_frac]
        self.by_karigar = defaultdict(list)     # karigar -> [(date, cat, frac, z)]
        self.cusum = defaultdict(float)
        self.alarm_since: dict[str, str] = {}

    def posterior(self, cat: str) -> tuple[float, float, int]:
        m0, s0 = self.prior.get(cat, self.prior["plain"])
        xs = self.obs[cat]
        n = len(xs)
        if n == 0:
            return m0, s0, 0
        k = self.prior_strength
        mean = (k * m0 + sum(xs)) / (k + n)
        if n > 1:
            mu = sum(xs) / n
            ss = sum((x - mu) ** 2 for x in xs)
            var = (k * s0 ** 2 + ss + (k * n / (k + n)) * (mu - m0) ** 2) / (k + n)
        else:
            var = (k * s0 ** 2 + (xs[0] - m0) ** 2 * k / (k + 1)) / (k + 1)
        return mean, math.sqrt(var), n

    def predictive(self, cat: str) -> tuple[float, float]:
        mean, sd, n = self.posterior(cat)
        return mean, sd * math.sqrt(1 + 1 / (self.prior_strength + n))

    def band(self, cat: str, frac: float) -> dict:
        mean, sd = self.predictive(cat)
        pct = float(stats.norm.cdf((frac - mean) / sd))
        b = "Normal" if pct < 0.80 else "Borderline" if pct < 0.95 else "High"
        return {"band": b, "percentile": round(pct * 100, 1), "expected": round(mean, 4),
                "sd": round(sd, 4), "z": round((frac - mean) / sd, 2)}

    def observe(self, karigar: str, cat: str, frac: float, date: str) -> dict:
        b = self.band(cat, frac)
        z = b["z"]
        self.cusum[karigar] = max(0.0, self.cusum[karigar] + z - self.cusum_k)
        if self.cusum[karigar] > self.cusum_h and karigar not in self.alarm_since:
            self.alarm_since[karigar] = date
        if self.cusum[karigar] == 0.0 and karigar in self.alarm_since:
            del self.alarm_since[karigar]
        self.by_karigar[karigar].append({"date": date, "category": cat, "loss_frac": frac, "z": z,
                                         "cusum": round(self.cusum[karigar], 2)})
        self.obs[cat].append(frac)
        b["cusum"] = round(self.cusum[karigar], 2)
        b["needs_review"] = karigar in self.alarm_since
        return b

    def karigar_summary(self, karigar: str) -> dict:
        rows = self.by_karigar.get(karigar, [])
        n = len(rows)
        mean_z = sum(r["z"] for r in rows) / n if n else 0.0
        shrunk = mean_z * n / (n + 5) if n else 0.0
        return {"jobs": n, "mean_z": round(mean_z, 2), "shrunk_effect_z": round(shrunk, 2),
                "cusum": round(self.cusum.get(karigar, 0.0), 2),
                "needs_review": karigar in self.alarm_since, "since": self.alarm_since.get(karigar),
                "history": rows[-30:]}

    def table(self) -> list[dict]:
        out = []
        for c in self.prior:
            m, s, n = self.posterior(c)
            out.append({"category": c, "prior_mean": self.prior[c][0], "prior_sd": self.prior[c][1],
                        "posterior_mean": round(m, 4), "posterior_sd": round(s, 4), "jobs": n})
        return out
