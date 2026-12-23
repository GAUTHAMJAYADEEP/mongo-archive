"""UTC calendar-month retention boundaries and precise BSON date filters."""

import calendar
from datetime import datetime, timezone


def subtract_months(value: datetime, months: int) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("A timezone-aware reference timestamp is required")
    if type(months) is not int or months < 0:
        raise ValueError("months must be a nonnegative integer")
    value = value.astimezone(timezone.utc)
    year, month_zero = divmod(value.year * 12 + value.month - 1 - months, 12)
    month = month_zero + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    # MongoDB stores BSON dates with millisecond precision.
    return value.replace(
        year=year, month=month, day=day, microsecond=value.microsecond // 1000 * 1000
    )


def eligible_filter(date_field: str, cutoff: datetime) -> dict:
    # The range predicate can use an index; the expression excludes arrays
    # containing BSON dates, as well as missing fields, strings and numbers.
    return {
        date_field: {"$lt": cutoff},
        "$expr": {"$eq": [{"$type": f"${date_field}"}, "date"]},
    }
