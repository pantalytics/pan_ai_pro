# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""The defaults Settings shows and the code falls back on, in one place."""

RUNS_PER_USER_PER_HOUR = 30
RETENTION_DAYS = 90
# Seconds per run, across slices (pan_ai.agent.time_limit).
TIME_LIMIT = 300
# Scans that a mail or an upload starts by itself, per day.
SCANS_PER_DAY = 500
