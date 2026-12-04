"""Deductible calculations for simulated insurance plans."""

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

CENT = Decimal("0.01")


def _money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class DeductibleResult:
    applied: Decimal
    remaining: Decimal


class DeductibleService:
    """Applies covered expense to a plan's remaining deductible."""

    @staticmethod
    def apply(eligible_amount: Decimal, deductible_remaining: Decimal) -> DeductibleResult:
        applied = _money(min(eligible_amount, deductible_remaining))
        return DeductibleResult(
            applied=applied,
            remaining=_money(deductible_remaining - applied),
        )
