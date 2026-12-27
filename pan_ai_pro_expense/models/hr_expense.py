# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""An expense filled from its receipt (docs/plans/scanning.md)."""

from typing import Annotated

from pydantic import BeforeValidator, Field

from odoo import _, api, fields, models
from odoo.addons.pan_ai_pro.runtime.scan import dump
from odoo.addons.pan_ai_pro.runtime.scan_types import Amount, Day, Document, clean, number, text
from odoo.addons.pan_ai_pro_account.models.lookup import Taxes, vendor
from odoo.fields import Command

MAX_CATEGORIES = 100


def _rates(value):
    rates = [number(item) for item in value] if isinstance(value, list) else []
    return sorted({round(rate, 2) for rate in rates if rate is not None})[:10]


class Receipt(Document):
    is_receipt: bool = Field(True, description="A receipt, ticket or bill for something bought")
    description: text(120) = Field("", description="What was bought, in a few words of the receipt")
    vendor_name: text(200) = Field("", description="The shop, restaurant or company")
    vendor_vat: text(40) = Field("", description="The vendor's VAT number")
    receipt_date: Day = None
    currency: Annotated[str, BeforeValidator(lambda value: clean(value, 3).upper())] = Field(
        "", description="ISO 4217 code"
    )
    total: Amount = Field(None, description="What was paid, tax included")
    total_tax: Amount = None
    tax_percents: Annotated[list[float], BeforeValidator(_rates)] = Field(
        default=[], description="Every tax rate on the receipt, 21 for 21%"
    )
    category: text(200) = Field("", description="The listed category that fits, exactly as listed")


class HrExpense(models.Model):
    _name = "hr.expense"
    _inherit = ["hr.expense", "pan_ai.scan.mixin"]

    _pan_ai_scan_setting = "pan_ai_scan_receipts"

    def _pan_ai_scan_open(self):
        return self.state == "draft"

    def _pan_ai_scan_title(self):
        return _("Expense %s", self.id)

    def _pan_ai_scan_schema(self):
        return Receipt

    def _pan_ai_scan_prompt(self):
        names = "\n".join(f"- {product.name}" for product in self._pan_ai_scan_categories())
        return f"The document is a receipt for an expense.\nThe categories:\n{names}"

    def _pan_ai_scan_categories(self):
        """What an employee may pick, without the ones Odoo prices itself (a
        kilometre has a cost, a receipt does not)."""
        Product = self.env["product.product"].with_company(self.company_id)
        domain = [
            ("can_be_expensed", "=", True),
            *Product._check_company_domain(self.company_id),
        ]
        products = Product.search(domain, limit=MAX_CATEGORIES)
        return products.filtered(lambda p: self.company_id.currency_id.is_zero(p.standard_price))

    # ---- it came in ----------------------------------------------------------

    def _message_set_main_attachment_id(self, *args, **kwargs):
        """Every way a receipt reaches an expense ends here: an upload, a
        mail, a file in the chatter."""
        before = self.message_main_attachment_id
        result = super()._message_set_main_attachment_id(*args, **kwargs)
        if self.message_main_attachment_id != before:
            self._pan_ai_scan_auto()
        return result

    # ---- filling --------------------------------------------------------------

    def _pan_ai_scan_fill(self, output):
        receipt = output
        kept = dump(receipt)
        if not receipt.is_receipt:
            return kept
        blank = not self.total_amount_currency
        untitled = self._pan_ai_scan_untitled()
        if not self.product_id or (blank and untitled):
            self._pan_ai_scan_category(receipt)
        if untitled and (receipt.description or receipt.vendor_name):
            self.name = receipt.description or receipt.vendor_name
        today = fields.Date.context_today(self, self.create_date)
        if receipt.receipt_date and (not self.date or (blank and self.date == today)):
            self.date = receipt.receipt_date
        if not self.vendor_id:
            self.vendor_id = vendor(self.company_id, _Seller(receipt))[0]
        # Money back is not an amount to reimburse: a person decides.
        if blank and (receipt.total or 0) > 0 and not self.product_has_cost:
            self._pan_ai_scan_amount(receipt, kept)
        return kept

    def _pan_ai_scan_untitled(self):
        """No description yet, or the one Odoo 19 gives an uploaded receipt."""
        if not self.name or self.name == self.product_id.display_name:
            return True
        if not hasattr(self, "_get_untitled_expense_name"):
            return False
        return self.name.startswith(self._get_untitled_expense_name("").strip())

    def _pan_ai_scan_category(self, receipt):
        wanted = receipt.category.casefold()
        found = self._pan_ai_scan_categories().filtered(lambda p: p.name.casefold() == wanted)
        if len(found) == 1 and found != self.product_id:
            self.product_id = found

    def _pan_ai_scan_amount(self, receipt, kept):
        currency = self.env["res.currency"].search([("name", "=", receipt.currency)])
        currency = currency if receipt.currency and currency else self.currency_id
        # The currency in the same write, changed or not: that is what makes
        # Odoo take the day's rate. The amount alone gives a rate of 0.
        self.write({"currency_id": currency.id, "total_amount_currency": receipt.total})
        rates = receipt.tax_percents
        if not rates and receipt.total_tax is None:
            return  # the receipt does not say: the category's own tax stays
        tax = self.env["account.tax"]
        if len(rates) == 1:
            country = self.company_id.account_fiscal_country_id
            usual = [self.tax_ids, *self.product_id.supplier_taxes_id]
            tax, found = Taxes(self.company_id, country, usual).find(rates[0], None)
            if not found:
                kept["missing_taxes"] = rates
        self.tax_ids = [Command.set(tax.ids)]

    # ---- what to look at -------------------------------------------------------

    @api.depends("state", "date", "currency_id", "total_amount_currency", "tax_ids", "vendor_id")
    def _compute_pan_ai_scan_points(self):
        super()._compute_pan_ai_scan_points()

    def _pan_ai_scan_check(self, data):
        if not data["is_receipt"]:
            return [_("This is not a receipt.")]
        points = []
        currency = self.currency_id
        if data["currency"] and data["currency"] != currency.name:
            points.append(_("Currency on the document: %s", data["currency"]))
        if len(data["tax_percents"]) > 1 and not self.tax_ids:
            rates = ", ".join(f"{rate:g}%" for rate in data["tax_percents"])
            points.append(_("More than one tax rate: %s", rates))
        elif data.get("missing_taxes") and not self.tax_ids:
            rates = ", ".join(f"{rate:g}%" for rate in data["missing_taxes"])
            points.append(_("No purchase tax found for %s", rates))
        if data["total"] is None:
            points.append(_("No total found."))
        elif not currency.is_zero(self.total_amount_currency - data["total"]):
            points.append(
                _("Total on the document: %s", self._pan_ai_scan_money(data, data["total"]))
            )
        elif (
            data["total_tax"] is not None
            and self.tax_ids
            and abs(self.tax_amount_currency - abs(data["total_tax"])) > 0.05
        ):
            points.append(
                _("Tax on the document: %s", self._pan_ai_scan_money(data, abs(data["total_tax"])))
            )
        if data["receipt_date"] is None:
            points.append(_("No date found."))
        points += self._pan_ai_scan_future(data["receipt_date"])
        labels = {
            "description": "name",
            "vendor_name": "vendor_id",
            "vendor_vat": "vendor_id",
            "receipt_date": "date",
            "currency": "currency_id",
            "total": "total_amount_currency",
            "total_tax": "tax_amount_currency",
            "tax_percents": "tax_ids",
            "category": "product_id",
        }
        return points + self._pan_ai_scan_uncertain(data, labels)


class _Seller:
    """A receipt's vendor for the bills' lookup. No bank accounts: an employee
    may not read those, and a receipt is paid already."""

    bank_accounts = ()

    def __init__(self, receipt):
        self.vendor_name = receipt.vendor_name
        self.vendor_vat = receipt.vendor_vat
