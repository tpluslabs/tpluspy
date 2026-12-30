"""Cumulative or hourly USD totals of exported interest receipts."""

from decimal import Decimal

from pydantic import BaseModel

from tplus.model.asset_identifier import AssetIdentifier


class GrossPaymentTotals(BaseModel):
    """The protocol credit is already included in funding_received."""

    funding_paid: Decimal
    funding_received: Decimal
    protocol_funding_credit: Decimal
    borrow_interest_paid: Decimal
    borrow_interest_received: Decimal
    quote_borrow_interest_paid: Decimal
    quote_borrow_interest_received: Decimal


class PaymentTotal(BaseModel):
    """A missing gross breakdown means at least one receipt was net-only."""

    asset_id: AssetIdentifier
    sub_account: int
    bucket_start_ns: int | None
    receipt_count: int
    gross_receipt_count: int
    funding_amount: Decimal
    borrow_interest_amount: Decimal
    quote_borrow_interest_amount: Decimal
    gross: GrossPaymentTotals | None


class PaymentTotalsPage(BaseModel):
    totals: list[PaymentTotal]
    has_next_page: bool
    next_cursor: str | None
