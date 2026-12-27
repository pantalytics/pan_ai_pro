# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""The bill a test starts from, and the case the bill tests share."""

from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.addons.pan_ai_pro.tests.scan_common import ScanTools

BILL = {
    "document_type": "bill",
    "vendor_name": "Papier & Zoon B.V.",
    "vendor_vat": "NL820646660B01",
    "bank_accounts": ["NL91 ABNA 0417 1643 00"],
    "number": "2026-0042",
    "bill_date": "2026-11-03",
    "due_date": "2026-12-03",
    "currency": "EUR",
    "payment_reference": "RF18539007547034",
    "lines": [
        {
            "description": "Paper A4",
            "quantity": 10,
            "unit_price": 4.5,
            "amount": 45.0,
            "tax_percent": 21,
            "tax_category": "S",
        },
        {
            "description": "Coffee",
            "quantity": 2,
            "unit_price": 10.0,
            "amount": 20.0,
            "tax_percent": 9,
            "tax_category": "S",
        },
    ],
    "total_untaxed": 65.0,
    "total_tax": 11.25,
    "total": 76.25,
}


class BillCase(ScanTools, AccountTestInvoicingCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.company_data["company"]
        cls.journal = cls.company_data["default_journal_purchase"]
        cls.euro = cls.env.ref("base.EUR")
        cls.euro.active = True
        cls.company.vat = False
        cls.vendor = cls.env["res.partner"].create(
            {"name": "Papier en Zoon", "is_company": True, "vat": "NL820646660B01"}
        )
        cls.bank = cls.env["res.partner.bank"].create(
            {cls.account_name(): "NL91ABNA0417164300", "partner_id": cls.vendor.id}
        )
        cls.tax21 = cls.tax("21% goods", 21)
        cls.tax9 = cls.tax("9% goods", 9)

    @classmethod
    def account_name(cls):
        fields = cls.env["res.partner.bank"]._fields
        return "account_number" if "account_number" in fields else "acc_number"

    @classmethod
    def tax(cls, name, amount, **values):
        return cls.env["account.tax"].create(
            {
                "name": name,
                "amount": amount,
                "type_tax_use": "purchase",
                "company_id": cls.company.id,
                "country_id": cls.company.account_fiscal_country_id.id,
                "price_include_override": "tax_excluded",
                **values,
            }
        )

    def draft(self, **values):
        move = self.env["account.move"].create(
            {"move_type": "in_invoice", "journal_id": self.journal.id, **values}
        )
        self.attach(move)
        return move

    def scan(self, move=None, **changes):
        """A draft with a file, Scan pressed, and the model's answer."""
        move = move or self.draft()
        move.action_pan_ai_scan()
        self.run = self.serve(move, {**BILL, **changes})
        return move
