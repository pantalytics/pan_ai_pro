# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""A vendor bill filled from its PDF or photo (docs/plans/scanning.md).

Odoo creates the draft for a mail or an upload and reads e-invoices itself;
a scan fills what that left empty. It never posts, and never creates or
changes a contact or a bank account.
"""

from odoo import _, api, models
from odoo.addons.pan_ai_pro.runtime.document import SCANNABLE
from odoo.addons.pan_ai_pro.runtime.scan import dump
from odoo.fields import Command
from odoo.tools import email_normalize, float_round, format_date

from .bill import Bill, BillLine
from .lookup import Taxes, account_field, code, orders, recent_taxes, vat_core, vendor

# Vendors round their VAT per line or per bill; Odoo does one of the two.
CENTS = 0.05
PURCHASE = ("in_invoice", "in_refund", "in_receipt")


class AccountMove(models.Model):
    _name = "account.move"
    _inherit = ["account.move", "pan_ai.scan.mixin"]

    _pan_ai_scan_setting = "pan_ai_scan_bills"

    def _pan_ai_scan_open(self):
        return self.state == "draft" and self.move_type in PURCHASE

    def _pan_ai_scan_title(self):
        return _("Vendor Bill %s", self.id)

    def _pan_ai_scan_schema(self):
        return Bill

    def _pan_ai_scan_prompt(self):
        company = self.company_id
        return (
            "The document is a bill or a credit note that "
            f"{company.name} (VAT {company.vat or 'unknown'}) received. "
            "That company is the customer, never the vendor. Give each line its own tax rate. "
            "Amounts are numbers with a decimal point; on a credit note keep the printed sign."
        )

    # ---- it came in --------------------------------------------------------

    def _extend_with_attachments(self, files_data, new=False):
        """Odoo's own decoders go first. What they did not import is for us.
        True then too: Odoo 19 writes that the import failed otherwise."""
        imported = super()._extend_with_attachments(files_data, new=new)
        if not imported and any(f.get("mimetype") in SCANNABLE for f in files_data):
            return self._pan_ai_scan_auto() or imported
        return imported

    def _pan_ai_scan_wanted(self):
        return super()._pan_ai_scan_wanted() and not self.invoice_line_ids

    # ---- filling ------------------------------------------------------------

    def _pan_ai_scan_fill(self, output):
        bill = output
        kept = dump(bill)
        kept.pop("lines")
        if bill.document_type == "other":
            return kept
        bill = _complete(bill)
        first = not self.invoice_date
        self._pan_ai_scan_refund(bill)
        self._pan_ai_scan_vendor(bill)
        values = {
            "ref": bill.number,
            "invoice_date": bill.bill_date,
            "payment_reference": bill.payment_reference,
        }
        self.write({name: value for name, value in values.items() if value and not self[name]})
        if not self.invoice_line_ids:
            self._pan_ai_scan_currency(bill)
            self._pan_ai_scan_order(bill)
        if not self.invoice_line_ids:
            kept["missing_taxes"] = self._pan_ai_scan_lines(bill)
            self._pan_ai_scan_cents(bill)
        due = bill.due_date
        if first and due and self.invoice_date and due >= self.invoice_date:
            if self.invoice_date_due != due:
                # The paper's date, not the one the vendor's usual term gives.
                self.write({"invoice_payment_term_id": False, "invoice_date_due": due})
        self._pan_ai_scan_bank(bill)
        return kept

    def _pan_ai_scan_refund(self, bill):
        """A credit note, as long as nobody worked on the draft."""
        credit = bill.document_type == "credit_note" or (bill.total or 0) < 0
        untouched = not (
            self.invoice_line_ids or self.ref or self.invoice_date or self.posted_before
        )
        if credit and untouched and self.move_type == "in_invoice":
            self.move_type = "in_refund"

    def _pan_ai_scan_vendor(self, bill):
        """Only an empty vendor, or the one Odoo guessed from who mailed it:
        a bill forwarded by a colleague is not the colleague's."""
        sender = email_normalize(self.invoice_source_email or "")
        guessed = sender and sender in self.partner_id.mapped("email_normalized")
        if self.partner_id and not guessed:
            return
        partner, how = vendor(self.company_id, bill)
        if partner and (not self.partner_id or how != "name"):
            self.partner_id = partner

    def _pan_ai_scan_currency(self, bill):
        currency = self.env["res.currency"].search([("name", "=", bill.currency)])
        if bill.currency and currency and currency != self.currency_id:
            self.currency_id = currency

    def _pan_ai_scan_order(self, bill):
        """Purchase, when installed, puts the order's own lines on the bill if
        number and amount match. Only this vendor's orders: Purchase looks at
        the number alone and takes the vendor from the order."""
        names = orders(self, bill.purchase_orders).mapped("name")
        if names:
            narration = self.narration
            self._find_and_set_purchase_orders(
                names, self.partner_id.id, abs(bill.total or 0.0), from_ocr=True
            )
            if narration:
                self.narration = narration

    def _pan_ai_scan_bank(self, bill):
        """The vendor's own account that the paper names, when they have it. On
        a credit note the account is ours."""
        if self.is_inbound():
            return
        known = self._pan_ai_known_accounts(bill.bank_accounts)
        if known and self.partner_bank_id not in known:
            self.partner_bank_id = known[0]

    def _pan_ai_known_accounts(self, numbers):
        field = account_field(self.env)
        numbers = {code(number) for number in numbers or []}
        banks = self.commercial_partner_id.bank_ids | self.partner_id.bank_ids
        return banks.filtered(lambda bank: bank[field] in numbers)

    def _pan_ai_scan_lines(self, bill):
        """Create the lines; return the rates no purchase tax was found for."""
        if "document_tax_mode" in self._fields:  # Odoo 20
            self.document_tax_mode = "tax_excluded"
        lines = [line for line in bill.lines if line.amount or line.unit_price]
        whole = bill.total_tax / bill.total_untaxed * 100 if _both(bill) else None
        if not lines and (bill.total_untaxed or bill.total):
            net = bill.total_untaxed if bill.total_untaxed is not None else bill.total
            name = bill.number or bill.vendor_name
            lines = [BillLine(description=name, amount=net)]
        sign = -1 if sum(line.amount or 0 for line in lines) < 0 else 1
        taxes = Taxes(
            self.company_id, self.tax_country_id, recent_taxes(self), self.fiscal_position_id
        )
        missing, commands = [], []
        for line in lines:
            percent = line.tax_percent
            if percent is None and whole is not None:
                percent = self._pan_ai_scan_rate(taxes, whole)
            tax, found = taxes.find(percent, line.tax_category)
            price = self._pan_ai_scan_price(line, sign, percent, tax, bill)
            if not found and price["price_unit"]:
                missing.append(round(percent or 0.0, 2))
            commands.append(
                Command.create(
                    {
                        "name": line.description or bill.number or _("Bill"),
                        "tax_ids": [Command.set(tax.ids)],
                        **price,
                    }
                )
            )
        if commands:
            with self._get_edi_creation() as move:
                move.invoice_line_ids = commands
        return sorted(set(missing))

    @staticmethod
    def _pan_ai_scan_rate(taxes, whole):
        """One rate for the whole bill, worked out from its totals: the
        nearest rate that exists, because the totals are rounded."""
        rates = {taxes.effect(tax) for tax in taxes.all}
        near = min(rates, key=lambda rate: abs(rate - whole), default=None)
        return near if near is not None and abs(near - whole) < 0.1 else round(whole, 2)

    def _pan_ai_scan_price(self, line, sign, percent, tax, bill):
        """Quantity, price and discount that give the amount on the paper. When
        they do not, the amount is right and the rest is not."""
        quantity = line.quantity or 1.0
        discount = line.discount_percent or 0.0
        price = line.unit_price
        amount = 0.0 if line.amount is None and discount == 100 else line.amount
        discount = discount if 0 < discount < 100 else 0.0
        left = quantity * (1 - discount / 100)
        if amount is None:
            amount = left * price
        amount *= sign
        if quantity < 0 < amount:
            quantity, left = -quantity, -left
        if price is None or abs(abs(price * left) - abs(amount)) > max(0.02, 0.01 * abs(quantity)):
            if price is not None:
                quantity, discount, left = 1.0, 0.0, 1.0
        # Odoo keeps fewer decimals of a quantity than some papers print. The
        # amount is what counts: the price takes the difference.
        digits = self.env["decimal.precision"].precision_get("Product Unit")
        quantity = float_round(quantity, precision_digits=digits) or 1.0
        price = amount / (quantity * (1 - discount / 100))
        included = any(self._pan_ai_tax_included(one) for one in tax)
        if bill.prices_include_tax and not included:
            price /= 1 + (percent or 0.0) / 100
        elif included and not bill.prices_include_tax:
            price *= 1 + (percent or 0.0) / 100
        return {"quantity": quantity, "price_unit": price, "discount": discount}

    @staticmethod
    def _pan_ai_tax_included(tax):
        if hasattr(tax, "_is_price_included"):  # Odoo 20
            return tax._is_price_included("tax_excluded")
        return tax.price_include

    def _pan_ai_scan_cents(self, bill):
        """The vendor rounded the tax another way: their cent is the one to pay."""
        currency = self.currency_id
        if not _both(bill) or not currency.is_zero(self.amount_untaxed - abs(bill.total_untaxed)):
            return
        difference = currency.round(abs(bill.total_tax) - self.amount_tax)
        lines = self.line_ids.filtered("tax_line_id").sorted(lambda line: -abs(line.balance))
        if lines and not currency.is_zero(difference) and abs(difference) <= CENTS:
            with self._get_edi_creation():
                lines[0].amount_currency += -difference if self.is_inbound() else difference

    def _get_moves_requiring_confirmation(self):
        """From a list Odoo confirms without the form where the points stand:
        a bill that has them gets the dialog too, which names it."""
        doubtful = self.filtered(lambda move: move._pan_ai_scan_open() and move.pan_ai_scan_points)
        return super()._get_moves_requiring_confirmation() | doubtful

    # ---- what to look at ------------------------------------------------------

    @api.depends(
        "state",
        "partner_id",
        "partner_id.bank_ids",
        "partner_id.vat",
        "ref",
        "move_type",
        "invoice_date",
        "invoice_date_due",
        "currency_id",
        "amount_total",
        "amount_tax",
        "invoice_line_ids.tax_ids",
    )
    def _compute_pan_ai_scan_points(self):
        super()._compute_pan_ai_scan_points()

    def _pan_ai_scan_check(self, data):
        if data["document_type"] == "other":
            return [_("This is not a bill.")]
        points = []
        credit = data["document_type"] == "credit_note" or (data["total"] or 0) < 0
        if credit and self.move_type != "in_refund":
            points.append(_("This is a credit note."))
        elif not credit and self.move_type == "in_refund":
            points.append(_("This is a bill, not a credit note."))
        if data["several_documents"]:
            points.append(_("The file holds more than one bill."))
        if not self.partner_id:
            who = ", ".join(filter(None, (data["vendor_name"], data["vendor_vat"])))
            points.append(_("Unknown vendor: %s", who) if who else _("No vendor found."))
        elif (
            data["vendor_vat"]
            and self.partner_id.commercial_partner_id.vat
            and vat_core(data["vendor_vat"]) != vat_core(self.partner_id.commercial_partner_id.vat)
        ):
            points.append(_("Other VAT number than the vendor's: %s", data["vendor_vat"]))
        ours = self.company_id.vat
        if data["customer_vat"] and ours and vat_core(data["customer_vat"]) != vat_core(ours):
            points.append(_("Addressed to VAT number %s", data["customer_vat"]))
        # Each of them: a forger leaves the real one on the paper too.
        known = self._pan_ai_known_accounts(data["bank_accounts"])
        known = set(known.mapped(account_field(self.env)))
        unknown = [number for number in data["bank_accounts"] if code(number) not in known]
        if unknown:
            points.append(_("Bank account not known for this vendor: %s", ", ".join(unknown)))
        points += self._pan_ai_scan_check_amounts(data)
        labels = {"number": "ref", "bill_date": "invoice_date"}
        points += self._pan_ai_scan_missing(data, labels)
        points += self._pan_ai_scan_future(data["bill_date"])
        if data["due_date"] and data["due_date"] != str(self.invoice_date_due or ""):
            points.append(
                _("Due date on the document: %s", format_date(self.env, data["due_date"]))
            )
        labels |= {
            "vendor_name": "partner_id",
            "vendor_vat": "partner_id",
            "due_date": "invoice_date_due",
            "currency": "currency_id",
            "payment_reference": "payment_reference",
            "bank_accounts": "partner_bank_id",
            "lines": "invoice_line_ids",
            "total_untaxed": "amount_untaxed",
            "total_tax": "amount_tax",
            "total": "amount_total",
        }
        return points + self._pan_ai_scan_uncertain(data, labels)

    def _pan_ai_scan_check_amounts(self, data):
        points = []
        currency = self.currency_id
        if data["currency"] and data["currency"] != currency.name:
            points.append(_("Currency on the document: %s", data["currency"]))
        untaxed = self.invoice_line_ids.filtered(
            lambda line: line.display_type == "product" and not line.tax_ids
        )
        if data.get("missing_taxes") and untaxed:
            rates = ", ".join(f"{rate:g}%" for rate in data["missing_taxes"])
            points.append(_("No purchase tax found for %s", rates))
        if data["total"] is None:
            points.append(_("No total found."))
        elif not currency.is_zero(self.amount_total - abs(data["total"])):
            points.append(
                _("Total on the document: %s", self._pan_ai_scan_money(data, abs(data["total"])))
            )
        elif data["total_tax"] is not None and not currency.is_zero(
            abs(self.amount_tax) - abs(data["total_tax"])
        ):
            points.append(
                _("Tax on the document: %s", self._pan_ai_scan_money(data, abs(data["total_tax"])))
            )
        elif data["total_untaxed"] is not None and not currency.is_zero(
            self.amount_untaxed - abs(data["total_untaxed"])
        ):
            amount = self._pan_ai_scan_money(data, abs(data["total_untaxed"]))
            points.append(_("Untaxed amount on the document: %s", amount))
        return points


def _both(bill):
    return bill.total_tax is not None and bool(bill.total_untaxed)


def _complete(bill):
    """The third total when the paper gives two: it decides the tax of lines
    that name no rate."""
    net, tax, total = bill.total_untaxed, bill.total_tax, bill.total
    if total is not None and tax is None and net is not None:
        return bill.model_copy(update={"total_tax": round(total - net, 2)})
    if total is not None and net is None and tax is not None:
        return bill.model_copy(update={"total_untaxed": round(total - tax, 2)})
    return bill
