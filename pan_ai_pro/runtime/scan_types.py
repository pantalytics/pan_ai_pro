# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""The types a scan's schema is made of. The model's answer passes through
them before anything uses it: text is one clean line of a fixed length, an
amount is a finite number, a date is a real date. What does not fit is empty,
and empty shows on the record as not found.
"""

import math
import re
import unicodedata
from datetime import date, timedelta
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

MAX_AMOUNT = 1e12


def clean(value, limit):
    if value is None or isinstance(value, (dict, list)):
        return ""
    # Control and format characters: line breaks, and the invisible ones that
    # turn text around or hide it.
    text = "".join(
        " " if unicodedata.category(c) == "Cc" else c
        for c in str(value)
        if unicodedata.category(c) not in ("Cf", "Cs", "Co")
    )
    return re.sub(r"\s+", " ", text).strip()[:limit]


def number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and abs(value) <= MAX_AMOUNT else None


def day(value):
    try:
        value = date.fromisoformat(str(value)[:10])
    except ValueError:
        return None
    return value if date(2000, 1, 1) <= value <= date.today() + timedelta(days=3650) else None


def text(limit):
    return Annotated[str, BeforeValidator(lambda value: clean(value, limit))]


def texts(count, limit):
    def tidy(value):
        items = value if isinstance(value, list) else []
        cleaned = (clean(item, limit) for item in items)
        return list(dict.fromkeys(item for item in cleaned if item))[:count]

    return Annotated[list[str], BeforeValidator(tidy)]


Amount = Annotated[float | None, BeforeValidator(number)]
Day = Annotated[date | None, BeforeValidator(day)]


class Document(BaseModel):
    """What every kind of document answers."""

    model_config = ConfigDict(extra="ignore")

    uncertain: texts(20, 40) = Field(
        default=[], description="Names of the fields above that could be read in more than one way"
    )
