# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""Confirming many bills at once, from a list, passes by the form where a
scan's points stand: Odoo's own dialog names the bills that have them."""

from odoo import api, fields, models


class ValidateAccountMove(models.TransientModel):
    _inherit = "validate.account.move"

    pan_ai_scan_move_ids = fields.Many2many(
        "account.move", string="To check", compute="_compute_pan_ai_scan_move_ids"
    )

    @api.depends("move_ids")
    def _compute_pan_ai_scan_move_ids(self):
        for wizard in self:
            bills = wizard.move_ids.filtered(lambda move: move._pan_ai_scan_open())
            wizard.pan_ai_scan_move_ids = bills.filtered("pan_ai_scan_points")
