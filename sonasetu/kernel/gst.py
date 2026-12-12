"""GST job-work pack: delivery challans, job-work register, one-year alert, ITC-04 data.

Section 143 CGST Act lets a registered jeweller send inputs to a job worker
without paying tax if they move under a challan and come back within one year.
ITC-04 reports these movements (half-yearly above Rs 5 crore turnover, annual
otherwise). Job work on Chapter 71 goods other than diamonds: 2.5% CGST + 2.5%
SGST from 22 Sept 2025 (Notification 15/2025-CT(R)). Verify with a CA before filing.
"""
from __future__ import annotations

import csv
import io
from datetime import date, timedelta


def fy_label(d: date) -> str:
    y = d.year if d.month >= 4 else d.year - 1
    return f"{y}-{(y + 1) % 100:02d}"


def challan_no(jeweller_code: str, d: date, n: int) -> str:
    return f"{jeweller_code}/JW/{fy_label(d)}/{n:05d}"


def register_rows(issues: list[dict], returns: list[dict], today: date) -> list[dict]:
    """issues: [{challan, date, karigar, job, gross_mg, ppt, description, value_paise}]
    returns: [{challan, date, job, gross_mg, scrap_mg}]"""
    back = {}
    for r in returns:
        back.setdefault(r["challan"], []).append(r)
    rows = []
    for i in issues:
        d = date.fromisoformat(i["date"][:10])
        rets = back.get(i["challan"], [])
        out = {**i, "returned": rets, "status": "returned" if rets else "with job worker",
               "deadline": (d + timedelta(days=365)).isoformat()}
        if not rets:
            left = (d + timedelta(days=365) - today).days
            out["days_left"] = left
            out["alert"] = left <= 30
        rows.append(out)
    return rows


def itc04_csv(rows: list[dict], gstin: str = "") -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Table", "Jeweller GSTIN", "Job worker", "Job worker GSTIN", "Challan no", "Challan date",
                "Description", "UQC", "Quantity", "Taxable value (Rs)", "Type of goods"])
    for r in rows:
        w.writerow(["4", gstin, r["karigar"], r.get("karigar_gstin", "Unregistered"), r["challan"], r["date"][:10],
                    r["description"], "GMS", f"{r['gross_mg'] / 1000:.3f}", f"{r['value_paise'] / 100:.2f}", "Inputs"])
        for ret in r["returned"]:
            w.writerow(["5A", gstin, r["karigar"], r.get("karigar_gstin", "Unregistered"), r["challan"],
                        ret["date"][:10], "Finished jewellery received back", "GMS",
                        f"{ret['gross_mg'] / 1000:.3f}", "", "Inputs"])
    return buf.getvalue()


def challan_text(i: dict, jeweller_name: str, karigar_name: str) -> str:
    return (f"DELIVERY CHALLAN (Sec 143 CGST Act - goods sent for job work)\n"
            f"No: {i['challan']}   Date: {i['date'][:10]}\n"
            f"From: {jeweller_name}\nTo (job worker): {karigar_name}\n"
            f"Goods: {i['description']}  Gross {i['gross_mg'] / 1000:.3f} g  Purity {i['ppt']}\n"
            f"Value: Rs {i['value_paise'] / 100:,.2f}\nTo be returned by: {i['deadline'] if 'deadline' in i else ''}\n"
            f"Ledger entry: {i.get('entry', '')}\n")
