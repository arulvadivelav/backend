from decimal import Decimal

import pytest

from backend.services import (
    adjustment_effect,
    calculate_earned,
    calculate_pending,
    money,
)


@pytest.mark.parametrize(
    ("method", "units", "rate", "custom", "expected"),
    [
        ("daily", Decimal("1"), Decimal("700"), None, Decimal("700.00")),
        ("half_day", Decimal("0.5"), Decimal("700"), None, Decimal("350.00")),
        ("hourly", Decimal("2.5"), Decimal("120"), None, Decimal("300.00")),
        ("quantity", Decimal("3"), Decimal("15.25"), None, Decimal("45.75")),
        ("custom", Decimal("1"), Decimal("0"), Decimal("333.33"), Decimal("333.33")),
    ],
)
def test_calculate_earned(method, units, rate, custom, expected):
    assert calculate_earned(method, units, rate, custom) == expected


@pytest.mark.parametrize(
    ("method", "units", "rate", "custom"),
    [
        ("daily", Decimal("1.5"), Decimal("10"), None),
        ("hourly", Decimal("24.01"), Decimal("10"), None),
        ("half_day", Decimal("1"), Decimal("10"), None),
        ("daily", Decimal("1"), Decimal("10"), Decimal("5")),
        ("custom", Decimal("1"), Decimal("10"), None),
    ],
)
def test_calculate_earned_rejects_invalid_inputs(method, units, rate, custom):
    with pytest.raises(ValueError):
        calculate_earned(method, units, rate, custom)


def test_pending_matches_mobile_ledger_formula_and_nets_reversals():
    earned = Decimal("1000")
    bonus_and_correction = adjustment_effect("bonus", Decimal("125")) + adjustment_effect(
        "correction", Decimal("-25")
    )
    deduction_adjustment = adjustment_effect("deduction", Decimal("50"))
    adjustments = bonus_and_correction + deduction_adjustment
    net_payments = Decimal("450") + Decimal("-100")

    pending = calculate_pending(
        earned=earned,
        advances=Decimal("300"),
        deductions=Decimal("75"),
        paid=net_payments,
        adjustments=adjustments,
    )

    assert pending == Decimal("325.00")


def test_money_rounds_half_up_to_cents():
    assert money("1.005") == Decimal("1.01")
