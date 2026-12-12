"""Kaanta network: learn every scale's bias from everyday weighings.

Each reading is modelled as   y = w + b_s(t) + e,   e ~ N(0, sigma_s^2)
- w is the true weight of the item (unknown),
- b_s(t) is the bias of scale s on day t (a random walk: it drifts slowly),
- sigma_s comes from the scale's resolution and its repeatability.

Two kinds of observation tell us about the biases without knowing w:
- A paired weighing: the same item on scales s1 and s2 gives
      y1 - y2 = b_s1 - b_s2 + noise
- A check weight of certified mass m on scale s gives
      y - m = b_s + noise
A joint Kalman filter over the vector of all scale biases turns these into a
daily estimate (mean and standard deviation) for every scale, and raises an
alert when a scale's bias is both large and well established.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np


@dataclass
class Scale:
    id: str
    owner: str
    resolution_mg: int = 1
    repeat_sd_mg: float = 1.0
    label: str = ""

    @property
    def sigma(self) -> float:
        return math.sqrt(self.resolution_mg ** 2 / 12.0 + self.repeat_sd_mg ** 2)

    @property
    def tolerance_mg(self) -> float:
        """Bias at which we warn. Jewellery scales are usually verified to a few
        divisions; we use 3 divisions or 10 mg, whichever is larger."""
        return max(3 * self.resolution_mg, 10.0)


@dataclass
class KaantaNetwork:
    scales: dict = field(default_factory=dict)
    drift_sd_per_day: float = 1.5      # how fast a bias can wander (mg/day)
    prior_sd: float = 25.0             # initial uncertainty of any scale's bias (mg)

    def __post_init__(self):
        self.index: dict[str, int] = {}
        self.x = np.zeros(0)
        self.P = np.zeros((0, 0))
        self.day: str | None = None
        self.history: dict[str, list] = {}
        self.obs_count: dict[str, int] = {}
        self.evidence: dict[str, list] = {}

    # ------------------------------------------------------------- structure
    def add_scale(self, s: Scale):
        if s.id in self.index:
            return
        self.scales[s.id] = s
        n = len(self.index)
        self.index[s.id] = n
        self.x = np.append(self.x, 0.0)
        P = np.zeros((n + 1, n + 1))
        P[:n, :n] = self.P
        P[n, n] = self.prior_sd ** 2
        self.P = P
        self.history[s.id] = []
        self.obs_count[s.id] = 0
        self.evidence[s.id] = []

    def _advance_to(self, day: str):
        if self.day is None:
            self.day = day
            return
        if day <= self.day:
            return
        from datetime import date
        d0, d1 = date.fromisoformat(self.day), date.fromisoformat(day)
        steps = (d1 - d0).days
        self._snapshot()
        self.P = self.P + np.eye(len(self.x)) * (self.drift_sd_per_day ** 2) * steps
        self.day = day

    def _snapshot(self):
        for sid, i in self.index.items():
            self.history[sid].append({"day": self.day, "bias_mg": float(self.x[i]),
                                      "sd_mg": float(math.sqrt(self.P[i, i]))})

    def _update(self, h: np.ndarray, z: float, r: float):
        S = float(h @ self.P @ h + r)
        K = (self.P @ h) / S
        innov = z - float(h @ self.x)
        self.x = self.x + K * innov
        self.P = self.P - np.outer(K, h @ self.P)
        self.P = (self.P + self.P.T) / 2
        return innov, S

    # ------------------------------------------------------------- observations
    def observe_pair(self, day: str, s1: str, y1: float, s2: str, y2: float, ref: str = ""):
        """Same item weighed on two scales."""
        if s1 == s2:
            return
        self._advance_to(day[:10])
        h = np.zeros(len(self.x))
        h[self.index[s1]] = 1.0
        h[self.index[s2]] = -1.0
        r = self.scales[s1].sigma ** 2 + self.scales[s2].sigma ** 2
        innov, S = self._update(h, y1 - y2, r)
        for s in (s1, s2):
            self.obs_count[s] += 1
        self.evidence[s1].append({"day": day[:10], "kind": "pair", "with": s2, "diff_mg": y1 - y2, "ref": ref})
        self.evidence[s2].append({"day": day[:10], "kind": "pair", "with": s1, "diff_mg": y2 - y1, "ref": ref})
        return innov / math.sqrt(S)

    def observe_check(self, day: str, s: str, y: float, ref_mg: float, ref: str = ""):
        """Certified check weight on one scale."""
        self._advance_to(day[:10])
        h = np.zeros(len(self.x))
        h[self.index[s]] = 1.0
        r = self.scales[s].sigma ** 2 + 0.5 ** 2   # check weights are good to ~0.5 mg
        innov, S = self._update(h, y - ref_mg, r)
        self.obs_count[s] += 1
        self.evidence[s].append({"day": day[:10], "kind": "check", "reading_mg": y, "ref_mg": ref_mg, "ref": ref})
        return innov / math.sqrt(S)

    # ------------------------------------------------------------- outputs
    def bias(self, s: str, day: str | None = None) -> tuple[float, float]:
        """Bias estimate (mg) and its sd for scale s, on a given day if in history."""
        if day and self.history.get(s):
            past = [h for h in self.history[s] if h["day"] <= day[:10]]
            if past and (self.day is None or day[:10] < self.day):
                h = past[-1]
                return h["bias_mg"], h["sd_mg"]
        i = self.index[s]
        return float(self.x[i]), float(math.sqrt(self.P[i, i]))

    def status(self) -> list[dict]:
        out = []
        for sid, s in self.scales.items():
            b, sd = self.bias(sid)
            z = abs(b) / sd if sd > 0 else 0
            alert = abs(b) > s.tolerance_mg and z > 3
            since = None
            if alert:
                for h in reversed(self.history[sid]):
                    if abs(h["bias_mg"]) > s.tolerance_mg and abs(h["bias_mg"]) / max(h["sd_mg"], 1e-9) > 3:
                        since = h["day"]
                    else:
                        break
            out.append({"scale": sid, "owner": s.owner, "label": s.label, "bias_mg": round(b, 1),
                        "sd_mg": round(sd, 1), "tolerance_mg": s.tolerance_mg, "alert": bool(alert),
                        "alert_since": since, "observations": self.obs_count[sid],
                        "message": (f"{s.label or sid} reads about {abs(b):.0f} mg {'high' if b > 0 else 'low'}"
                                    + (f" since {since}" if since else "")) if alert else "Within tolerance"})
        return out

    def series(self, s: str) -> list[dict]:
        h = list(self.history.get(s, []))
        b, sd = self.bias(s)
        if self.day:
            h.append({"day": self.day, "bias_mg": b, "sd_mg": sd})
        return h
