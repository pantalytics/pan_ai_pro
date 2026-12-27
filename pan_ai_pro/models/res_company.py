# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""Scanning's settings, per company: how each kind of document is scanned (the
bridge modules add one `pan_ai_scan_<kind>` field each) and whose rights a
scan carries when a document came in without a person.
"""

from odoo import api, fields, models

SCAN_MODES = [
    ("no", "Do Not Scan"),
    ("manual", "On Request"),
    ("auto", "Automatically"),
]


class ResCompany(models.Model):
    _inherit = "res.company"

    pan_ai_scan_user_id = fields.Many2one(
        "res.users",
        string="Scan as",
        prefetch=False,
        domain="[('share', '=', False)]",
        help="Whose access rights a scan carries when a document came in by mail or from "
        "the website.",
    )

    @api.model
    def _pan_ai_scan_default(self, odoo_module):
        """On Request, unless Odoo's own digitization is installed: two
        readers on one draft get in each other's way."""
        module = self.env["ir.module.module"].sudo().search([("name", "=", odoo_module)], limit=1)
        return "no" if module.state in ("installed", "to install", "to upgrade") else "manual"

    @api.model_create_multi
    def create(self, vals_list):
        companies = super().create(vals_list)
        for company, vals in zip(companies, vals_list, strict=True):
            company._pan_ai_scan_set_user(vals)
        return companies

    def write(self, vals):
        result = super().write(vals)
        self._pan_ai_scan_set_user(vals)
        return result

    def _pan_ai_scan_set_user(self, vals):
        """Whoever turns Automatically on answers for the documents nobody
        uploaded, until they pick someone else."""
        user = self.env.user
        turned_on = any(
            value == "auto" and name.startswith("pan_ai_scan_") for name, value in vals.items()
        )
        if turned_on and user.active and not user.share:
            self.filtered(lambda c: not c.pan_ai_scan_user_id).pan_ai_scan_user_id = user


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    pan_ai_scan_user_id = fields.Many2one(related="company_id.pan_ai_scan_user_id", readonly=False)
