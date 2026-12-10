"""Resolve native outbox delivery times without consulting the host timezone."""

import re
from datetime import UTC, datetime, timedelta, tzinfo
from functools import cache
from time import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

_UNIT_SECONDS = {"second": 1, "minute": 60, "hour": 3600, "day": 86400, "week": 604800}
_MAX_DELAY = 120 * _UNIT_SECONDS["day"]
_RELATIVE = re.compile(r"in\s+(\d+)\s+(second|minute|hour|day|week)s?", re.I | re.ASCII)
# Require a date AND a clock. fromisoformat alone also accepts bare dates,
# arbitrary separators, and offsets such as +00:60 (normalised to +01:00).
_ISO = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:[.,]\d+)?)?"
    r"(?:Z|[+-](?:[01]\d|2[0-3])(?::?[0-5]\d)?)?",
    re.ASCII,
)
_CLOCK = re.compile(
    r"(\d{1,2})(?::(\d{2}))?(?:\s*(am|pm))?(?:\s+(\S+))?", re.I | re.ASCII
)
_known_zones = cache(available_timezones)


def _reject_explicit_zone(zone: str | None) -> None:
    if zone is not None:
        raise ValueError("--tz only applies to wall-clock times without an offset")


def delivery_zone(name: str | None) -> tzinfo:
    """Resolve an explicit, portable IANA zone for native/API scheduling."""
    if name is None:
        raise ValueError("Wall-clock delivery times require --tz (e.g. --tz UTC)")
    if name == "UTC":
        return UTC
    # Do not accept abbreviations, host-specific keys or incorrect casing,
    # even on filesystems where ZoneInfo itself accepts case-insensitive keys.
    if "/" in name and name in _known_zones():
        try:
            return ZoneInfo(name)
        except ZoneInfoNotFoundError:
            pass
    raise ValueError(f"Unknown timezone: {name!r}; use UTC or an IANA Area/Location")


def _wall_epoch(wall: datetime, tz: tzinfo) -> int:
    # PEP 495: fold=0 uses the pre-transition offset, fold=1 the post-transition
    # offset. The former gives an earlier instant in a fold, a later one in a gap.
    first = wall.replace(tzinfo=tz, fold=0).timestamp()
    second = wall.replace(tzinfo=tz, fold=1).timestamp()
    if first < second:
        raise ValueError(f"Ambiguous local time {wall} in {tz}; use an explicit offset")
    if first > second:
        raise ValueError(f"Nonexistent local time {wall} in {tz}; choose another time")
    return int(first)


def _clock_epoch(
    match: re.Match[str], zone: str | None, default_zone: str | None, now: int
) -> int:
    hours, minutes, meridiem, inline_zone = match.groups()
    if minutes is None and meridiem is None:
        raise ValueError("Time of day must include minutes or am/pm")
    if zone is not None and inline_zone is not None and inline_zone != zone:
        raise ValueError("Inline timezone conflicts with --tz")
    tz = delivery_zone(zone if zone is not None else inline_zone or default_zone)
    hour = int(hours)
    if meridiem:
        if not 1 <= hour <= 12:
            raise ValueError("Hour must be 1–12 for am/pm")
        hour = hour % 12 + (12 if meridiem.lower() == "pm" else 0)

    local_now = datetime.fromtimestamp(now, tz).replace(tzinfo=None)
    wall = local_now.replace(hour=hour, minute=int(minutes or 0), second=0)
    # Roll over a passed clock time, but don't skip a still-upcoming second
    # occurrence on a fall-back day: report the ambiguity instead.
    if wall <= local_now and wall.replace(tzinfo=tz, fold=1).timestamp() <= now:
        wall += timedelta(days=1)
    return _wall_epoch(wall, tz)


def parse_delivery(
    value: str, zone: str | None = None, *, default_zone: str | None = None
) -> int:
    """Return future Unix seconds within 120 days, or raise ValueError.

    Accept integer epoch seconds, 'in N seconds/minutes/hours/days/weeks',
    ISO date + time with offset (or with zone), and a time of day such as
    '9am' or '21:00' (today or tomorrow in the given zone). Time-of-day
    strings may include their zone inline. An explicit zone overrides the
    context default_zone; the default is ignored for zoned or absolute times.
    Zones must be UTC or qualified IANA names.
    """
    value = value.strip()
    now = int(time())
    if re.fullmatch(r"[+-]?[0-9]+", value):
        _reject_explicit_zone(zone)
        delivery = int(value)
    elif relative := _RELATIVE.fullmatch(value):
        _reject_explicit_zone(zone)
        amount, unit = relative.groups()
        delivery = now + int(amount) * _UNIT_SECONDS[unit.lower()]
    elif _ISO.fullmatch(value):
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            delivery = _wall_epoch(
                dt, delivery_zone(zone if zone is not None else default_zone)
            )
        else:
            _reject_explicit_zone(zone)
            delivery = int(dt.timestamp())
    elif clock := _CLOCK.fullmatch(value):
        delivery = _clock_epoch(clock, zone, default_zone, now)
    else:
        raise ValueError(
            "Expected Unix seconds, 'in N hours', an ISO date and time, "
            "or a clock time such as '9am America/Los_Angeles'"
        )

    if delivery <= now:
        raise ValueError("Delivery time must be in the future")
    if delivery - now > _MAX_DELAY:
        raise ValueError("Slack only allows scheduling up to 120 days in advance")
    return delivery
