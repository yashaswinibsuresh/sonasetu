"""The three agents.

Saathi works only for the karigar, Munim only for the jeweller, Panch for neither.
Each runs a goal loop (tick) that acts without being asked: reminding, checking,
forecasting, opening negotiations. Each can also answer its principal in chat.

Chat uses Claude through a manual tool loop when credentials exist (so every tool
call passes the gateway and is logged). Without credentials, a deterministic
responder answers the common questions from the same tools, so the product works
offline and the numbers are identical either way: the model never computes them.
"""
from __future__ import annotations

import json
import os
from datetime import date, timedelta

from ..kernel import capacity as cap
from .gateway import Gateway
from .negotiation import open_negotiation

MODEL = os.environ.get("SONASETU_MODEL", "claude-opus-5-5")

SYSTEM = {
    "saathi": ("You are Saathi, an assistant that works only for {name}, a karigar (artisan goldsmith). "
               "Speak in {lang_name}, in short, warm sentences a busy craftsperson can follow by ear. "
               "Every number you say must come from a tool result; never compute or estimate weights or money yourself. "
               "You may not sign, approve or agree to anything; tell {name} what is waiting for their signature instead. "
               "Never reveal one jeweller's details to another."),
    "munim": ("You are Munim, an assistant that works only for {name}, a jeweller. Be brief and practical. "
              "Every number must come from a tool result. You cannot sign anything or see karigars' work for other "
              "shops; if asked, say that only a busy level is shared."),
    "panch": ("You are Panch, a neutral mediator between a jeweller and a karigar for one job. Present both sides' "
              "numbers and the shared evidence evenly. Flag numbers, never people. Never decide fault; propose checks."),
}
LANG_NAME = {"en": "simple English", "hi": "simple Hindi in Latin script", "kn": "simple Kannada in Latin script"}


def _client():
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        return None
    try:
        import anthropic
        return anthropic.Anthropic()
    except Exception:
        return None


class Agents:
    def __init__(self, s, today: date | None = None):
        self.s = s
        self.today = today or date.today()
        self.gw = Gateway(s, self.today)

    # ------------------------------------------------------------------ chat
    def chat(self, agent: str, principal: str, message: str, history: list | None = None) -> dict:
        p = self.s.party(principal) if agent != "panch" else {"name": "both parties", "lang": "en"}
        client = _client()
        if client is None:
            return self._offline(agent, principal, message, p)
        import anthropic
        system = SYSTEM[agent].format(name=p["name"], lang_name=LANG_NAME.get(p.get("lang", "en"), "simple English"))
        messages = list(history or []) + [{"role": "user", "content": message}]
        tools = self.gw.schema(agent)
        calls = []
        for _ in range(6):
            try:
                resp = client.messages.create(model=MODEL, max_tokens=4000, system=system, tools=tools,
                                              messages=messages, output_config={"effort": "low"})
            except anthropic.APIStatusError as e:
                return {"reply": f"(AI service error {e.status_code}; showing the offline answer)",
                        **self._offline(agent, principal, message, p)}
            except anthropic.APIConnectionError:
                return self._offline(agent, principal, message, p)
            if resp.stop_reason == "refusal":
                return self._offline(agent, principal, message, p)
            if resp.stop_reason != "tool_use":
                text = "".join(b.text for b in resp.content if b.type == "text")
                text, leaks = self.gw.scrub(text, self._allowed(agent, principal))
                return {"reply": text, "tool_calls": calls, "mode": "ai", "withheld": leaks}
            messages.append({"role": "assistant", "content": resp.content})
            results = []
            for b in resp.content:
                if b.type == "tool_use":
                    out = self.gw.call(agent, principal, b.name, b.input)
                    calls.append({"tool": b.name, "args": b.input})
                    results.append({"type": "tool_result", "tool_use_id": b.id, "content": json.dumps(out, default=str),
                                    **({"is_error": True} if "error" in out else {})})
            messages.append({"role": "user", "content": results})
        return {"reply": "I could not finish that; please ask again more simply.", "tool_calls": calls, "mode": "ai"}

    def _allowed(self, agent, principal):
        s = self.s
        if agent == "saathi":
            js = {s.name(j["jeweller"]) for j in s.jobs.values() if j["karigar"] == principal}
            return js | {s.name(principal)}
        if agent == "munim":
            ks = {s.name(j["karigar"]) for j in s.jobs.values() if j["jeweller"] == principal}
            return ks | {s.name(principal)}
        j = s.jobs.get(principal, {})
        return {s.name(j.get("jeweller", "")), s.name(j.get("karigar", ""))}

    def _offline(self, agent, principal, message, p) -> dict:
        m = message.lower()
        lang = p.get("lang", "en")
        call = lambda t, a=None: self.gw.call(agent, principal, t, a or {})
        if agent == "saathi":
            if any(w in m for w in ("owe", "balance", "kitna", "hisaab", "how much", "ಎಷ್ಟು", "baaki")):
                r = call("my_accounts")
                lines = [f"{x['jeweller']}: Rs {x['jeweller_owes_me_rs']:,} owed to you, {x['gold_with_me_g']} g of their gold with you"
                         for x in r["by_jeweller"]]
                return {"reply": "\n".join(lines) or "No balances yet.", "tool_calls": [{"tool": "my_accounts"}], "mode": "offline"}
            if any(w in m for w in ("busy", "deadline", "late", "load", "kaam", "due")):
                r = call("my_open_jobs")
                risky = [x for x in r["jobs"] if x["chance_of_missing"] >= 0.3]
                lines = [f"You are booked until {r['booked_until']}."]
                lines += [f"{x['design']} for {x['jeweller']} is due {x['due']}: {int(x['chance_of_missing'] * 100)}% chance of missing it."
                          for x in risky] or ["All your jobs look on time."]
                return {"reply": "\n".join(lines), "tool_calls": [{"tool": "my_open_jobs"}], "mode": "offline"}
            jid = next((w.upper() for w in m.replace("?", " ").split() if w.upper().startswith("J-")), None)
            if jid:
                r = call("explain_settlement", {"job_id": jid})
                if "error" in r:
                    return {"reply": r["error"], "mode": "offline"}
                return {"reply": "\n".join(r["explanation"]), "tool_calls": [{"tool": "explain_settlement"}], "mode": "offline"}
            return {"reply": "Ask me: how much do jewellers owe me, am I too busy, or explain J-XXXX.", "mode": "offline"}
        if agent == "munim":
            r = call("shop_summary")
            lines = [f"Gold out with karigars: {r['gold_out_g']} g. Waiting for signatures: {r['pending_signatures']}."]
            lines += r["scale_alerts"]
            return {"reply": "\n".join(lines), "tool_calls": [{"tool": "shop_summary"}], "mode": "offline"}
        r = call("shared_evidence")
        return {"reply": "\n".join(r.get("tula", {}).get("explanation", ["No reconciliation yet."])), "mode": "offline"}

    # ------------------------------------------------------------------ goal loops
    def tick(self) -> list[dict]:
        """One autonomous pass. Returns actions taken (all are proposals or messages)."""
        s, today, acts = self.s, self.today, []
        # Saathi: per karigar
        for k in [p["id"] for p in s.ledger.parties_by_role("karigar")]:
            pend = [e for e in s.ledger.entries if e.required and not e.locked and k in e.required and k not in e.signatures]
            if pend:
                acts.append({"agent": "saathi", "to": k, "kind": "reminder",
                             "text": f"{len(pend)} entr{'y' if len(pend) == 1 else 'ies'} waiting for your signature."})
            sim = s.capacity(k, today)
            for r in sim["jobs"]:
                if r["p_miss"] >= 0.4:
                    acts.append({"agent": "saathi", "to": k, "kind": "deadline_risk", "job": r["id"],
                                 "text": f"{r['design']} is due {r['due']}: {int(r['p_miss'] * 100)}% chance of missing it."})
            for x in s.kaanta.status():
                if x["owner"] == k and x["alert"]:
                    acts.append({"agent": "saathi", "to": k, "kind": "scale", "text": x["message"]})
            a = s.karigar_accounts(k)
            for row in a["by_jeweller"]:
                if row["owed_paise"] > 0:
                    unpaid = [j for j in s.jobs.values() if j["karigar"] == k and j["jeweller"] == row["jeweller"]
                              and j.get("settled_ts") and not j.get("paid_ts")
                              and (today - date.fromisoformat(j["settled_ts"][:10])).days > 7]
                    if unpaid:
                        acts.append({"agent": "saathi", "to": k, "kind": "payment",
                                     "text": f"{row['jeweller_name']} owes you Rs {row['owed_paise'] / 100:,.0f}; "
                                             f"{len(unpaid)} job(s) unpaid for over a week. Shall I send a polite reminder?"})
        # Munim: per jeweller
        for J in [p["id"] for p in s.ledger.parties_by_role("jeweller")]:
            for x in s.kaanta.status():
                if x["owner"] == J and x["alert"]:
                    acts.append({"agent": "munim", "to": J, "kind": "scale",
                                 "text": x["message"] + ". Put the check weight on it and get it serviced."})
            reg = s.gst_register(J, today)
            near = [r for r in reg if r.get("alert")]
            if near:
                acts.append({"agent": "munim", "to": J, "kind": "gst",
                             "text": f"{len(near)} job-work challan(s) are within 30 days of the one-year limit."})
            for k in {j["karigar"] for j in s.jobs.values() if j["jeweller"] == J}:
                c = s.credit(k, J, today)
                old = c["ageing"].get("over 60 days", 0)
                if old:
                    acts.append({"agent": "munim", "to": J, "kind": "gold_at_risk",
                                 "text": f"{old / 1e6:.3f} g with {c['name']} has been out over 60 days."})
        # Panch: open negotiations where needed
        open_jobs = {n["job_id"] for n in s.negotiations.values() if n["state"] == "awaiting_choices"}
        for a in [x for x in acts if x["kind"] == "deadline_risk"]:
            if a["job"] not in open_jobs:
                n = open_negotiation(s, self.gw, a["job"], "deadline_risk", today)
                open_jobs.add(a["job"])
                acts.append({"agent": "panch", "kind": "negotiation", "job": a["job"], "negotiation": n["id"],
                             "text": f"Opened a negotiation with {len(n['options'])} options for both sides."})
        for k, summary in ((k, s.fairloss.karigar_summary(k)) for k in s.fairloss.by_karigar):
            if summary["needs_review"]:
                acts.append({"agent": "panch", "kind": "pattern", "to": k,
                             "text": f"Losses for {s.name(k)} have run above the norm for this work since "
                                     f"{summary['since']} (a sustained pattern, not one job). Suggested: joint "
                                     f"re-weigh of open jobs and an assay of this month's dust. This flags numbers, not a person."})
        return acts
