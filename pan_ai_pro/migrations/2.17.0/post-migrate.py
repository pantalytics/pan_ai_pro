# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""The scanning modules on a database that has their apps already.
`auto_install` only fires when a dependency gets installed, so they are
marked here, once: who removes one afterwards keeps it removed."""

from odoo import SUPERUSER_ID, api

BRIDGES = {
    "pan_ai_pro_account": "account",
    "pan_ai_pro_expense": "hr_expense",
    "pan_ai_pro_recruitment": "hr_recruitment",
}


def migrate(cr, version):
    Module = api.Environment(cr, SUPERUSER_ID, {})["ir.module.module"]
    installed = [
        ("name", "in", list(BRIDGES.values())),
        ("state", "in", ("installed", "to upgrade")),
    ]
    apps = set(Module.search(installed).mapped("name"))
    wanted = [name for name, app in BRIDGES.items() if app in apps]
    Module.search([("name", "in", wanted), ("state", "=", "uninstalled")]).button_install()
