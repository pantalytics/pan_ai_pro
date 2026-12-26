# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""What a scan returns for a vendor bill. Every field is optional: a paper
that does not say it is not a reason to fail."""

from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from odoo.addons.pan_ai_pro.runtime.scan_types import Amount, Day, Document, clean, text, texts

# EN 16931's VAT categories, the letters e-invoices use.
CATEGORIES = ("S", "Z", "E", "AE", "K", "G", "O")
MAX_LINES = 300


def _one_of(values, default):
    return BeforeValidator(lambda value: value if value in values else default)


class BillLine(BaseModel):
    model_config = ConfigDict(extra="ignore")

    description: text(500) = ""
    quantity: Amount = None
    unit_price: Amount = None
    discount_percent: Amount = None
    amount: Amount = Field(None, description="The line's total as printed, after discount")
    tax_percent: Amount = Field(None, description="VAT or sales tax rate of this line, 21 for 21%")
    tax_category: Annotated[
        Literal["S", "Z", "E", "AE", "K", "G", "O"] | None, _one_of(CATEGORIES, None)
    ] = Field(
        None,
        description="EN 16931 category: S standard or reduced rate, Z zero rate, E exempt, "
        "AE reverse charge, K intra-community supply, G export, O outside the scope of VAT",
    )


class Bill(Document):
    document_type: Annotated[
        Literal["bill", "credit_note", "other"],
        _one_of(("bill", "credit_note", "other"), "other"),
    ] = Field(
        "bill", description="bill: an invoice or a receipt to pay. other: anything that is neither"
    )
    several_documents: bool = Field(
        False, description="The file holds more than one separate invoice"
    )
    vendor_name: text(200) = Field("", description="The company that sends the bill")
    vendor_vat: text(40) = Field("", description="The sender's own VAT number")
    bank_accounts: texts(6, 50) = Field(
        default=[], description="IBAN or account number to pay to, without the BIC"
    )
    customer_vat: text(40) = Field("", description="VAT number of the company the bill is for")
    number: text(80) = Field("", description="The invoice number")
    bill_date: Day = Field(None, description="The invoice date")
    due_date: Day = Field(None, description="Only when printed as a date")
    currency: Annotated[str, BeforeValidator(lambda value: clean(value, 3).upper())] = Field(
        "", description="ISO 4217 code"
    )
    payment_reference: text(140) = Field(
        "", description="Structured reference to quote in the payment, when it is not the number"
    )
    purchase_orders: texts(10, 60) = Field(
        default=[], description="The buyer's purchase order numbers"
    )
    prices_include_tax: bool = Field(False, description="The line amounts include tax")
    lines: Annotated[
        list[BillLine],
        BeforeValidator(lambda value: value[:MAX_LINES] if isinstance(value, list) else []),
    ] = Field(default=[], description="Every line with an amount: shipping and surcharges too")
    total_untaxed: Amount = None
    total_tax: Amount = None
    total: Amount = Field(None, description="The amount including tax, before earlier payments")
