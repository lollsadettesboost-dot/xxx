"""Normalize the timezone forms accepted by the previous bot."""
import datetime
import re
from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

OFFSET = re.compile(r'^([+-])(\d{2})(?::?(\d{2}))?$')


@lru_cache(maxsize=1)
def zone_names():
    names = {}
    for name in available_timezones():
        names.setdefault(name.casefold(), []).append(name)
    return names


def normalize_zone(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 200:
        raise ValueError('Invalid timezone.')
    value = value.strip()
    match = OFFSET.fullmatch(value)
    if match:
        hours, minutes = int(match[2]), int(match[3] or 0)
        if hours > 23 or minutes > 59:
            raise ValueError('Invalid timezone offset.')
        sign = '+' if hours == minutes == 0 else match[1]
        return f'{sign}{hours:02}:{minutes:02}'
    try:
        ZoneInfo(value)
        return value
    except ZoneInfoNotFoundError:
        matches = zone_names().get(value.casefold(), [])
        if len(matches) == 1:
            return matches[0]
        raise


def timezone_for(value):
    zone = normalize_zone(value)
    match = OFFSET.fullmatch(zone)
    if not match:
        return ZoneInfo(zone)
    minutes = int(match[2]) * 60 + int(match[3] or 0)
    return datetime.timezone(datetime.timedelta(minutes=minutes if match[1] == '+' else -minutes))
