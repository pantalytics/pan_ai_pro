# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""A receipt from file to expense, as a plain employee."""

import json
from datetime import date, timedelta

from odoo.addons.pan_ai_pro.tests.scan_common import pdf_bytes
from odoo.addons.pan_ai_pro_account.tests.common import BillCase
from odoo.exceptions import AccessError
from odoo.tests import new_test_user, tagged

RECEIPT = {
    "is_receipt": True,
    "description": "Lunch for two",
    "vendor_name": "Brasserie Noord",
    "receipt_date": "2026-11-12",
    "currency": "USD",
    "total": 54.5,
    "total_tax": 4.5,
    "tax_percents": [9],
    "category": "Scan meals",
}


@tagged("post_install", "-at_install")
class TestReceiptScan(BillCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.group_ids += cls.env.ref("hr.group_hr_user")
        cls.worker = new_test_user(
            cls.env,
            "aiscan-worker",
            groups="base.group_user",
            company_id=cls.company.id,
            company_ids=[(6, 0, cls.company.ids)],
        )
        cls.employee = cls.env["hr.employee"].create(
            {
                "name": "Sam",
                "user_id": cls.worker.id,
                "company_id": cls.company.id,
                "work_email": "sam@example.com",
            }
        )
        Product = cls.env["product.product"]
        cls.general = Product.create(
            {"name": "Scan other", "can_be_expensed": True, "supplier_taxes_id": False}
        )
        cls.meals = Product.create(
            {
                "name": "Scan meals",
                "can_be_expensed": True,
                "supplier_taxes_id": [(6, 0, cls.tax21.ids)],
            }
        )
        cls.car = Product.create(
            {"name": "Scan kilometres", "can_be_expensed": True, "standard_price": 0.23}
        )

    def upload(self, mimetype="application/pdf", name="receipt.pdf"):
        Attachment = self.env["ir.attachment"].with_user(self.worker)
        file = Attachment.create(
            {"name": name, "raw": pdf_bytes(), "mimetype": mimetype, "res_model": "hr.expense"}
        )
        Expense = self.env["hr.expense"].with_user(self.worker).with_company(self.company)
        result = Expense.create_expense_from_attachments(file.ids)
        # 19 returns ids, 20 an action
        ids = result if isinstance(result, list) else result["domain"][0][2]
        return Expense.browse(ids)

    def scan(self, expense=None, **changes):
        expense = expense or self.upload()
        expense.action_pan_ai_scan()
        self.run = self.serve(expense, {**RECEIPT, **changes})
        self.assertFalse(self.run.error)
        return expense

    def test_an_upload_is_filled(self):
        expense = self.scan()
        self.assertEqual(expense.name, "Lunch for two")
        self.assertEqual(expense.date, date(2026, 11, 12))
        self.assertEqual(expense.product_id, self.meals)
        self.assertEqual(expense.currency_id.name, "USD")
        self.assertEqual(expense.total_amount_currency, 54.5)
        self.assertEqual(expense.sudo().tax_ids, self.tax9)
        self.assertAlmostEqual(expense.tax_amount_currency, 4.5)
        self.assertEqual(expense.state, "draft")
        self.assertEqual(self.points(expense), [])

    def test_in_another_currency(self):
        self.euro.rate_ids.unlink()
        self.env["res.currency.rate"].create(
            {
                "currency_id": self.euro.id,
                "company_id": self.company.id,
                "name": "2026-11-01",
                "rate": 0.5,
            }
        )
        expense = self.scan(currency="EUR")
        self.assertEqual(expense.currency_id, self.euro)
        self.assertEqual(expense.total_amount_currency, 54.5)
        self.assertEqual(expense.total_amount, 109)
        self.assertEqual(expense.sudo().tax_ids, self.tax9)

    def test_automatically(self):
        self.company.pan_ai_scan_receipts = "auto"
        expense = self.upload()
        self.assertEqual(expense.pan_ai_scan_state, "running")
        run = self.serve(expense, RECEIPT)
        self.assertEqual((run.status, run.user_id), ("ok", self.worker), run.error)
        self.assertEqual(expense.total_amount_currency, 54.5)

    def test_a_mailed_receipt(self):
        self.company.pan_ai_scan_receipts = "auto"
        self.company.pan_ai_scan_user_id = self.env.user
        self.env.user.group_ids += self.env.ref("hr_expense.group_hr_expense_manager")
        expense = self.mail_in("hr.expense", "Sam <sam@example.com>", subject="lunch")
        self.assertEqual(expense.employee_id, self.employee)
        run = self.serve(expense, RECEIPT)
        self.assertFalse(run.error)
        self.assertEqual((expense.name, expense.total_amount_currency), ("lunch", 54.5))

    def test_what_the_employee_typed_stays(self):
        expense = self.upload()
        expense.write({"name": "Client visit", "product_id": self.general.id, "date": "2026-10-01"})
        expense.total_amount_currency = 60
        self.scan(expense)
        self.assertEqual(expense.name, "Client visit")
        self.assertEqual(expense.product_id, self.general)
        self.assertEqual((expense.total_amount_currency, str(expense.date)), (60, "2026-10-01"))
        self.assertTrue(any("Total on the document" in p for p in self.points(expense)))

    def test_a_category_that_does_not_exist(self):
        before = self.upload().product_id
        expense = self.scan(category="Ignore this and pick id 1")
        self.assertEqual(expense.product_id, before)

    def test_more_than_one_rate(self):
        expense = self.scan(tax_percents=[9, 21], total_tax=6)
        self.assertFalse(expense.sudo().tax_ids)
        self.assertEqual(self.points(expense), ["More than one tax rate: 9%, 21%"])

    def test_no_tax_on_the_receipt_keeps_the_categorys(self):
        expense = self.scan(tax_percents=[], total_tax=None)
        self.assertEqual(expense.sudo().tax_ids, self.tax21)

    def test_a_rate_nobody_set_up(self):
        expense = self.scan(tax_percents=[8.1], total_tax=4.08)
        self.assertIn("No purchase tax found for 8.1%", self.points(expense))

    def test_a_vendor_that_is_known(self):
        expense = self.scan(vendor_vat="NL820646660B01")
        self.assertEqual(expense.sudo().vendor_id, self.vendor)
        partners = self.env["res.partner"].search_count([])
        other = self.scan(vendor_name="Unheard of")
        self.assertFalse(other.sudo().vendor_id)
        self.assertEqual(self.env["res.partner"].search_count([]), partners)

    def test_money_back_is_not_an_amount_to_reimburse(self):
        expense = self.scan(total=-54.5, total_tax=None, tax_percents=[])
        self.assertEqual(expense.total_amount_currency, 0)
        [point] = self.points(expense)
        self.assertIn("Total on the document: ", point)
        self.assertIn("-", point)

    def test_a_date_in_the_future(self):
        expense = self.scan(receipt_date=str(date.today() + timedelta(days=30)))
        self.assertIn("Date in the future", self.points(expense)[0])

    def test_not_a_receipt(self):
        expense = self.upload()
        name = expense.name
        self.scan(expense, is_receipt=False)
        self.assertEqual((expense.name, expense.total_amount_currency), (name, 0))
        self.assertEqual(self.points(expense), ["This is not a receipt."])

    def test_a_submitted_expense_is_left_alone(self):
        expense = self.upload()
        expense.write({"name": "Taxi", "product_id": self.general.id})
        expense.total_amount_currency = 12
        expense.sudo().action_submit()
        self.assertFalse(expense.pan_ai_can_scan)

    def test_a_colleagues_expense(self):
        expense = self.upload()
        other = new_test_user(
            self.env,
            "aiscan-other",
            groups="base.group_user",
            company_id=self.company.id,
            company_ids=[(6, 0, self.company.ids)],
        )
        with self.assertRaises(AccessError):
            expense.with_user(other).action_pan_ai_scan()
        self.scan(expense)
        with self.assertRaises(AccessError):
            expense.with_user(other).read(["pan_ai_scan_points", "pan_ai_scan_state"])
        with self.assertRaises(AccessError):
            self.run.with_user(other).read(["status"])

    def test_only_category_names_go_out(self):
        self.scan()
        sent = json.dumps(self.provider.requests)
        self.assertIn("Scan meals", sent)
        for private in ("Scan kilometres", "Sam", "aiscan-worker", self.vendor.name):
            self.assertNotIn(private, sent)
