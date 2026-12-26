# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
from odoo import fields, models
from odoo.addons.pan_ai_pro.models.res_company import SCAN_MODES


class ResCompany(models.Model):
    _inherit = "res.company"

    pan_ai_scan_receipts = fields.Selection(
        SCAN_MODES,
        string="Scan Receipts",
        required=True,
        default=lambda self: self._pan_ai_scan_default("hr_expense_extract"),
    )


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    pan_ai_scan_receipts = fields.Selection(
        related="company_id.pan_ai_scan_receipts", readonly=False, required=True
    )
