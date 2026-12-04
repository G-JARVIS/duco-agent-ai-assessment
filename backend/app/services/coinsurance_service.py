"""Coinsurance calculations for simulated insurance plans."""

from decimal import Decimal

from decimal import ROUND_HALF_UP

CENT = Decimal("0.01")


class CoinsuranceService:
    """Calculates member share at the configured plan rate."""

    @staticmethod
    def member_share(amount_after_deductible: Decimal, rate: Decimal) -> Decimal:
        return (amount_after_deductible * rate).quantize(
            CENT, rounding=ROUND_HALF_UP
        )
