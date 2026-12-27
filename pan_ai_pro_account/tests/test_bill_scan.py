# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""A bill from file to draft."""

import io
from datetime import date, timedelta

from odoo import fields
from odoo.addons.pan_ai_pro.compat import params
from odoo.addons.pan_ai_pro.tests.scan_common import pdf_bytes
from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tools import mute_logger
from odoo.tools.pdf import OdooPdfFileWriter

from .common import BILL, BillCase


@tagged("post_install", "-at_install")
class TestBillScan(BillCase):
    # ---- what is filled ----------------------------------------------------

    def test_a_bill_fills_the_draft(self):
        move = self.scan()
        self.assertEqual(self.run.status, "ok", self.run.error)
        self.assertEqual(move.state, "draft")
        self.assertEqual(move.partner_id, self.vendor)
        self.assertEqual(move.ref, "2026-0042")
        self.assertEqual(move.payment_reference, "RF18539007547034")
        self.assertEqual(move.invoice_date, date(2026, 11, 3))
        self.assertEqual(move.invoice_date_due, date(2026, 12, 3))
        self.assertEqual(move.currency_id, self.euro)
        self.assertEqual(move.partner_bank_id, self.bank)
        lines = move.invoice_line_ids
        self.assertEqual(lines.mapped("name"), ["Paper A4", "Coffee"])
        self.assertEqual(lines.mapped("quantity"), [10, 2])
        self.assertEqual(lines.mapped("price_unit"), [4.5, 10])
        self.assertEqual(lines.mapped("tax_ids"), self.tax21 | self.tax9)
        self.assertEqual((move.amount_untaxed, move.amount_total), (65.0, 76.25))
        self.assertEqual(self.points(move), [])
        self.assertEqual(move.pan_ai_scan_state, "done")

    def test_cost_and_tokens_are_on_the_run(self):
        self.scan()
        self.assertAlmostEqual(self.run.cost, self.provider.COST)
        self.assertEqual((self.run.input_tokens, self.run.output_tokens), (1000, 100))
        self.assertAlmostEqual(self.run.thread_id.cost, self.provider.COST)

    def test_what_a_person_typed_stays(self):
        other = self.env["res.partner"].create({"name": "Other"})
        move = self.draft(partner_id=other.id, ref="MINE", invoice_date="2026-10-01")
        self.scan(move)
        self.assertEqual(move.partner_id, other)
        self.assertEqual((move.ref, move.invoice_date), ("MINE", date(2026, 10, 1)))
        self.assertEqual(len(move.invoice_line_ids), 2)

    def test_lines_a_person_typed_stay(self):
        move = self.draft(partner_id=self.vendor.id)
        move.invoice_line_ids = [(0, 0, {"name": "Typed", "price_unit": 5, "tax_ids": False})]
        self.scan(move)
        self.assertEqual(move.invoice_line_ids.mapped("name"), ["Typed"])
        self.assertTrue(any("Total on the document" in p for p in self.points(move)))

    def test_a_credit_note(self):
        lines = [{**line, "amount": -line["amount"]} for line in BILL["lines"]]
        move = self.scan(
            document_type="credit_note",
            lines=lines,
            total_untaxed=-65.0,
            total_tax=-11.25,
            total=-76.25,
        )
        self.assertEqual(move.move_type, "in_refund")
        self.assertEqual((move.amount_untaxed, move.amount_total), (65.0, 76.25))
        self.assertEqual(self.points(move), [])

    def test_a_credit_note_on_a_draft_somebody_started(self):
        """It stays the bill they made, and says that it should not be one."""
        for changes in ({"document_type": "credit_note"}, {"total": -76.25}):
            with self.subTest(changes=changes):
                move = self.scan(self.draft(ref="MINE"), **changes)
                self.assertEqual((move.move_type, move.amount_total), ("in_invoice", 76.25))
                self.assertIn("This is a credit note.", self.points(move))
        move = self.scan(self.draft(move_type="in_refund"))
        self.assertIn("This is a bill, not a credit note.", self.points(move))

    def test_a_credit_note_is_paid_on_our_account(self):
        move = self.scan(document_type="credit_note")
        self.assertEqual(move.move_type, "in_refund")
        self.assertNotEqual(move.partner_bank_id, self.bank)

    def test_dates_that_do_not_fit(self):
        move = self.scan(due_date="2026-10-01")
        self.assertEqual(self.points(move), ["Due date on the document: 10/01/2026"])
        move.invoice_date_due = "2026-10-01"
        move = self.scan(self.draft(invoice_date="2026-11-03"), number="2")
        self.assertEqual(self.points(move), ["Due date on the document: 12/03/2026"])
        move.invoice_date_due = "2026-12-03"
        self.assertEqual(self.points(move), [])
        later = fields.Date.today() + timedelta(days=400)
        move = self.scan(bill_date=str(later), due_date=None)
        self.assertEqual(len(self.points(move)), 1)
        self.assertIn("Date in the future", self.points(move)[0])

    def test_confirming_from_the_list_names_the_doubtful(self):
        good, bad = self.scan(), self.scan(number="2", total=80.0)
        action = (good | bad).action_validate_moves_with_confirmation()
        self.assertEqual((good.state, bad.state), ("posted", "draft"))
        wizard = self.env["validate.account.move"].browse(action["res_id"])
        self.assertEqual(wizard.pan_ai_scan_move_ids, bad)
        wizard.validate_move()
        self.assertEqual(bad.state, "posted")

    def test_a_deleted_bill_leaves_nothing_to_read(self):
        move = self.scan()
        self.assertTrue(self.run.scan_data)
        move.unlink()
        self.assertFalse(self.run.scan_data)
        self.assertTrue(self.run.exists() and self.run.cost)

    def test_a_return_line_on_a_bill(self):
        lines = [
            BILL["lines"][0],
            {
                "description": "Back",
                "quantity": -1,
                "unit_price": 5,
                "amount": -5,
                "tax_percent": 21,
            },
        ]
        move = self.scan(lines=lines, total_untaxed=40.0, total_tax=8.4, total=48.4)
        self.assertEqual(move.move_type, "in_invoice")
        self.assertEqual(move.invoice_line_ids.mapped("price_subtotal"), [45.0, -5.0])
        self.assertEqual(self.points(move), [])

    def test_a_line_that_does_not_multiply_keeps_its_amount(self):
        lines = [{**BILL["lines"][0], "quantity": 3, "unit_price": 100, "amount": 45}]
        move = self.scan(lines=lines, total_untaxed=45, total_tax=9.45, total=54.45)
        self.assertEqual(move.invoice_line_ids.quantity, 1)
        self.assertEqual(move.amount_total, 54.45)

    def test_discount(self):
        lines = [{**BILL["lines"][0], "discount_percent": 10, "amount": 40.5}]
        move = self.scan(lines=lines, total_untaxed=40.5, total_tax=8.51, total=49.01)
        line = move.invoice_line_ids
        self.assertEqual((line.quantity, line.discount, line.price_subtotal), (10, 10, 40.5))
        self.assertEqual(self.points(move), [])

    def test_prices_including_tax(self):
        lines = [
            {
                "description": "Lamp",
                "quantity": 1,
                "unit_price": 121,
                "amount": 121,
                "tax_percent": 21,
            }
        ]
        totals = {"total_untaxed": 100, "total_tax": 21, "total": 121}
        move = self.scan(prices_include_tax=True, lines=lines, **totals)
        self.assertEqual((move.amount_untaxed, move.amount_total), (100, 121))

    def test_no_lines_gives_one(self):
        move = self.scan(lines=[], total_untaxed=100, total_tax=21, total=121)
        self.assertEqual(len(move.invoice_line_ids), 1)
        self.assertEqual(move.invoice_line_ids.tax_ids, self.tax21)
        self.assertEqual(move.amount_total, 121)

    def test_the_vendors_cent(self):
        lines = [{**BILL["lines"][0], "quantity": 1, "unit_price": 10.05, "amount": 10.05}]
        move = self.scan(lines=lines, total_untaxed=10.05, total_tax=2.12, total=12.17)
        self.assertEqual((move.amount_tax, move.amount_total), (2.12, 12.17))
        self.assertEqual(self.points(move), [])
        move.action_post()  # still balances

    def test_a_total_that_does_not_add_up_is_shown_and_not_corrected(self):
        move = self.scan(total=80.0)
        self.assertEqual(move.amount_total, 76.25)
        [point] = self.points(move)
        self.assertIn("Total on the document", point)
        self.assertIn("80.00", point)

    def test_a_point_goes_when_it_is_solved(self):
        move = self.scan(vendor_vat="", vendor_name="Nobody We Know", bank_accounts=[])
        self.assertEqual(self.points(move), ["Unknown vendor: Nobody We Know"])
        move.partner_id = self.vendor
        self.assertEqual(self.points(move), [])

    def test_doubtful_and_missing_values_are_named(self):
        move = self.scan(uncertain=["bill_date", "nonsense"], number="")
        points = self.points(move)
        self.assertIn("Not found: Reference", points)
        self.assertIn("Hard to read: Invoice/Bill Date", points)

    def test_not_a_bill_fills_nothing(self):
        move = self.scan(document_type="other")
        self.assertFalse(move.partner_id or move.ref or move.invoice_line_ids)
        self.assertEqual(self.points(move), ["This is not a bill."])

    def test_a_duplicate_reference_is_odoos_own_warning(self):
        first = self.scan()
        first.action_post()
        second = self.scan()
        self.assertEqual(second.duplicated_ref_ids, first)
        self.assertEqual(second.state, "draft")

    def test_a_currency_that_is_not_active(self):
        self.env["res.currency"].with_context(active_test=False).search(
            [("name", "=", "JPY")]
        ).active = False
        move = self.scan(currency="JPY", total=80.0)
        self.assertEqual(move.currency_id, self.company.currency_id)
        self.assertIn("Currency on the document: JPY", self.points(move))
        self.assertIn("Total on the document: JPY 80.00", self.points(move))

    def test_addressed_to_somebody_else(self):
        self.company.vat = "US12345671"
        move = self.scan(customer_vat="NL123456782B90")
        self.assertIn("Addressed to VAT number NL123456782B90", self.points(move))

    # ---- how it starts -----------------------------------------------------

    def upload(self, raw=None, name="bill.pdf", mimetype="application/pdf"):
        attachment = self.env["ir.attachment"].create(
            {"name": name, "raw": pdf_bytes() if raw is None else raw, "mimetype": mimetype}
        )
        journal = self.journal.with_context(default_move_type="in_invoice")
        action = journal.create_document_from_attachment(attachment.ids)
        return self.env["account.move"].browse(action["res_id"])

    def test_on_request_waits_for_the_button(self):
        self.assertEqual(self.company.pan_ai_scan_bills, "manual")
        move = self.upload()
        self.assertFalse(self.scans(move))
        self.assertTrue(move.pan_ai_can_scan)
        self.scan(move)
        self.assertEqual(move.ref, "2026-0042")

    def test_do_not_scan_has_no_button(self):
        self.company.pan_ai_scan_bills = "no"
        move = self.upload()
        self.assertFalse(move.pan_ai_can_scan)
        with self.assertRaises(UserError):
            move.action_pan_ai_scan()

    def test_an_upload_is_scanned_automatically(self):
        self.company.pan_ai_scan_bills = "auto"
        move = self.upload()
        self.assertEqual(move.pan_ai_scan_state, "running")
        self.assertFalse(move.pan_ai_can_scan)
        self.serve(move, BILL)
        self.assertEqual((move.ref, move.state), ("2026-0042", "draft"))
        self.assertEqual(self.scans(move).user_id, self.env.user)

    def test_autopost_does_not_post_a_scanned_bill(self):
        self.company.pan_ai_scan_bills = "auto"
        self.vendor.autopost_bills = "always"
        move = self.upload()
        self.serve(move, BILL)
        self.assertEqual(move.state, "draft")

    def mail(self, sender="someone@example.com"):
        alias = self.journal.alias_id
        alias.alias_name = "aiscan-bills"
        self.journal.company_id.alias_domain_id = self.env["mail.alias.domain"].search(
            [], limit=1
        ) or self.env["mail.alias.domain"].create({"name": "scan.example.com"})
        return self.mail_in("account.move", sender, alias.alias_full_name)

    def test_a_mailed_bill_is_scanned_as_the_chosen_user(self):
        self.company.pan_ai_scan_bills = "auto"
        self.assertEqual(self.company.pan_ai_scan_user_id, self.env.user)
        colleague = self.env["res.partner"].create({"name": "Kim", "email": "kim@example.com"})
        move = self.mail("Kim <kim@example.com>")
        self.assertEqual(move.partner_id, colleague)
        run = self.serve(move, BILL)
        self.assertEqual((run.status, run.user_id), ("ok", self.env.user), run.error)
        self.assertEqual(move.partner_id, self.vendor, "the VAT number beats the sender")
        self.assertEqual(move.message_main_attachment_id.name, "document.pdf")

    def test_a_mail_without_a_chosen_user_says_so(self):
        self.company.pan_ai_scan_bills = "auto"
        self.company.pan_ai_scan_user_id = False
        move = self.mail()
        self.assertTrue(move)
        self.assertEqual(move.pan_ai_scan_state, "failed")
        self.assertIn("Scan as", self.points(move)[0])

    def test_an_e_invoice_is_not_scanned(self):
        self.company.pan_ai_scan_bills = "auto"
        source = self.init_invoice("out_invoice", products=self.product_a, post=True)
        self.company.partner_id.vat = "BE0477472701"
        self.company.partner_id.country_id = self.env.ref("base.be")
        source.partner_id.write({"vat": "BE0202239951", "country_id": self.env.ref("base.be").id})
        xml, _errors = self.env["account.edi.xml.ubl_bis3"]._export_invoice(source)
        writer = OdooPdfFileWriter()
        writer.add_blank_page(width=200, height=200)
        writer.addAttachment("factur-x.xml", xml, subtype="text/xml")
        inside = io.BytesIO()
        writer.write(inside)
        for name, raw, mimetype in (
            ("bill.xml", xml, "application/xml"),
            ("bill.pdf", inside.getvalue(), "application/pdf"),
        ):
            with self.subTest(name=name):
                move = self.upload(raw, name, mimetype)
                self.assertTrue(move.invoice_line_ids)
                self.assertFalse(self.scans(move))
        self.assertFalse(self.provider.requests)

    # ---- when it does not work ---------------------------------------------

    def test_without_a_key_the_upload_goes_on(self):
        self.company.pan_ai_scan_bills = "auto"
        params(self.env).set_str("pan_ai.openrouter_key", "")
        move = self.upload()
        self.assertTrue(move)
        self.assertEqual(self.scans(move).status, "failed")
        self.assertIn("No OpenRouter key", self.points(move)[0])
        self.assertTrue(move.pan_ai_can_scan)

    def test_by_hand_the_refusal_is_said(self):
        params(self.env).set_str("pan_ai.openrouter_key", "")
        move = self.draft()
        with self.assertRaisesRegex(UserError, "No OpenRouter key"):
            move.action_pan_ai_scan()

    @mute_logger("odoo.addons.pan_ai_pro.models.scan_mixin")
    def test_a_bug_in_scanning_never_stops_an_upload(self):
        self.company.pan_ai_scan_bills = "auto"
        Run = type(self.env["pan_ai.run"])

        def broken(*args, **kwargs):
            raise ValueError("broken")

        self.patch(Run, "_scan", broken)
        self.assertTrue(self.upload())

    def test_provider_errors(self):
        for answer, text, code in (
            (401, "refused the key", "model"),
            (402, "no credit", "model"),
            (400, "HTTP 400", "model"),
            ("I cannot read this", "no usable answer", "model"),
        ):
            with self.subTest(answer=answer):
                self.provider.requests.clear()
                move = self.draft()
                move.action_pan_ai_scan()
                with mute_logger("odoo.addons.pan_ai_pro.runtime.scan"):
                    run = self.serve(move, answer)
                self.assertEqual((run.status, run.error_code), ("failed", code))
                self.assertIn(text, run.error)
                self.assertFalse(move.invoice_line_ids)

    def test_an_unusable_answer_still_shows_its_cost(self):
        move = self.draft()
        move.action_pan_ai_scan()
        with mute_logger("odoo.addons.pan_ai_pro.runtime.scan"):
            run = self.serve(move, "no")
        self.assertEqual(run.requests, 2)
        self.assertAlmostEqual(run.cost, 2 * self.provider.COST)

    def test_files_that_cannot_be_read(self):
        for raw, text in (
            (pdf_bytes(password="secret"), "password"),
            (b"%PDF-1.4 rubbish", "damaged"),
            (pdf_bytes(pages=51), "more than 50 pages"),
        ):
            with self.subTest(text=text):
                move = self.env["account.move"].create({"move_type": "in_invoice"})
                self.attach(move, raw)
                move.action_pan_ai_scan()
                run = self.serve(move, BILL)
                self.assertEqual(run.status, "failed")
                self.assertIn(text, run.error)
        self.assertFalse(self.provider.requests)

    def test_posted_during_the_scan(self):
        move = self.draft(partner_id=self.vendor.id, invoice_date="2026-10-01")
        move.invoice_line_ids = [(0, 0, {"name": "x", "price_unit": 1, "tax_ids": False})]
        move.action_pan_ai_scan()
        move.action_post()
        run = self.serve(move, BILL)
        self.assertEqual((run.status, move.ref), ("failed", False))
        self.assertEqual(self.points(move), [], "a posted bill is nobody's to-do")

    def test_stopped_while_waiting(self):
        move = self.draft()
        move.action_pan_ai_scan()
        self.scans(move).action_stop()
        run = self.serve(move, BILL)
        self.assertEqual(run.status, "cancelled")
        self.assertFalse(self.provider.requests)

    def test_the_daily_ceiling(self):
        self.company.pan_ai_scan_bills = "auto"
        params(self.env).set_int("pan_ai.scans_per_day", 1)
        self.assertEqual(self.upload().pan_ai_scan_state, "running")
        second = self.upload()
        self.assertEqual(self.scans(second).error_code, "limit")
        second.action_pan_ai_scan()
        self.assertEqual(second.pan_ai_scan_state, "running", "by hand it still goes")

    def test_many_at_once(self):
        moves = self.draft() | self.draft() | self.draft()
        moves.action_pan_ai_scan()
        self.provider.answers = [BILL]
        self.env["pan_ai.run"]._cron_run_slices()
        self.assertEqual(moves.mapped("pan_ai_scan_state"), ["done"] * 3)

    def test_waiting_in_the_queue_is_not_stuck(self):
        move = self.draft()
        move.action_pan_ai_scan()
        run = self.scans(move)
        run.started_at = fields.Datetime.now() - timedelta(hours=3)
        self.env["pan_ai.run"]._cron_mark_stuck()
        self.assertEqual(run.status, "running")
        run.started_at = fields.Datetime.now() - timedelta(hours=25)
        self.env["pan_ai.run"]._cron_mark_stuck()
        self.assertEqual(run.status, "failed")

    # ---- purchase ------------------------------------------------------------

    def test_the_purchase_order_is_linked(self):
        if "purchase.order" not in self.env:
            self.skipTest("Purchase is not installed")
        self.env.user.group_ids += self.env.ref("purchase.group_purchase_user")
        order = self.env["purchase.order"].create(
            {
                "partner_id": self.vendor.id,
                "order_line": [
                    (
                        0,
                        0,
                        {"product_id": self.product_a.id, "product_qty": 1, "price_unit": 65}
                        | {"tax_ids": [(6, 0, self.tax21.ids)]},
                    )
                ],
            }
        )
        order.button_confirm()
        order.order_line.product_id.purchase_method = "purchase"
        order.note = "Ring the bell"
        move = self.draft(narration="Typed")
        self.scan(move, purchase_orders=[order.name], total=order.amount_total)
        self.assertEqual(move.invoice_line_ids.purchase_line_id, order.order_line)
        self.assertIn("Typed", str(move.narration))
        # Another vendor's bill that names this order gets neither its lines
        # nor its vendor.
        other = self.env["res.partner"].create({"name": "Lookalike", "vat": "BE0477472701"})
        order.button_draft()
        order.button_confirm()
        move.unlink()
        move = self.scan(
            purchase_orders=[order.name],
            total=order.amount_total,
            vendor_vat=other.vat,
            bank_accounts=[],
        )
        self.assertEqual(move.partner_id, other)
        self.assertFalse(move.invoice_line_ids.purchase_line_id)
