"""Deterministic comparison against a frozen inspection specification."""

from decimal import Decimal


def weight_matches(measured: Decimal, expected: Decimal, tolerance: Decimal) -> bool:
    return abs(measured - expected) <= tolerance
