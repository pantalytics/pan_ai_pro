# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
{
    "name": "AI Pro for Accounting",
    "summary": "Vendor bills filled from their PDF or photo",
    "author": "Pantalytics",
    "website": "https://github.com/pantalytics/pan_ai_pro",
    "category": "Accounting/Accounting",
    "version": "1.0.0",
    "license": "Other proprietary",
    "depends": ["pan_ai_pro", "account"],
    "data": [
        "views/account_move_views.xml",
        "views/res_config_settings_views.xml",
    ],
    "installable": True,
    "auto_install": True,
}
