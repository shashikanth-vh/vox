"""PRISM's number checks never crash a CAM on a figure no rounding can hold.

23 Nov 2026: a Studio CAM from 64 real documents failed after 13 minutes with
"[<class 'decimal.InvalidOperation'>]" — a 21-digit bank reference (UTR) in a statement,
indexed at crore scale and rounded, ran past Decimal's 28 digits. Such a digit run is no
amount: it is skipped, and real figures are still matched.
"""

from __future__ import annotations

from decimal import Decimal

from app import cam_eval, cam_pipeline as cp, statement_math as sm
from app.cam_pipeline import failure_text


def test_a_long_reference_number_is_skipped_not_a_crash():
    idx = cp.figure_index("UTR 402512345678901234567 credited Rs 1,20,000.50")
    assert "120000.50" in idx                              # the amount still indexed
    assert cp._indexed("12345678901234567890123456789", idx) is True
    assert cp._traced("10.5", [float("inf"), 1e30, 10.5]) is True
    assert cp._traced("10.5", [float("inf")]) is False
    huge = Decimal("123456789012345678901234567")
    assert sm._matches("123.45", [huge, Decimal("123.45")]) is True
    assert sm._matches("123.45", [huge]) is False
    assert sm._inr(huge) == str(huge)
    assert sm._inr(Decimal("18100000")) == "1,81,00,000.00"
    assert cam_eval._has_value("Revenue 181.0 lakh", float("inf"), 0.0) is False


def test_a_failure_is_said_in_words_with_where_it_stopped():
    from decimal import InvalidOperation

    msg = failure_text(InvalidOperation([InvalidOperation]), "Locking the financial dataset")
    assert "internal error (InvalidOperation)" in msg and "Locking the financial dataset" in msg
    assert "<class" not in msg and "not in your documents" in msg
    said = failure_text(RuntimeError("Sarvam refused (HTTP 429)"), "Writing sections")
    assert said.startswith("Sarvam refused (HTTP 429)") and "Writing sections" in said
