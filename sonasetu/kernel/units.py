"""Exact units for gold accounting.

Rules:
- Gross and net weights are integer milligrams (mg).
- Purity is integer parts per thousand (ppt): 22K = 916, 24K = 999 or 1000.
- Fine gold is integer micrograms (ug): fine_ug = net_mg * ppt, which is exact.
- Money is integer paise.
No floats ever touch a balance. Floats appear only in statistics (Tula, Kaanta,
FairLoss), and their outputs are rounded back to integers before any posting.
"""
from __future__ import annotations

KARAT_PPT = {24: 999, 23: 958, 22: 916, 21: 875, 20: 833, 18: 750, 14: 585}

# Regional units, in milligrams.
UNIT_MG = {
    "g": 1000,
    "gram": 1000,
    "mg": 1,
    "tola": 11664,      # 1 tola = 11.6638 g (rounded to the nearest mg)
    "pavan": 8000,      # 1 pavan / sovereign = 8 g (South India)
    "sovereign": 8000,
    "kg": 1_000_000,
}


def fine_ug(net_mg: int, ppt: int) -> int:
    """Fine gold in micrograms. Exact."""
    if not isinstance(net_mg, int) or not isinstance(ppt, int):
        raise TypeError("fine_ug needs integers (mg, ppt)")
    if ppt < 0 or ppt > 1000:
        raise ValueError("purity must be 0..1000 ppt")
    return net_mg * ppt


def ug_to_g_str(ug: int) -> str:
    """Micrograms to a gram string with 3 decimals, rounding half away from zero."""
    sign = "-" if ug < 0 else ""
    mg = (abs(ug) + 500) // 1000
    return f"{sign}{mg // 1000}.{mg % 1000:03d}"


def mg_to_g_str(mg: int) -> str:
    sign = "-" if mg < 0 else ""
    mg = abs(mg)
    return f"{sign}{mg // 1000}.{mg % 1000:03d}"


def to_mg(value: float | int | str, unit: str = "g") -> int:
    """Convert a value in a given unit to integer mg. Uses string maths to avoid float drift."""
    from decimal import Decimal, ROUND_HALF_EVEN

    unit = unit.lower().strip()
    if unit not in UNIT_MG:
        raise ValueError(f"unknown unit {unit}")
    d = Decimal(str(value)) * UNIT_MG[unit]
    return int(d.quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


def allowance_ug(issued_fine_ug: int, allowance_bp: int) -> int:
    """Allowed loss in fine ug for an allowance in basis points (300 bp = 3%).
    Rounded up, so rounding always favours the karigar."""
    return -(-issued_fine_ug * allowance_bp // 10_000)


def ug_value_paise(ug: int, rate_paise_per_g_fine: int) -> int:
    """Value of fine gold at a stated rate per gram of fine gold, rounded half up."""
    num = ug * rate_paise_per_g_fine
    return (num + 500_000) // 1_000_000 if num >= 0 else -((-num + 500_000) // 1_000_000)
