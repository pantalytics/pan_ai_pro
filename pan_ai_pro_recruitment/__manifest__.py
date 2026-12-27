# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
{
    "name": "AI Pro for Recruitment",
    "summary": "Applicants filled from their CV",
    "author": "Pantalytics",
    "website": "https://github.com/pantalytics/pan_ai_pro",
    "category": "Human Resources/Recruitment",
    "version": "1.0.1",
    "license": "Other proprietary",
    "depends": ["pan_ai_pro", "hr_recruitment"],
    "data": [
        "views/hr_applicant_views.xml",
        "views/res_config_settings_views.xml",
    ],
    "installable": True,
    "auto_install": True,
}
