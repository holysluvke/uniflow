"""Resolve date fragments selected by Hermes, without interpreting email bodies."""
from datetime import date, datetime, time, timedelta, timezone
from email.utils import parsedate_to_datetime
import os
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

UTC = timezone.utc


class DateIssue(ValueError):
    def __init__(self, code, field, message):
        super().__init__(message)
        self.code = code
        self.field = field

    def result(self):
        return {"sent": False, "status": "needs_clarification", "code": self.code,
                "missing": [self.field], "message": str(self)}


def now():
    return datetime.now(UTC)


def default_zone():
    return os.getenv("APP_TIMEZONE", "").strip() or "Europe/Moscow"


def _zone(value):
    name = (value or "").strip() or default_zone()
    if name.upper() in {"МСК", "MSK"}:
        name = "Europe/Moscow"
    if name.upper() in {"Z", "UTC", "GMT"}:
        return UTC
    offset = re.fullmatch(r"([+-])(\d{2}):([0-5]\d)", name)
    if offset and int(offset[2]) < 24:
        delta = timedelta(hours=int(offset[2]), minutes=int(offset[3]))
        return timezone(delta if offset[1] == "+" else -delta)
    try:
        return ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError):
        raise DateIssue("invalid_timezone", "timezone", "Уточните часовой пояс.") from None


def _local(day, clock, zone):
    naive = datetime.combine(day, clock)
    # Round-trip both folds to reject missing and ambiguous local clock times.
    choices = {}
    for fold in (0, 1):
        local = naive.replace(tzinfo=zone, fold=fold)
        utc = local.astimezone(UTC)
        if utc.astimezone(zone).replace(tzinfo=None) == naive:
            choices[utc] = local
    if len(choices) != 1:
        raise DateIssue("ambiguous_time", "time", "Уточните местное время и смещение UTC.")
    return next(iter(choices.values()))


def _resolve(text, clock, zone, header):
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return _local(date.fromisoformat(text), clock, zone)
    match = re.fullmatch(r"(\d{1,2})([./-])(\d{1,2})(?:\2(\d{4}))?", text)
    if match and match[4]:
        return _local(date(int(match[4]), int(match[3]), int(match[1])), clock, zone)

    reference = parsedate_to_datetime(header)
    if not reference or reference.utcoffset() is None:
        raise ValueError
    reference = reference.astimezone(zone)
    relative = {"сегодня": 0, "завтра": 1, "послезавтра": 2}
    if text in relative:
        return _local(reference.date() + timedelta(days=relative[text]), clock, zone)
    if match:
        month, day = int(match[3]), int(match[1])
        date(2000, month, day)  # Includes 29 February.
        for year in range(reference.year, min(10000, reference.year + 9)):
            try:
                candidate = date(year, month, day)
            except ValueError:
                continue
            if candidate < reference.date():
                continue
            local = _local(candidate, clock, zone)
            if local.astimezone(UTC) > reference.astimezone(UTC):
                return local
    raise ValueError


def resolve(day, clock, zone, header):
    if not re.fullmatch(r"(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?", clock.strip()):
        raise DateIssue("invalid_time", "time", "Уточните время в формате ЧЧ:ММ.")
    value = time(*map(int, clock.split(":")))
    try:
        result = _resolve(day.strip().lower(), value, _zone(zone), header)
        if result.astimezone(UTC) <= now():
            raise DateIssue("past_date", "date", "Указанная дата уже прошла.")
        return result.isoformat()
    except DateIssue:
        raise
    except (ValueError, TypeError, OverflowError):
        raise DateIssue("invalid_date", "date", "Уточните календарную дату и год.") from None

