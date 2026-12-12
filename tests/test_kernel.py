"""Kernel properties that must never break."""
import pytest

from sonasetu.kernel import water
from sonasetu.kernel.ledger import Ledger, LedgerError
from sonasetu.kernel.tula import allocate_dust, reconcile
from sonasetu.kernel.units import allowance_ug, fine_ug
from sonasetu.perception.numbers import parse_weight


def test_fine_gold_is_exact():
    assert fine_ug(10_000, 916) == 9_160_000
    assert allowance_ug(9_160_000, 300) == 274_800


def test_ledger_needs_two_humans_and_balance():
    L = Ledger()
    L.add_party("j", "jeweller", "J")
    L.add_party("k", "karigar", "K")
    L.add_party("agent:saathi", "agent", "Saathi")
    with pytest.raises(LedgerError):
        L.append("ISSUE", "j", {}, postings=[["a", 5], ["b", -4]], required=["j", "k"])
    with pytest.raises(LedgerError):
        L.append("ISSUE", "j", {}, postings=[["a", 5], ["b", -5]], required=["j"])
    with pytest.raises(LedgerError):
        L.append("ISSUE", "j", {}, postings=[["a", 5], ["b", -5]], required=["j", "agent:saathi"])
    e = L.append("ISSUE", "j", {}, postings=[["a", 5], ["b", -5]], required=["j", "k"])
    assert not e.locked
    L.sign(e.id, "j")
    L.sign(e.id, "k")
    assert e.locked and L.verify_chain()["ok"]


def test_tampering_is_detected():
    L = Ledger()
    L.add_party("j", "jeweller", "J")
    L.append("NOTE", "j", {"x": 1})
    L.append("NOTE", "j", {"x": 2})
    L.entries[0].payload["x"] = 99
    assert not L.verify_chain()["ok"]


def test_reconcile_balanced_and_gross_error():
    import numpy as np
    A = np.array([[1, -1, -1, -1, -1]], dtype=float)
    r = reconcile(np.array([100, 60, 30, 5, 4.0]), np.array([1, 1, 1, 1, 1.0]), A, np.ones(5, bool))
    assert abs(r["x_hat"] @ A[0]) < 1e-9
    assert r["p_value"] > 0.05
    r = reconcile(np.array([100, 60, 30, 5, 14.0]), np.array([1, 1, 1, 1, 1.0]), A, np.ones(5, bool))
    assert r["p_value"] < 0.01


def test_dust_allocation_sums_exactly():
    out = allocate_dust([{"job": "a", "estimate_ug": 500_000, "sd_ug": 250_000},
                         {"job": "b", "estimate_ug": 300_000, "sd_ug": 150_000},
                         {"job": "c", "estimate_ug": 200_000, "sd_ug": 100_000}], 901_234)
    assert sum(a["credit_ug"] for a in out["allocations"]) == 901_234


@pytest.mark.parametrize("text,mg", [("12.345 g", 12345), ("1 tola", 11664), ("2 pavan", 16000),
                                     ("barah point teen chaar paanch gram", 12345), ("१२.३४५", 12345)])
def test_number_safe_parse(text, mg):
    r = parse_weight(text)
    assert r["value_mg"] == mg


def test_water_test_never_accuses():
    r = water.run_test([{"air_mg": 10_000, "displaced_mg": 562}], 916, "wire", 27, 1, None, None, False, False)
    assert r["verdict"] == "consistent"
    r = water.run_test([{"air_mg": 10_000, "displaced_mg": 952}], 916, "wire", 27, 1, None, None, False, False)
    assert r["verdict"] == "request_assay"
    assert "never changes a balance" in r["rule"]
