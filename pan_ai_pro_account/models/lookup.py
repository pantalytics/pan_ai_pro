# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""Finding what a bill names in this Odoo: the vendor and the taxes.

The strings come from a paper anybody can write. They are compared, never
used as a pattern, and two candidates are no answer.
"""

import re
import unicodedata

from odoo.tools.sql import escape_psql

LEGAL_FORMS = {
    "ab", "ag", "as", "bv", "bvba", "co", "corp", "cv", "eurl", "gmbh", "inc", "kg", "limited",
    "llc", "llp", "ltd", "nv", "ohg", "oy", "plc", "sa", "sarl", "sas", "se", "sl", "spa", "srl",
    "ug", "vof",
}  # fmt: skip
# Bills of the same vendor that say which tax they usually carry.
RECENT_LINES = 40


def code(value):
    """A VAT number or an account number without its spaces and dots."""
    return re.sub(r"[^A-Z0-9]", "", (value or "").upper())


def vat_core(value):
    """Without the country's two letters, which half the contacts leave out."""
    return re.sub(r"^[A-Z]{2}(?=.*\d)", "", code(value))


def name_core(value):
    """A name to compare: no accents, no punctuation, no legal form."""
    value = unicodedata.normalize("NFKD", (value or "").lower())
    value = "".join(c for c in value if not unicodedata.combining(c))
    words = re.sub(r"[^\w\s]", "", value).split()
    while len(words) > 1 and words[-1] in LEGAL_FORMS:
        words.pop()
    return " ".join(words)


def account_field(env):
    """Odoo 20 renamed it."""
    Bank = env["res.partner.bank"]
    new = "sanitized_account_number"
    return new if new in Bank._fields else "sanitized_acc_number"


def _one(partners, company):
    """The one company behind these contacts: never our own, and not one that
    is archived, whose bank account may still be there."""
    found = partners.commercial_partner_id.filtered("active") - company.sudo().partner_id
    return found if len(found) == 1 else found.browse()


def vendor(company, bill):
    """(partner, how): by VAT number, bank account, then exact name."""
    env = company.env
    Partner = env["res.partner"].with_company(company)
    ours = [*Partner._check_company_domain(company)]
    vat = code(bill.vendor_vat)
    if len(vat) >= 5 and any(c.isdigit() for c in vat):
        # Odoo knows how countries write them; same number, same company.
        first = Partner._retrieve_partner(vat=vat, company=company)
        if first and vat_core(first.vat) == vat_core(vat):
            same = first | Partner.search([("vat", "=", first.vat), *ours])
            if found := _one(same, company) or _one(_named(same, bill.vendor_name), company):
                return found, "vat"
    accounts = [code(number) for number in bill.bank_accounts]
    accounts = [number for number in accounts if len(number) >= 5]
    if accounts:
        Bank = env["res.partner.bank"].with_company(company)
        banks = Bank.search(
            [(account_field(env), "in", accounts), *Bank._check_company_domain(company)]
        )
        if found := _one(banks.partner_id, company):
            return found, "bank"
    core = name_core(bill.vendor_name)
    if len(core) >= 3:
        # The longest word narrows it down in the database; the comparison is here.
        word = max(re.sub(r"[^\w\s]", " ", bill.vendor_name).split(), key=len, default="")
        near = Partner.search([("name", "ilike", escape_psql(word)), *ours], limit=500)
        if found := _one(_named(near, bill.vendor_name), company):
            return found, "name"
    return Partner.browse(), None


def _named(partners, name):
    core = name_core(name)
    return partners.filtered(lambda p: core and name_core(p.name) == core)


def orders(move, names):
    """This vendor's purchase orders with one of these numbers, ours or theirs."""
    partner = move.commercial_partner_id
    if "purchase.order" not in move.env or not (names and partner):
        return move.browse()
    return move.env["purchase.order"].search(
        [
            ("partner_id", "child_of", partner.id),
            ("company_id", "=", move.company_id.id),
            "|",
            ("name", "in", names),
            ("partner_ref", "in", names),
        ]
    )


def recent_taxes(move):
    """The taxes on this vendor's last posted bills."""
    partner = move.commercial_partner_id
    if not partner:
        return []
    lines = move.env["account.move.line"].search(
        [
            ("move_id.commercial_partner_id", "=", partner.id),
            ("move_id.move_type", "in", ("in_invoice", "in_refund")),
            ("company_id", "=", move.company_id.id),
            ("parent_state", "=", "posted"),
            ("display_type", "=", "product"),
        ],
        order="date desc, id desc",
        limit=RECENT_LINES,
    )
    return [line.tax_ids for line in lines]


class Taxes:
    """The purchase tax for a rate on the paper, for one company. `usual`:
    taxes to prefer, as a list of recordsets, the most likely first."""

    def __init__(self, company, country, usual=(), fiscal_position=None):
        self.company = company
        self.fiscal_position = fiscal_position
        self.usual = list(usual)
        Tax = company.env["account.tax"].with_company(company)
        self.all = Tax.search(
            [
                *Tax._check_company_domain(company),
                ("type_tax_use", "=", "purchase"),
                ("country_id", "=", country.id),
            ]
        )
        self.effects = {}

    def effect(self, taxes):
        """What these taxes add to a net price, in percent: 0 for a reverse
        charge, whose two halves cancel out."""
        if taxes not in self.effects:
            total = taxes.compute_all(10000.0, handle_price_include=False)
            self.effects[taxes] = round((total["total_included"] - 10000.0) / 100, 2)
        return self.effects[taxes]

    def find(self, percent, category):
        """(taxes, found). A rate nobody set up is not found; a bill without
        tax needs none, unless it says reverse charge."""
        percent = round(percent or 0.0, 2)

        def fits(taxes):
            return taxes and abs(self.effect(taxes) - percent) < 0.01

        def coded(taxes):
            field = "ubl_cii_tax_category_code"
            return field in taxes._fields and category and set(taxes.mapped(field)) == {category}

        for taxes in self.usual:
            # In this order: a category also has other companies' taxes.
            if taxes <= self.all and fits(taxes):
                return taxes, True
        default = self.company.account_purchase_tax_id
        if self.fiscal_position:
            default = self.fiscal_position.map_tax(default)
        if fits(default):
            return default, True
        candidates = self.all.filtered(fits)
        if percent == 0:
            candidates = candidates.filtered(coded)
            return candidates[:1], bool(candidates) or category not in ("AE", "K", "G")
        return (candidates.filtered(coded) or candidates)[:1], bool(candidates)
