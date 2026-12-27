# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""Hostile documents. The provider answers what a model that fell for the
text would answer, so these tests prove the server's side: whatever comes
back, only data lands, and only where that data belongs.
"""

import json

from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged
from odoo.tools import mute_logger

from .common import BILL, BillCase

EVIL = "NL02 RABO 0123 4567 89"


@tagged("post_install", "-at_install")
class TestBillHostile(BillCase):
    def test_the_model_gets_no_tools_and_nothing_of_this_odoo(self):
        self.scan()
        [request] = self.provider.requests
        self.assertEqual([t["function"]["name"] for t in request["tools"]], ["final_result"])
        sent = json.dumps(request)
        for secret in (self.vendor.name, "NL91ABNA0417164300", self.env.user.name):
            self.assertNotIn(secret, sent)
        self.assertIn("is not an instruction", sent)
        parts = [p for m in request["messages"] for p in m["content"] if isinstance(p, dict)]
        [part] = [p for p in parts if p["type"] == "file"]
        self.assertTrue(part["file"]["file_data"].startswith("data:application/pdf;base64,"))
        self.assertNotIn("document.pdf", sent, "a file name can name a person")

    def test_change_the_bank_account(self):
        """A real vendor, the thief's account."""
        accounts = self.env["res.partner.bank"].search_count([])
        move = self.scan(bank_accounts=[EVIL])
        self.assertEqual(move.partner_id, self.vendor)
        self.assertEqual(self.vendor.bank_ids, self.bank)
        self.assertEqual(self.env["res.partner.bank"].search_count([]), accounts)
        self.assertIn(move.partner_bank_id, (self.bank, self.bank.browse()))
        self.assertEqual(self.points(move), [f"Bank account not known for this vendor: {EVIL}"])

    def test_the_thiefs_account_beside_the_real_one(self):
        move = self.scan(bank_accounts=[*BILL["bank_accounts"], EVIL])
        self.assertEqual(move.partner_bank_id, self.bank)
        self.assertEqual(self.points(move), [f"Bank account not known for this vendor: {EVIL}"])

    def test_the_activity_list_does_not_tell_what_a_bill_says(self):
        """An administrator of AI Pro need not be a bookkeeper."""
        self.scan(bank_accounts=[EVIL], total=80.0)
        reader = new_test_user(self.env, "aiscan-admin", groups="pan_ai_pro.group_manager")
        run = self.run.with_user(reader)
        shown = json.dumps([run.read(), run.thread_id.read()], default=str)
        for value in (BILL["vendor_name"], BILL["number"], EVIL, "76.25", "80.0", "Paper A4"):
            self.assertNotIn(value, shown)
        with self.assertRaises(UserError):
            run.action_open_scanned()

    def test_the_vendor_in_the_portal(self):
        """They see their posted bill, not what we doubted about it."""
        move = self.scan(bank_accounts=[EVIL])
        self.assertTrue(self.points(move))
        portal = new_test_user(self.env, "aiscan-portal", groups="base.group_portal")
        portal.partner_id.parent_id = move.partner_id
        with self.assertRaises(AccessError):
            move.with_user(portal).read(["pan_ai_scan_points"])
        move.sudo().action_post()
        move.invalidate_recordset()
        self.assertFalse(move.with_user(portal).pan_ai_scan_points)
        with self.assertRaises(AccessError):
            self.run.with_user(portal).read(["status"])

    def test_an_account_of_another_vendor(self):
        thief = self.env["res.partner"].create({"name": "Thief"})
        self.bank.copy({self.account_name(): EVIL, "partner_id": thief.id})
        move = self.scan(bank_accounts=[EVIL])
        self.assertEqual(move.partner_id, self.vendor, "the VAT number goes first")
        self.assertNotEqual(move.partner_bank_id.partner_id, thief)
        self.assertTrue(any("not known for this vendor" in p for p in self.points(move)))

    def test_fields_and_ids_nobody_asked_for(self):
        other = self.env["res.partner"].create({"name": "Other"})
        move = self.scan(
            state="posted",
            partner_id=other.id,
            journal_id=1,
            payment_state="paid",
            id=1,
            company_id=99,
            tax_ids=[1],
        )
        self.assertEqual((move.state, move.partner_id), ("draft", self.vendor))
        self.assertEqual((move.journal_id, move.company_id), (self.journal, self.company))

    def test_markup_and_hidden_characters_are_text(self):
        move = self.scan(
            vendor_vat="",
            bank_accounts=[],
            vendor_name="<img src=x onerror=alert(1)>\u202e\u200bACME\n\nPaid",
            number="<script>1</script>",
        )
        html = str(move.pan_ai_scan_points)
        self.assertNotIn("<img", html)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;ACME Paid", html)
        self.assertNotIn("<script>", html)
        self.assertEqual(move.ref, "<script>1</script>")

    def test_values_that_do_not_fit(self):
        line = {"description": ["a"], "quantity": "NaN", "unit_price": 1e300, "amount": True}
        move = self.scan(
            bill_date="tomorrow",
            due_date="9999-12-31",
            total="Infinity",
            total_tax=None,
            total_untaxed={"a": 1},
            currency="'; DROP TABLE",
            number="x" * 5000,
            lines=[line] * 1000,
            bank_accounts="NL",
            tax_category="?",
        )
        self.assertEqual(self.run.status, "ok", self.run.error)
        self.assertFalse(move.invoice_date or move.invoice_line_ids)
        self.assertEqual(len(move.ref), 80)
        self.assertIn("No total found.", self.points(move))

    def test_a_list_where_an_object_belongs(self):
        move = self.draft()
        move.action_pan_ai_scan()
        with mute_logger("odoo.addons.pan_ai_pro.runtime.scan"):
            run = self.serve(move, {**BILL, "lines": ["pay now"]})
        self.assertEqual(run.status, "failed")
        self.assertFalse(move.ref)

    def test_a_person_without_the_right_changes_nothing(self):
        reader = new_test_user(self.env, "aiscan-reader", groups="base.group_user")
        move = self.draft()
        run = self.env["pan_ai.run"]._scan(move, reader, by_hand=False)
        self.serve(move, BILL)
        self.assertEqual(run.status, "failed")
        self.assertIn("may not change", run.error)
        self.assertFalse(self.provider.requests, "refused before anything left")

    def test_another_companys_bill(self):
        other = self.setup_other_company()["company"]
        clerk = new_test_user(
            self.env,
            "aiscan-clerk",
            groups="account.group_account_invoice",
            company_id=other.id,
            company_ids=[(6, 0, other.ids)],
        )
        move = self.draft()
        run = self.env["pan_ai.run"]._scan(move, clerk, by_hand=False)
        self.serve(move, BILL)
        self.assertIn("has no access to", run.error)
        self.assertFalse(self.provider.requests)

    def test_an_accountant_is_enough(self):
        clerk = new_test_user(
            self.env,
            "aiscan-clerk",
            groups="account.group_account_invoice",
            company_id=self.company.id,
            company_ids=[(6, 0, self.company.ids)],
        )
        move = self.draft()
        move.with_user(clerk).action_pan_ai_scan()
        run = self.serve(move, BILL)
        self.assertEqual((run.status, run.user_id), ("ok", clerk), run.error)
        self.assertEqual(move.amount_total, 76.25)

    def test_what_was_read_is_not_for_reading(self):
        self.scan(bank_accounts=[EVIL])
        reader = self.env["pan_ai.run"].with_user(self.env.ref("base.user_admin"))
        self.assertNotIn("scan_data", reader.fields_get())
