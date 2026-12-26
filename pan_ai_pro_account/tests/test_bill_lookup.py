# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""Vendor and tax: found when there is one, left when there is doubt."""

from odoo.tests import tagged

from ..models.lookup import name_core, vat_core
from .common import BILL, BillCase


@tagged("post_install", "-at_install")
class TestBillLookup(BillCase):
    def one_line(self, **line):
        percent = line.get("tax_percent") or 0
        tax = percent if line.get("tax_category") not in ("AE", "K") else 0
        return {
            "lines": [
                {**BILL["lines"][0], "quantity": 1, "unit_price": 100, "amount": 100, **line}
            ],
            "total_untaxed": 100,
            "total_tax": tax,
            "total": 100 + tax,
        }

    # ---- vendor --------------------------------------------------------------

    def test_by_vat_number_however_it_is_written(self):
        move = self.scan(vendor_vat="NL 8206.46.660.B01", vendor_name="", bank_accounts=[])
        self.assertEqual(move.partner_id, self.vendor)

    def test_by_bank_account(self):
        move = self.scan(vendor_vat="", vendor_name="Somebody")
        self.assertEqual(move.partner_id, self.vendor)

    def test_a_bank_account_of_two_vendors_is_no_match(self):
        other = self.env["res.partner"].create({"name": "Other"})
        self.bank.copy({"partner_id": other.id})
        move = self.scan(vendor_vat="", vendor_name="Somebody")
        self.assertFalse(move.partner_id)

    def test_by_name_without_the_legal_form(self):
        move = self.scan(vendor_vat="", bank_accounts=[], vendor_name="PAPIER EN ZOON B.V.")
        self.assertEqual(move.partner_id, self.vendor)

    def test_two_of_the_same_name_is_no_match(self):
        self.env["res.partner"].create({"name": "Papier en Zoon BV"})
        move = self.scan(vendor_vat="", bank_accounts=[], vendor_name="Papier en Zoon")
        self.assertFalse(move.partner_id)

    def test_part_of_a_name_or_a_pattern_is_no_match(self):
        for name in ("Papier", "%", "Papier%Zoon", "_apier en Zoon", "\\"):
            with self.subTest(name=name):
                move = self.scan(vendor_vat="", bank_accounts=[], vendor_name=name)
                self.assertFalse(move.partner_id)

    def test_a_contact_person_gives_the_company(self):
        self.bank.partner_id = self.env["res.partner"].create(
            {"name": "Jo", "parent_id": self.vendor.id, "type": "contact"}
        )
        move = self.scan(vendor_vat="", vendor_name="")
        self.assertEqual(move.partner_id, self.vendor)

    def test_our_own_company_is_never_the_vendor(self):
        self.company.partner_id.vat = "NL123456782B90"
        move = self.scan(
            vendor_vat="NL123456782B90", vendor_name=self.company.name, bank_accounts=[]
        )
        self.assertFalse(move.partner_id)

    def test_an_archived_vendor(self):
        self.vendor.active = False
        self.assertFalse(self.scan().partner_id)

    def test_nothing_is_created(self):
        before = (
            self.env["res.partner"].search_count([]),
            self.env["res.partner.bank"].search_count([]),
        )
        self.scan(vendor_vat="DE123456788", vendor_name="New GmbH", bank_accounts=["DE8937"])
        after = (
            self.env["res.partner"].search_count([]),
            self.env["res.partner.bank"].search_count([]),
        )
        self.assertEqual(before, after)

    def test_another_companys_vendor_stays_there(self):
        other = self.setup_other_company()["company"]
        self.vendor.company_id = other
        move = self.scan()
        self.assertFalse(move.partner_id)

    # ---- tax -------------------------------------------------------------------

    def test_the_vendors_usual_tax_goes_first(self):
        services = self.tax("21% services", 21)
        first = self.scan(**self.one_line())
        self.assertEqual(first.invoice_line_ids.tax_ids, self.tax21)
        first.invoice_line_ids.tax_ids = services
        first.action_post()
        second = self.scan(number="2", **self.one_line())
        self.assertEqual(second.invoice_line_ids.tax_ids, services)

    def test_the_company_default_goes_before_the_first(self):
        services = self.tax("21% services", 21)
        self.company.account_purchase_tax_id = services
        move = self.scan(**self.one_line())
        self.assertEqual(move.invoice_line_ids.tax_ids, services)

    def test_a_rate_nobody_set_up(self):
        move = self.scan(**self.one_line(tax_percent=8.1))
        self.assertFalse(move.invoice_line_ids.tax_ids)
        self.assertIn("No purchase tax found for 8.1%", self.points(move))
        move.invoice_line_ids.tax_ids = self.tax("8.1%", 8.1)
        self.assertEqual(self.points(move), [])

    def test_reverse_charge(self):
        parts = [(0, 0, {"repartition_type": "base"})] + [
            (0, 0, {"repartition_type": "tax", "factor_percent": factor}) for factor in (100, -100)
        ]
        reverse = self.tax(
            "21% reverse",
            21,
            invoice_repartition_line_ids=parts,
            refund_repartition_line_ids=parts,
        )
        line = self.one_line(tax_percent=0, tax_category="AE")
        if "ubl_cii_tax_category_code" not in reverse._fields:
            self.skipTest("Odoo does not know tax categories here")
        reverse.ubl_cii_tax_category_code = "AE"
        move = self.scan(**line)
        self.assertEqual(move.invoice_line_ids.tax_ids, reverse)
        self.assertEqual(move.amount_total, 100)
        reverse.active = False
        move = self.scan(number="2", **line)
        self.assertFalse(move.invoice_line_ids.tax_ids)
        self.assertIn("No purchase tax found for 0%", self.points(move))

    def test_no_tax_at_all(self):
        move = self.scan(**self.one_line(tax_percent=None, tax_category=None))
        self.assertFalse(move.invoice_line_ids.tax_ids)
        self.assertEqual(self.points(move), [])

    def test_a_tax_that_is_in_the_price(self):
        self.company.account_purchase_tax_id = self.tax(
            "21% incl", 21, price_include_override="tax_included"
        )
        move = self.scan(**self.one_line())
        self.assertEqual((move.amount_untaxed, move.amount_total), (100, 121))

    def test_comparing(self):
        self.assertEqual(vat_core("NL 8206.46.660.B01"), vat_core("820646660B01"))
        self.assertEqual(name_core("Café Zürich GmbH & Co. KG"), "cafe zurich")
        self.assertEqual(name_core("B.V."), "bv")
