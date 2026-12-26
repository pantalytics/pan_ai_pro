# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
from odoo import fields, models
from odoo.addons.pan_ai_pro.models.res_company import SCAN_MODES


class ResCompany(models.Model):
    _inherit = "res.company"

    pan_ai_scan_cvs = fields.Selection(
        SCAN_MODES,
        string="Scan CVs",
        required=True,
        default=lambda self: self._pan_ai_scan_default("hr_recruitment_extract"),
    )


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    pan_ai_scan_cvs = fields.Selection(
        related="company_id.pan_ai_scan_cvs", readonly=False, required=True
    )
