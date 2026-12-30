"""Fixes to caldav, vobject and icalendar that no call of ours can route around."""

from __future__ import annotations

from contextlib import suppress
import logging
import re
from typing import Any
import zoneinfo

from caldav.lib import vcal
from caldav.lib.python_utilities import to_normal_str
from icalendar import vText, vUri
from icalendar.parser import Contentline
from icalendar.prop import vCategory, vDatetime
from vobject import icalendar as vobject_icalendar
from vobject.base import ContentLine, backslashEscape

try:
    from icalendar.parser.ical.component import ComponentIcalParser
except ImportError:  # icalendar before 7
    ComponentIcalParser = None

_LOOSE_COMPLETED = re.compile(r"(?<=[^\n])COMPL(?=ETED(?:;VALUE=DATE)?:\d+\s)")
_SET_COOKIE = re.compile(
    r"""('set-cookie':\s*)('(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")""", re.IGNORECASE
)
# The first colon neither quoted nor escaped, where icalendar 6 starts the value.
_VALUE_START = re.compile(r'(?:\\:|"[^"]*"|[^":])*+:')
_TIMING = (
    *("DTSTART", "DTEND", "DUE", "DURATION", "COMPLETED", "TRIGGER"),
    *("RECURRENCE-ID", "RRULE", "RDATE", "EXDATE", "EXRULE"),
)
# RFC 5545 has no escape for a colon; icalendar reads one as the colon, vobject doesn't.
_ESCAPED_COLON = re.compile(r"(?<!\\)((?:\\\\)*)\\:")


class _NoSessionCookies(logging.Filter):
    """Keep the session cookies a server sets out of caldav's debug log."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Redact the Set-Cookie values in a logged header dict."""
        if isinstance(record.msg, str) and "cookie" in record.msg.lower():
            record.msg = _SET_COOKIE.sub(r"\1'<redacted>'", record.msg)
        return True


def apply() -> None:
    """Install the fixes, once per process."""
    if not getattr(vcal.fix, "ha_caldav", False):
        vcal.fix = _dated_completion_fixed(vcal.fix)
    if not getattr(vobject_icalendar.getTzid, "ha_caldav", False):
        vobject_icalendar.getTzid = _named_zones_first(vobject_icalendar.getTzid)
    zones = vobject_icalendar.TimezoneComponent
    if not getattr(zones.pickTzid, "ha_caldav", False):
        zones.pickTzid = staticmethod(_zone_keys_first(zones.pickTzid))
    # vobject before 0.9.12 reads the dates as text and escapes their commas.
    observance = vobject_icalendar.DaylightOrStandard
    observance.knownChildren.setdefault("RDATE", (0, None, None))
    text = vobject_icalendar.TextBehavior
    if not getattr(text.decode, "ha_caldav", False) and _cuts_at_commas(text):
        text.decode = _read_whole(text.decode)
    if not getattr(vText.from_ical, "ha_caldav", False) and _reads_text_apart():
        Contentline.parts = _written_values_kept(Contentline.parts)
        vText.from_ical = _read_as_shown(vText.from_ical)
        vUri.from_ical = _uri_as_written(vUri.from_ical)
        vCategory.from_ical = _categories_as_written(vCategory.from_ical)
    if vText.to_ical is not _escaped_once and _breaks_lines_at_n():
        vText.to_ical = _escaped_once
    if not getattr(vDatetime.from_ical, "ha_caldav", False):
        vDatetime.from_ical = _utc_as_written(vDatetime.from_ical)
    parser = ComponentIcalParser
    if parser is not None and not getattr(parser.parse, "ha_caldav", False):
        parser.parse = _unreadable_times_left_out(parser.parse)
    logger = logging.getLogger("caldav")
    if not any(isinstance(item, _NoSessionCookies) for item in logger.filters):
        logger.addFilter(_NoSessionCookies())


def _dated_completion_fixed(original: Any) -> Any:
    """Return caldav's fix with its COMPLETED rule kept to the property.

    caldav's rule is not anchored and rewrites the text of a DESCRIPTION too;
    a fold reads the same once unfolded (RFC 5545 3.1) and breaks the match.
    """

    def fix(event: Any) -> Any:
        text = to_normal_str(event)
        if text is not None:
            text = _LOOSE_COMPLETED.sub("COMPL\n ", text)
        return original(text)

    fix.ha_caldav = True  # type: ignore[attr-defined]
    return fix


def _named_zones_first(original: Any) -> Any:
    """Return vobject's zone lookup with IANA names resolved by zoneinfo.

    vobject keeps the first VTIMEZONE it parses under a TZID for the whole
    process, so one broken definition shifts every later object naming it.
    """

    def get_tzid(tzid: Any, smart: bool = True) -> Any:
        if tzid:
            with suppress(ValueError, zoneinfo.ZoneInfoNotFoundError):
                return zoneinfo.ZoneInfo(str(tzid))
        return original(tzid, smart)

    get_tzid.ha_caldav = True  # type: ignore[attr-defined]
    return get_tzid


def _zone_keys_first(original: Any) -> Any:
    """Return vobject's TZID choice with a zoneinfo zone named by its key.

    vobject names it by its abbreviation, such as EST, which reads back as a
    zone of that name with a fixed offset.
    """

    def pick_tzid(tzinfo: Any, allowUTC: bool = False) -> Any:
        tzid = original(tzinfo, allowUTC)
        if tzid is not None and isinstance(tzinfo, zoneinfo.ZoneInfo) and tzinfo.key:
            return tzinfo.key
        return tzid

    pick_tzid.ha_caldav = True  # type: ignore[attr-defined]
    return pick_tzid


def _cuts_at_commas(behavior: Any) -> bool:
    """Return whether vobject keeps only the text before an unescaped comma."""
    line = ContentLine("SUMMARY", [], "a,b", encoded=True)
    behavior.decode(line)
    return line.value != "a,b"


def _read_whole(original: Any) -> Any:
    """Return vobject's text decoding with a single value read whole.

    vobject 0.9.9 reads it as a list and keeps the first item, 0.9.10 reads it whole.
    """

    def decode(cls: Any, line: Any) -> None:
        encoding = str(getattr(line, "encoding_param", "") or "")
        if not line.encoded or encoding.upper() == cls.base64string:
            original.__func__(cls, line)
            return
        line.value = _unescaped(line.value)
        line.encoded = False

    decode.ha_caldav = True  # type: ignore[attr-defined]
    return classmethod(decode)


def _unescaped(value: str) -> str:
    """Return a text value with its escapes resolved as vobject resolves them."""
    value = _ESCAPED_COLON.sub(r"\1:", value)
    # vobject reads a lone backslash at the end as the text "\\eof".
    if (len(value) - len(value.rstrip("\\"))) % 2:
        value += "\\"
    return vobject_icalendar.stringToTextValues(value, listSeparator=None)[0]


_ESCAPES = r"C:\\New\\notes\"q\"\,\:%2C"


def _reads_text_apart() -> bool:
    """Return whether icalendar reads the escapes of a text unlike vobject."""
    value = Contentline(f"SUMMARY:{_ESCAPES}").parts()[2]
    return str(vText.from_ical(value)) != _unescaped(_ESCAPES)


class _Written(str):
    """A value as icalendar's parts() returns it, with the text as written."""

    written: str


def _written_values_kept(original: Any) -> Any:
    """Return icalendar's line splitter with the value as written kept alongside.

    icalendar 6 resolves the escapes of every value once there and those of a
    text again on reading it, so a text read back differs from what was written.
    """

    def parts(self: Any) -> tuple[Any, Any, Any]:
        name, params, values = original(self)
        if (start := _VALUE_START.match(self)) is None:
            return name, params, values
        kept = _Written(values)
        kept.written = self[start.end() :]
        return name, params, kept

    parts.ha_caldav = True  # type: ignore[attr-defined]
    return parts


def _read_as_shown(original: Any) -> Any:
    """Return icalendar's text reader resolving escapes once, as vobject does.

    Home Assistant shows the text vobject reads, and an edit compares it with
    the one icalendar reads.
    """

    def from_ical(cls: Any, ical: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(ical, _Written):
            return cls(_unescaped(ical.written))
        return original.__func__(cls, ical, *args, **kwargs)

    from_ical.ha_caldav = True  # type: ignore[attr-defined]
    return classmethod(from_ical)


def _uri_as_written(original: Any) -> Any:
    """Return icalendar's URI reader taking the value as written."""

    def from_ical(cls: Any, ical: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(ical, _Written):
            return cls(ical.written)
        return original.__func__(cls, ical, *args, **kwargs)

    from_ical.ha_caldav = True  # type: ignore[attr-defined]
    return classmethod(from_ical)


def _categories_as_written(original: Any) -> Any:
    """Return icalendar's category reader splitting at unescaped commas only."""

    def from_ical(ical: Any) -> Any:
        if isinstance(ical, _Written):
            return vobject_icalendar.stringToTextValues(ical.written)
        return original(ical)

    from_ical.ha_caldav = True  # type: ignore[attr-defined]
    return staticmethod(from_ical)


def _breaks_lines_at_n() -> bool:
    """Return whether icalendar writes a backslash before N as a line break."""
    return vText("C:\\New").to_ical() != b"C:\\\\New"


def _escaped_once(self: Any) -> bytes:
    """Write a text with every backslash escaped, one before N included."""
    return backslashEscape(str(self)).encode(self.encoding)


def _utc_as_written(original: Any) -> Any:
    """Return icalendar's time reader taking a UTC time as UTC beside a TZID.

    Nextcloud Tasks leaves the old TZID on a due date it writes in UTC.
    """

    def from_ical(ical: Any, timezone: Any = None) -> Any:
        if timezone is None or not str(ical).endswith("Z"):
            return original(ical, timezone)
        zone = original(ical, timezone).tzinfo
        return original(ical).astimezone(zone)

    from_ical.ha_caldav = True  # type: ignore[attr-defined]
    return staticmethod(from_ical)


def _unreadable_times_left_out(original: Any) -> Any:
    """Return icalendar's parser leaving out times it could not read.

    icalendar 7 keeps them as text, and a series with one no longer expands.
    """

    def parse(self: Any) -> Any:
        components = original(self)
        for root in components:
            for component in root.walk():
                _leave_out_text(component)
        return components

    parse.ha_caldav = True  # type: ignore[attr-defined]
    return parse


def _leave_out_text(component: Any) -> None:
    for name in _TIMING:
        held = component.get(name)
        values = held if isinstance(held, list) else [held]
        read = [value for value in values if not isinstance(value, str)]
        if len(read) == len(values):
            continue
        if name not in {broken for broken, _ in component.errors}:
            component.errors.append((name, "Not a time or rule"))
        if read:
            component[name] = read if len(read) > 1 else read[0]
        else:
            del component[name]
