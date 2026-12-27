# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""The draft is the document's money, or the draft says that it is not.

Bills are made up here with their own arithmetic (decimals, not Odoo's), the
way vendors print them: net or tax included, rounded per line or per bill,
with discounts, returns and credit notes. Then some answers are spoiled the
way a model or a forger would.
"""

import random
from decimal import ROUND_HALF_UP, Decimal

from odoo.tests import tagged

from ..models.bill import Bill
from .common import BILL, BillCase

CENT = Decimal("0.01")
RATES = (21, 21, 21, 9, 0)


def cents(value):
    return Decimal(value).quantize(CENT, ROUND_HALF_UP)


def printed(rng):
    """A correct bill as its vendor prints it."""
    included = rng.random() < 0.25
    per_line = rng.random() < 0.3
    lines, bases, taxes = [], {}, {}
    for number in range(rng.randint(1, 6)):
        quantity = Decimal(rng.choice(["1", "1", "2", "3", "12", "0.5", "1.25", "2.333"]))
        price = Decimal(rng.randint(1, 90000)) / rng.choice([100, 100, 1000, 10000])
        discount = Decimal(rng.choice(["0", "0", "0", "10", "33.33"]))
        if number and rng.random() < 0.15:
            quantity = -quantity
        rate = rng.choice(RATES)
        amount = cents(quantity * price * (1 - discount / 100))
        if not amount:
            continue
        lines.append(
            {
                "description": f"Line {number}",
                "quantity": float(quantity),
                "unit_price": float(price),
                "discount_percent": float(discount) or None,
                "amount": float(amount),
                "tax_percent": rate,
                "tax_category": "S" if rate else "Z",
            }
        )
        bases[rate] = bases.get(rate, 0) + amount
        part = amount * rate / (100 + rate) if included else amount * rate / 100
        taxes[rate] = taxes.get(rate, 0) + (cents(part) if per_line else part)
    tax = sum((cents(value) for value in taxes.values()), Decimal(0))
    total = sum(bases.values(), Decimal(0)) + (0 if included else tax)
    if not lines or total <= 0:
        return printed(rng)
    bill = {
        **BILL,
        "lines": lines,
        "prices_include_tax": included,
        "total_untaxed": float(total - tax),
        "total_tax": float(tax),
        "total": float(total),
    }
    if rng.random() < 0.2:
        bill["document_type"] = "credit_note"
        if rng.random() < 0.5:
            for line in lines:
                line["amount"] = -line["amount"]
            for name in ("total_untaxed", "total_tax", "total"):
                bill[name] = -bill[name]
    return bill


def spoiled(rng, bill):
    """The same bill with something in the answer wrong or missing. What the
    paper says is what a total in the answer says."""
    bill = {**bill, "lines": [dict(line) for line in bill["lines"]]}
    line = rng.choice(bill["lines"])
    what = rng.choice(
        ["amount", "tax_percent", "drop", "twice", "total", "total_tax", "untaxed"]
        + ["no_rates", "no_tax", "no_untaxed", "only_total", "included", "no_lines", "sign"]
    )
    if what == "amount":
        line["amount"] = round(line["amount"] * 1.1 + 1, 2)
    elif what == "tax_percent":
        line["tax_percent"] = rng.choice([0, 9, 21, 8.1, None])
    elif what == "drop":
        bill["lines"].remove(line)
    elif what == "twice":
        bill["lines"].append(line)
    elif what in ("total", "total_tax"):
        bill[what] = round(bill[what] + rng.choice([-0.01, 0.01, 10, -10]), 2)
    elif what == "untaxed":
        bill["total_untaxed"] = round(bill["total_untaxed"] + rng.choice([-0.01, 0.01, 10]), 2)
    elif what == "no_rates":
        for one in bill["lines"]:
            one["tax_percent"] = one["tax_category"] = None
    elif what == "no_tax":
        bill["total_tax"] = None
        line["tax_percent"] = None
    elif what == "no_untaxed":
        bill["total_untaxed"] = None
        line["tax_percent"] = None
    elif what == "only_total":
        bill["total_untaxed"] = bill["total_tax"] = None
    elif what == "included":
        bill["prices_include_tax"] = not bill["prices_include_tax"]
    elif what == "no_lines":
        bill["lines"] = []
    elif what == "sign":
        line["amount"] = -line["amount"]
    return what, bill


@tagged("post_install", "-at_install")
class TestBillMoney(BillCase):
    def fill(self, answer):
        """The answer on a new draft, without the queue and the socket."""
        move = self.env["account.move"].create(
            {"move_type": "in_invoice", "journal_id": self.journal.id}
        )
        kept = move._pan_ai_scan_fill(Bill.model_validate(answer))
        return move, move._pan_ai_scan_check(kept)

    def differs(self, move, answer):
        """What the draft says otherwise than the totals on the paper."""
        found = []
        wrong_type = (move.move_type == "in_refund") != (answer["document_type"] == "credit_note")
        if wrong_type:
            found.append("type")
        for name, field in (
            ("total_untaxed", "amount_untaxed"),
            ("total_tax", "amount_tax"),
            ("total", "amount_total"),
        ):
            if answer[name] is not None and abs(abs(answer[name]) - abs(move[field])) > 0.004:
                found.append((field, answer[name], move[field]))
        return found

    def test_right_answers(self):
        """To the cent, credit notes, returns and discounts too. Of prices with
        tax included Odoo rounds each line's net, so there a cent can differ;
        then the draft says it."""
        rng = random.Random(20261226)
        for number in range(80):
            answer = printed(rng)
            with self.subTest(number=number):
                move, points = self.fill(answer)
                wrong = self.differs(move, answer)
                self.assertEqual(bool(points), bool(wrong), (points, wrong, answer))
                if answer["prices_include_tax"]:
                    self.assertLess(abs(move.amount_total - abs(answer["total"])), 0.05)
                else:
                    self.assertFalse(wrong, answer)

    def test_wrong_answers(self):
        rng = random.Random(4)
        for number in range(120):
            what, answer = spoiled(rng, printed(rng))
            with self.subTest(number=number, what=what):
                move, points = self.fill(answer)
                wrong = self.differs(move, answer)
                self.assertTrue(points or not wrong, (what, answer, wrong))

    def test_a_quantity_with_more_decimals_than_odoo_keeps(self):
        line = {**BILL["lines"][0], "quantity": 2.333, "unit_price": 30, "amount": 69.99}
        totals = {"total_untaxed": 69.99, "total_tax": 14.7, "total": 84.69}
        move, points = self.fill({**BILL, "lines": [line], **totals})
        self.assertEqual(move.invoice_line_ids.quantity, 2.33)
        self.assertEqual((move.amount_untaxed, points), (69.99, []))

    def test_the_rate_from_two_of_the_three_totals(self):
        line = {"description": "All", "amount": 100}
        for missing in ("total_untaxed", "total_tax"):
            with self.subTest(missing=missing):
                totals = {"total_untaxed": 100, "total_tax": 21, "total": 121, missing: None}
                move, points = self.fill({**BILL, "lines": [line], **totals})
                self.assertEqual(move.invoice_line_ids.tax_ids, self.tax21)
                self.assertEqual((move.amount_total, points), (121, []))

    def test_an_untaxed_amount_that_differs_is_shown(self):
        _move, points = self.fill({**BILL, "total_untaxed": 60})
        self.assertEqual(len(points), 1)
        self.assertIn("Untaxed amount on the document", points[0])
        self.assertIn("60.00", points[0])

    def test_a_line_that_is_free(self):
        free = {"description": "Free", "quantity": 1, "unit_price": 10, "discount_percent": 100}
        move, points = self.fill({**BILL, "lines": [*BILL["lines"], free]})
        self.assertEqual((move.amount_total, points), (76.25, []))
