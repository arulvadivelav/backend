from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")


def money(value: Decimal | int | str) -> Decimal:
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def calculate_earned(
    method: str,
    units: Decimal,
    rate: Decimal,
    custom_earned: Decimal | None = None,
) -> Decimal:
    if units <= 0 or rate < 0:
        raise ValueError("Units must be positive and rate cannot be negative.")
    if method == "daily" and units != Decimal("1"):
        raise ValueError("Full-day work must use exactly 1 unit.")
    if method == "hourly" and units > 24:
        raise ValueError("Hours cannot exceed 24 for a single work entry.")
    if method == "half_day" and units != Decimal("0.5"):
        raise ValueError("Half-day work must use exactly 0.5 units.")
    if method == "custom":
        if custom_earned is None:
            raise ValueError("A custom amount is required for custom work.")
        return money(custom_earned)
    if custom_earned is not None:
        raise ValueError("A custom amount is only valid for custom work.")
    return money(units * rate)


def adjustment_effect(kind: str, amount: Decimal) -> Decimal:
    if kind == "bonus":
        return amount
    if kind == "deduction":
        return -amount
    if kind == "correction":
        return amount
    raise ValueError(f"Unknown adjustment kind: {kind}")


def calculate_pending(
    earned: Decimal,
    advances: Decimal,
    deductions: Decimal,
    paid: Decimal,
    adjustments: Decimal = Decimal("0"),
) -> Decimal:
    return money(earned + adjustments - advances - deductions - paid)
