"""Tool gateway: the only way an agent touches SonaSetu.

- Each agent is bound to one principal (a karigar, a jeweller, or a single job for
  Panch). Tools receive the principal from the gateway, never from the model, so a
  prompt cannot widen what an agent can see.
- Data walls are enforced here, in code: Munim can learn a karigar's busy level but
  never the karigar's other jewellers' jobs; Saathi sees all of the karigar's jobs but only
  ever shares a code-computed busy level; Panch sees only evidence both parties
  signed for the job in question.
- No tool can sign. Anything that moves metal or money becomes a proposal that a
  human must sign on their own device.
- Every call is logged.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from typing import Callable

from ..kernel import capacity as cap
from ..service import SonaSetu


@dataclass
class Tool:
    name: str
    description: str
    params: dict
    fn: Callable
    agents: set


@dataclass
class Gateway:
    s: SonaSetu
    today: date
    log: list = field(default_factory=list)

    def __post_init__(self):
        self.tools: dict[str, Tool] = {}
        self._register()

    def tool(self, name, description, params, agents):
        def deco(fn):
            self.tools[name] = Tool(name, description, params, fn, set(agents))
            return fn
        return deco

    def schema(self, agent: str) -> list[dict]:
        return [{"name": t.name, "description": t.description,
                 "input_schema": {"type": "object", "properties": t.params, "required": list(t.params),
                                  "additionalProperties": False}}
                for t in self.tools.values() if agent in t.agents]

    def call(self, agent: str, principal: str, name: str, args: dict) -> dict:
        t = self.tools.get(name)
        if not t or agent not in t.agents:
            res = {"error": f"tool {name} is not available to {agent}"}
        else:
            try:
                res = t.fn(principal, **(args or {}))
            except Exception as e:  # surfaced to the model as a tool error
                res = {"error": str(e)}
        self.log.append({"agent": agent, "principal": principal, "tool": name, "args": args,
                         "ok": "error" not in res})
        return res

    # ------------------------------------------------------------------ tools
    def _register(self):
        s, today = self.s, self.today
        g = lambda ug: round(ug / 1e6, 3)

        # ---------------- Saathi (works only for the karigar)
        @self.tool("my_accounts", "Metal and money balance with every jeweller this karigar works for.", {}, {"saathi"})
        def my_accounts(k):
            a = s.karigar_accounts(k)
            return {"by_jeweller": [{"jeweller": r["jeweller_name"], "gold_with_me_g": g(r["custody_ug"] + r["with_subs_ug"]),
                                     "metal_balance_g": g(r["metal_balance_ug"]),
                                     "jeweller_owes_me_rs": round(max(r["owed_paise"], 0) / 100),
                                     "held_until_assay_g": g(r["held_ug"])} for r in a["by_jeweller"]]}

        @self.tool("my_open_jobs", "This karigar's open jobs at all their jewellers, with due dates and risk.", {}, {"saathi"})
        def my_open_jobs(k):
            sim = s.capacity(k, today)
            return {"jobs": [{"job": r["id"], "jeweller": s.name(r["jeweller"]), "design": r["design"], "due": r["due"],
                              "chance_of_missing": r["p_miss"], "likely_finish": r["likely_finish"]}
                             for r in sim["jobs"]], "booked_until": sim["booked_until"],
                    "load_next_14_days": sim["utilisation_14d"]}

        @self.tool("explain_settlement", "Explain a job's settlement and check it against the karigar's own readings.",
                   {"job_id": {"type": "string"}}, {"saathi"})
        def explain_settlement(k, job_id):
            j = s._job(job_id)
            if j["karigar"] != k:
                return {"error": "not your job"}
            h = s.hisaab(job_id)
            mine = [c for item in ("issue", "return_piece", "scrap") for c in j["captures"].get(item, []) if c["party"] == k]
            return {"explanation": h["tula"]["explanation"], "labour_rs": h["labour_paise"] / 100,
                    "saved_metal_g": g(h["wastage_margin_ug"]), "saved_metal_rs": round(h["wastage_margin_paise"] / 100),
                    "your_readings": [{"item": c["item"], "grams": c["value_mg"] / 1000, "scale": c["scale_id"]} for c in mine],
                    "rate_used": h["rate"], "fair_pay": h["fair_pay"]}

        @self.tool("check_new_job", "Before accepting: how a new job would affect this karigar's other deadlines.",
                   {"category": {"type": "string"}, "due": {"type": "string"}}, {"saathi"})
        def check_new_job(k, category, due):
            tmpl = cap.STEP_TEMPLATES.get(category, cap.STEP_TEMPLATES["plain"])
            before = s.capacity(k, today)
            after = s.capacity(k, today, {"id": "NEW", "jeweller": "?", "due": date.fromisoformat(due),
                                          "remaining": tmpl, "design": "new job"})
            worse = [a for a in after["jobs"] if a["id"] != "NEW" and a["p_miss"] > 0.3 and
                     a["p_miss"] > next((b["p_miss"] for b in before["jobs"] if b["id"] == a["id"]), 0) + 0.1]
            new = next(a for a in after["jobs"] if a["id"] == "NEW")
            return {"new_job_chance_of_missing": new["p_miss"], "jobs_put_at_risk": len(worse),
                    "advice": "Safe to accept." if not worse and new["p_miss"] < 0.3 else
                    f"Accepting this puts {len(worse)} other job(s) at risk; ask for a later date."}

        @self.tool("prepare_my_side", "Gather this karigar's evidence for a disputed job.",
                   {"job_id": {"type": "string"}}, {"saathi"})
        def prepare_my_side(k, job_id):
            j = s._job(job_id)
            if j["karigar"] != k:
                return {"error": "not your job"}
            t = s.tula(job_id)
            mine = [{"item": c["item"], "grams": c["value_mg"] / 1000, "scale": c["scale_id"], "when": c["ts"],
                     "method": c["method"]} for item, cs in j["captures"].items() for c in cs if c["party"] == k]
            return {"my_readings": mine, "tula_says": t["explanation"], "scale_status": [x for x in s.kaanta.status()
                                                                                       if x["scale"] in {c['scale'] for c in mine}]}

        @self.tool("my_busy_level", "The coarse busy level that jewellers are allowed to see.", {}, {"saathi"})
        def my_busy_level(k):
            return cap.busy_level(s.capacity(k, today))

        # ---------------- Munim (works only for the jeweller)
        @self.tool("shop_summary", "Today's summary for this shop: gold out, pending approvals, alerts.", {}, {"munim"})
        def shop_summary(J):
            sh = s.shop(J, today)
            alerts = [x["message"] for x in s.kaanta.status() if x["owner"] == J and x["alert"]]
            return {"gold_out_g": g(sum(r["gold_out_ug"] for r in sh["karigars"])),
                    "pending_signatures": len(sh["pending"]), "scale_alerts": alerts,
                    "karigars": [{"name": r["name"], "gold_out_g": g(r["gold_out_ug"]),
                                  "suggested_exposure_g": g(r["suggested_exposure_ug"]), "busy": r["busy"]}
                                 for r in sh["karigars"]]}

        @self.tool("karigar_busy_level", "A karigar's coarse busy level. Never their other jewellers or jobs.",
                   {"karigar_id": {"type": "string"}}, {"munim"})
        def karigar_busy_level(J, karigar_id):
            if not any(j["karigar"] == karigar_id and j["jeweller"] == J for j in s.jobs.values()):
                return {"error": "not a karigar of this shop"}
            return cap.busy_level(s.capacity(karigar_id, today))

        @self.tool("gold_at_risk", "Gold out with each karigar of this shop, its age, and the suggested exposure.",
                   {}, {"munim"})
        def gold_at_risk(J):
            rows = []
            for k in sorted({j["karigar"] for j in s.jobs.values() if j["jeweller"] == J}):
                c = s.credit(k, J, today)
                rows.append({"karigar": c["name"], "gold_out_g": g(c["gold_out_ug"]),
                             "suggested_g": g(c["suggested_exposure_ug"]),
                             "ageing_g": {a: g(v) for a, v in c["ageing"].items()}})
            return {"rows": rows}

        @self.tool("gst_alerts", "Job-work challans close to the one-year return limit.", {}, {"munim"})
        def gst_alerts(J):
            reg = s.gst_register(J, today)
            return {"open_challans": sum(1 for r in reg if r["status"] != "returned"),
                    "near_limit": [r["challan"] for r in reg if r.get("alert")]}

        @self.tool("shop_job", "Details of one of this shop's jobs (not other shops').", {"job_id": {"type": "string"}},
                   {"munim"})
        def shop_job(J, job_id):
            j = s._job(job_id)
            if j["jeweller"] != J:
                return {"error": "not this shop's job"}
            v = s.job_summary(j)
            if j["state"] in ("returned", "settled"):
                v["tula"] = s.tula(job_id)["explanation"]
            return v

        # ---------------- Panch (neutral, one job at a time)
        @self.tool("shared_evidence", "Evidence both parties signed for this job, plus Tula's reconciliation.",
                   {}, {"panch"})
        def shared_evidence(job_id):
            j = s._job(job_id)
            locked = [s.ledger.by_id[e].to_dict() for e in j["entries"] if s.ledger.by_id[e].locked]
            out = {"job": s.job_summary(j), "signed_entries": [{"type": e["type"], "ts": e["ts"], "hash": e["hash"][:12]}
                                                              for e in locked]}
            if j.get("issued_fine_ug") and j["state"] in ("returned", "settled", "settle_pending_signatures"):
                out["tula"] = s.tula(job_id)
            return out

        @self.tool("fairloss_band", "Whether a loss is normal for this kind of work, from the signed shop prior and history.",
                   {"category": {"type": "string"}, "loss_fraction": {"type": "number"}}, {"panch"})
        def fairloss_band(job_id, category, loss_fraction):
            return s.fairloss.band(category, loss_fraction)

    def scrub(self, text: str, allowed_names: set[str]) -> tuple[str, list]:
        """Remove any party name that is not allowed in this conversation."""
        leaks = []
        for pid, p in self.s.ledger.parties.items():
            n = p["name"]
            if n and n not in allowed_names and n in text:
                leaks.append(n)
                text = text.replace(n, "[withheld]")
            if pid in text and n not in allowed_names:
                leaks.append(pid)
                text = text.replace(pid, "[withheld]")
        return text, leaks
