"""The VTODO properties and the subtask relation core's to-do item has no room for.

Reading happens on vobject components, writing on icalendar ones, as in
:mod:`.event`.
"""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Callable, Collection
from contextlib import suppress
from datetime import UTC, date, datetime, time, timedelta
from functools import partial
from typing import Any

from homeassistant.util import dt as dt_util
from icalendar import vDDDTypes, vText

from .const import (
    ATTR_ALARMS,
    ATTR_ATTACHMENTS,
    ATTR_ATTENDEES,
    ATTR_CATEGORIES,
    ATTR_CLASSIFICATION,
    ATTR_ORGANIZER,
    ATTR_PARENT_UID,
    ATTR_PERCENT_COMPLETE,
    ATTR_PRIORITY,
    ATTR_URL,
    TODO_STATUSES,
)
from .errors import Refused
from .extras import (
    apply_extras,
    as_datetime,
    check_rule,
    date_values,
    framed_rule,
    move_onto_rule,
    parse_rule,
    read_extras,
    replace,
    replace_text,
    rule_from,
    rule_parts,
    shifted,
    start_of,
    to_utc,
)

# RFC 5545 knows four states where Home Assistant has two.
SETTLED = frozenset({"COMPLETED", "CANCELLED"})

# What a to-do shares with an event; STATUS has its own vocabulary and TRANSP
# is not a VTODO property.
_SHARED = (
    ATTR_URL,
    ATTR_CLASSIFICATION,
    ATTR_PRIORITY,
    ATTR_CATEGORIES,
    ATTR_ATTENDEES,
    ATTR_ORGANIZER,
    ATTR_ALARMS,
    ATTR_ATTACHMENTS,
)


def status_of(vtodo: Any) -> str:
    """Return the RFC 5545 status of a vobject VTODO, one without as not started."""
    holder = getattr(vtodo, "status", None)
    status = str(getattr(holder, "value", "") or "").upper()
    return status if status in TODO_STATUSES else "NEEDS-ACTION"


def parent_of(vtodo: Any) -> str | None:
    """Return the uid of the to-do a vobject VTODO is a subtask of."""
    for holder in vtodo.contents.get("related-to", []):
        kinds = (getattr(holder, "params", {}) or {}).get("RELTYPE") or ["PARENT"]
        if str(kinds[0]).upper() == "PARENT" and (uid := str(holder.value).strip()):
            return uid
    return None


def read_todo_extras(vtodo: Any, master: Any = None) -> dict[str, Any]:
    """Return what a vobject VTODO holds beyond core's item, omitting the absent.

    The parent and the rule belong to the series, so they come from its master
    when the VTODO is an override.
    """
    series = vtodo if master is None else master
    extras: dict[str, Any] = {}
    if (parent := parent_of(series)) is not None:
        extras[ATTR_PARENT_UID] = parent
    start = getattr(getattr(vtodo, "dtstart", None), "value", None)
    if isinstance(start, datetime):
        extras["start"] = dt_util.as_local(start).isoformat()
    elif isinstance(start, date):
        extras["start"] = start.isoformat()
    if (percent := getattr(vtodo, "percent_complete", None)) is not None:
        with suppress(TypeError, ValueError):
            extras[ATTR_PERCENT_COMPLETE] = int(percent.value)
    for name, source in (("location", vtodo), ("rrule", series)):
        if (holder := getattr(source, name, None)) is not None and holder.value:
            extras[name] = str(holder.value)
    shared = read_extras(vtodo)
    extras.update({key: shared[key] for key in _SHARED if key in shared})
    return extras


def _relations(vtodo: Any) -> list[Any]:
    held = vtodo.get("RELATED-TO")
    if held is None:
        return []
    return list(held) if isinstance(held, list) else [held]


def _names_parent(relation: Any) -> bool:
    # RFC 5545 3.2.15: a relation without a RELTYPE is to the parent.
    return str(relation.params.get("RELTYPE", "PARENT")).upper() == "PARENT"


def parent_uid(vtodo: Any) -> str | None:
    """Return the uid of the to-do an icalendar VTODO is a subtask of."""
    for relation in _relations(vtodo):
        if _names_parent(relation) and (uid := str(relation).strip()):
            return uid
    return None


def set_parent(vtodo: Any, uid: str | None) -> None:
    """Put a to-do under another one, or under none.

    Sibling and child relations stay as they are.
    """
    relations = _relations(vtodo)
    held = next((item for item in relations if _names_parent(item)), None)
    vtodo.pop("RELATED-TO", None)
    if uid:
        relation = vText(uid)
        if held is not None:
            relation.params = held.params
        vtodo.add("RELATED-TO", relation, encode=False)
    for relation in relations:
        if not _names_parent(relation):
            vtodo.add("RELATED-TO", relation, encode=False)


def names_slot(recurrence_id: Any, anchor: Any) -> bool:
    """Return whether a RECURRENCE-ID names the occurrence starting at the anchor."""
    if not isinstance(recurrence_id, date) or not isinstance(anchor, date):
        return False
    try:
        return to_utc(recurrence_id) == to_utc(anchor)
    except ArithmeticError, ValueError:
        return False


def counted_in(value: Any) -> Any:
    """Return a date of a series in the zone its rule counts in.

    Nextcloud Tasks writes a local time in UTC and repeats it by local time.
    """
    if isinstance(value, datetime) and str(value.tzinfo) == "UTC":
        return dt_util.as_local(value)
    return value


def closed(vtodo: Any) -> bool:
    """Return whether an icalendar VTODO is completed or canceled."""
    return str(vtodo.get("STATUS", "")).upper() in SETTLED


def status_asked(data: dict[str, Any]) -> str | None:
    """Return the status a field set asks for, the one a percentage implies included.

    A status or percentage given as None asks for none.
    """
    if "status" in data:
        return str(data["status"]) if data["status"] else None
    if (percent := data.get(ATTR_PERCENT_COMPLETE)) is None:
        return None
    if percent >= 100:
        return "COMPLETED"
    return "IN-PROCESS" if percent else "NEEDS-ACTION"


def set_status(vtodo: Any, status: str, folded: bool = False) -> None:
    """Set the status and the completion properties RFC 5545 pairs with it.

    Folded is core's view of it: a status on the side the stored one is on
    is the stored one read back, as every rename carries it.
    """
    current = str(vtodo.get("STATUS", "NEEDS-ACTION")).upper()
    if folded and (current in SETTLED) == (status in SETTLED):
        return
    vtodo["STATUS"] = status
    if status == "COMPLETED":
        if "COMPLETED" not in vtodo:
            vtodo.add("COMPLETED", datetime.now(tz=UTC))
        vtodo["PERCENT-COMPLETE"] = 100
        return
    vtodo.pop("COMPLETED", None)
    if _percent(vtodo) == 100:
        vtodo.pop("PERCENT-COMPLETE", None)


def clear_status(vtodo: Any) -> None:
    """Remove the status, which RFC 5545 3.8.1.11 leaves optional on a VTODO."""
    set_status(vtodo, "NEEDS-ACTION")
    vtodo.pop("STATUS", None)


def _percent(vtodo: Any) -> int | None:
    try:
        return int(vtodo["PERCENT-COMPLETE"])
    except KeyError, TypeError, ValueError:
        return None


def apply_fields(
    vtodo: Any,
    data: dict[str, Any],
    own_address: str | None = None,
    folded: bool = False,
    exceptions: Collection[Any] = (),
) -> list[Any]:
    """Write the named fields onto an icalendar VTODO.

    Only keys present in ``data`` are touched; an explicit None clears one.
    Exceptions of a series move with it. Returns those done on the date it was
    given, which the caller has to remove.
    """
    replaced: list[Any] = []
    span, old = _span(vtodo), _anchor(vtodo, exceptions)
    for key in ("summary", "description", "location"):
        if key in data:
            replace_text(vtodo, key, data[key] or None)
    if "start" in data:
        _set_moment(vtodo, "DTSTART", data["start"])
    if "due" in data:
        if data["due"] is not None:
            # RFC 5545 forbids DURATION alongside DUE.
            replace(vtodo, "duration", None)
        # Not through caldav's set_due, which writes onto the first component
        # that is not a timezone, event or not.
        _set_moment(vtodo, "DUE", data["due"])
        if "start" not in data:
            _start_like_due(vtodo, span[1])
            _start_with_due(vtodo, span)
    if _span(vtodo) != span:
        _check_span(vtodo)
        if None not in span and "DUE" in vtodo and _span(vtodo)[0] == span[0]:
            counted = _KEYS.index(counts_from(vtodo, exceptions))
            if old != span[counted]:
                old = counted_in(_span(vtodo)[counted])
        if "RRULE" in vtodo and "rrule" not in data:
            _check_due_days(vtodo, span, old, exceptions)
            _keep_zone(vtodo, span[0])
            move = _move_dates(vtodo, old, exceptions)
            if ("DTSTART" in vtodo) == (span[0] is not None):
                own = move
            else:
                own = _mover(counted_in(span[1]), _span(vtodo)[1])
            for exception in exceptions:
                _shift_exception(exception, move, own)
        if (
            "RRULE" in vtodo
            and "rrule" not in data
            and (anchor := _anchor(vtodo, exceptions))
        ):
            _date_until(vtodo, old, anchor)
            replace(vtodo, "rrule", framed_rule(vtodo["RRULE"], anchor))
        if (anchor := _anchor(vtodo, exceptions)) is not None:
            _retype_dates(vtodo, old, anchor)
            _include(vtodo, anchor)
            if "RECURRENCE-ID" not in vtodo:
                for exception in exceptions:
                    _retype_exception(exception, vtodo, old, anchor)
                replaced = [
                    exception
                    for exception in exceptions
                    if closed(exception)
                    and names_slot(exception["RECURRENCE-ID"].dt, anchor)
                ]
    if "rrule" in data:
        _set_rule(vtodo, data["rrule"])
    if _span(vtodo) != span:
        check_movable(vtodo)
        _move_reminders(vtodo, span)
    undated = _span(vtodo) == (None, None)
    if undated and span != (None, None) and "RRULE" in vtodo:
        raise Refused("rrule_needs_date")
    if ATTR_PERCENT_COMPLETE in data:
        replace(vtodo, "percent-complete", data[ATTR_PERCENT_COMPLETE] or None)
    if "status" in data and not data["status"]:
        clear_status(vtodo)
    elif status := status_asked(data):
        set_status(vtodo, status, folded)
    if ATTR_PARENT_UID in data:
        set_parent(vtodo, data[ATTR_PARENT_UID])
    extras = {key: data[key] for key in _SHARED if key in data}
    if extras.get(ATTR_ALARMS):
        extras[ATTR_ALARMS] = _anchored(vtodo, extras[ATTR_ALARMS])
    if extras:
        apply_extras(vtodo, extras, own_address)
    return replaced


def check_movable(vtodo: Any) -> None:
    """Refuse to move a series whose RDATE or EXRULE values don't move along."""
    if "RDATE" in vtodo:
        raise Refused("added_dates_not_kept")
    if "EXRULE" in vtodo:
        raise Refused("exclusion_rule_not_kept")


def _move_dates(
    vtodo: Any, old: Any, exceptions: Collection[Any] = ()
) -> partial[Any] | None:
    """Move the EXDATE values and UNTIL of a series along with its start.

    A rule that names its days stays on them, so only the time of day moves.
    Returns how a date of the series moves, None if it stays.
    """
    new = _anchor(vtodo, exceptions)
    if any(vtodo["RRULE"].get(part) for part in ("BYDAY", "BYMONTHDAY", "BYYEARDAY")):
        new = _on_day_of(old, new)
    move = _mover(old, new)
    if move is None:
        return None
    if _by_month(vtodo["RRULE"]):
        zone = move.keywords["zone"]
        move = partial(
            _moved_in_month, old=_day(old, zone), new=_day(new, zone), **move.keywords
        )
    values = date_values(vtodo, "EXDATE")
    if values and not any(isinstance(value, tuple) for value in values):
        vtodo.pop("EXDATE")
        for value in values:
            vtodo.add("EXDATE", vDDDTypes(move(value)))
    recur = vtodo["RRULE"]
    if until := recur.get("UNTIL"):
        with suppress(OverflowError):
            recur["UNTIL"] = [_until_moved(until[0], move)]
    return move


def _until_moved(until: Any, move: partial[Any]) -> Any:
    """Move the end of a series, by whole days if it is the end of a day."""
    end = time(23, 59, 59)
    if isinstance(until, datetime) and (
        _framed(until, move.keywords["zone"]).time() == end
    ):
        return move(until, delta=move.keywords["days"])
    return move(until)


def _include(vtodo: Any, day: Any) -> None:
    """Take a date given for an item out of the deleted dates of its series."""
    values = date_values(vtodo, "EXDATE")
    kept = [value for value in values if to_utc(start_of(value)) != to_utc(day)]
    if len(kept) != len(values):
        vtodo.pop("EXDATE")
        for value in kept:
            vtodo.add("EXDATE", vDDDTypes(value))


def _on_day_of(old: Any, new: Any) -> Any:
    """Return the time of day of a new start on the day of the old one."""
    if not isinstance(new, datetime) or not isinstance(old, datetime):
        return old
    return datetime.combine(old, _framed(new, old.tzinfo).time(), old.tzinfo)


def _mover(old: Any, new: Any) -> partial[Any] | None:
    """Return how a date of a series follows its start from old to new.

    By the wall clock of the old start, so the shift holds across DST. None if
    the dates stay.
    """
    if old is None or new is None:
        return None
    zone = getattr(old, "tzinfo", None)
    if isinstance(old, datetime) and isinstance(new, datetime):
        new = _framed(new, zone)
        delta, days = new - old.replace(tzinfo=None), new.date() - old.date()
    else:
        zone = zone or getattr(new, "tzinfo", None)
        delta = days = _day(new, zone) - _day(old, zone)
    return partial(_moved_by, delta=delta, days=days, zone=zone) if delta else None


def _framed(value: datetime, zone: Any) -> datetime:
    """Return the wall clock of a time in a zone, None for a floating one."""
    if value.tzinfo is None:
        if zone is None:
            return value
        value = value.replace(tzinfo=dt_util.get_default_time_zone())
    return (value.astimezone(zone) if zone else dt_util.as_local(value)).replace(
        tzinfo=None
    )


def _moved_by(value: Any, delta: timedelta, days: timedelta, zone: Any) -> Any:
    if not isinstance(value, datetime):
        return value + days
    return shifted(value, delta, zone)


def _by_month(recur: Any) -> bool:
    return str(recur["FREQ"][0]).upper() in ("MONTHLY", "YEARLY")


def _moved_in_month(
    value: Any, old: date, new: date, delta: timedelta, days: timedelta, zone: Any
) -> Any:
    """Move a date with the one it is on or follows, which keeps its month.

    It stays before the next one.
    """
    day = _day(value, zone)
    month = _month(day) - (day.day < old.day)
    later = month + _month(new) - _month(old)
    with suppress(ValueError):
        date_moved, following = (
            _on_month(each, new.day) for each in (later, later + 1)
        )
        past = min(day - _on_month(month, old.day), following - date_moved - _ONE_DAY)
        more = date_moved + past - day - days
        delta, days = delta + more, days + more
    return _moved_by(value, delta, days, zone)


def _month(day: date) -> int:
    return day.year * 12 + day.month - 1


def _on_month(month: int, day: int) -> date:
    year, number = month // 12, month % 12 + 1
    return date(year, number, min(day, monthrange(year, number)[1]))


def _shift_exception(
    component: Any,
    move: Callable[[Any], Any] | None,
    own: Callable[[Any], Any] | None,
) -> None:
    """Move an exception with its series: the occurrence it names by move.

    Its own dates move by own, which differs once the series counts from
    the other one of its start and due.
    """
    for key, by in (("RECURRENCE-ID", move), ("DTSTART", own), ("DUE", own)):
        if key in component and by is not None:
            _rewrite(component, key, by(component[key].dt))


def _rewrite(component: Any, key: str, value: Any) -> None:
    """Replace a date, keeping its parameters while it keeps its form."""
    held = component[key]
    params = held.params
    same = isinstance(held.dt, datetime) == isinstance(value, datetime) and str(
        getattr(held.dt, "tzinfo", None)
    ) == str(getattr(value, "tzinfo", None))
    del component[key]
    component.add(key, value)
    if same:
        component[key].params = params
    elif "RANGE" in params:
        component[key].params["RANGE"] = params["RANGE"]


def _retype_exception(component: Any, vtodo: Any, old: Any, anchor: date) -> None:
    """RFC 5545 3.8.4.4: a RECURRENCE-ID takes the value type of the start.

    The dates of the exception follow the series as its EXDATE values do.
    """
    if old is None or isinstance(old, datetime) == isinstance(anchor, datetime):
        return
    for key in ("RECURRENCE-ID", "DTSTART", "DUE"):
        target = vtodo[key].dt if key in vtodo else anchor
        if key in component and isinstance(component[key].dt, datetime) != isinstance(
            target, datetime
        ):
            _rewrite(component, key, _retyped(component[key].dt, old, target))


def _date_until(vtodo: Any, old: Any, anchor: Any) -> None:
    """Read the UTC UNTIL of a timed series made whole-day on the series' days."""
    until = vtodo["RRULE"].get("UNTIL")
    if (
        isinstance(anchor, datetime)
        or not isinstance(old, datetime)
        or not until
        or not isinstance(until[0], datetime)
    ):
        return
    vtodo["RRULE"]["UNTIL"] = [_day(until[0], old.tzinfo)]


def _start_like_due(vtodo: Any, old_due: Any) -> None:
    """Give the start the value type the due took, as RFC 5545 3.8.2.3 asks.

    Core's to-do dialog has no start to change along with the due.
    """
    if "DTSTART" not in vtodo or "DUE" not in vtodo:
        return
    start, due = vtodo["DTSTART"].dt, vtodo["DUE"].dt
    timed = isinstance(due, datetime)
    if isinstance(start, datetime) == timed or (
        old_due is not None and isinstance(old_due, datetime) == timed
    ):
        return
    if timed:
        replace(vtodo, "dtstart", datetime.combine(start, time.min, due.tzinfo))
    else:
        replace(vtodo, "dtstart", counted_in(start).date())


def _start_with_due(vtodo: Any, span: tuple[Any, ...]) -> None:
    """Move a start that is the due date itself, or would come after the new one.

    Core's to-do dialog shows only the due date. Apple Reminders stores one
    moment as both, and Nextcloud Tasks keeps the distance the same way.
    """
    start, old = span
    if start is None or "DTSTART" not in vtodo or "DUE" not in vtodo:
        return
    due = vtodo["DUE"].dt
    if old is not None and to_utc(start) == to_utc(old):
        _set_moment(vtodo, "DTSTART", due)
    elif to_utc(due) < to_utc(vtodo["DTSTART"].dt):
        move = _mover(counted_in(old), due)
        _set_moment(vtodo, "DTSTART", move(vtodo["DTSTART"].dt) if move else due)


def _move_reminders(vtodo: Any, span: tuple[Any, ...]) -> None:
    """Move a reminder set to the time of the due date or start along with it.

    Apple Reminders stores its reminder as a fixed time.
    """
    for alarm in vtodo.walk("VALARM"):
        trigger = alarm.get("TRIGGER")
        at = getattr(trigger, "dt", None)
        if not isinstance(at, datetime):
            continue
        for key, old in (("DUE", span[1]), ("DTSTART", span[0])):
            wall = dt_util.as_local(at)
            whole = not isinstance(old, datetime)
            if wall.date() == old if whole else to_utc(old) == to_utc(at):
                if key in vtodo:
                    new = vtodo[key].dt
                    if whole or not isinstance(new, datetime):
                        new = wall.replace(year=new.year, month=new.month, day=new.day)
                    trigger.dt = to_utc(new).astimezone(at.tzinfo)
                break


_KEYS = ("DTSTART", "DUE")
_DAY_PARTS = (
    "BYDAY",
    "BYMONTH",
    "BYMONTHDAY",
    "BYSETPOS",
    "BYWEEKNO",
    "BYYEARDAY",
)
_SHORTEST_MONTH = 28
_ONE_DAY = timedelta(days=1)


def _check_due_days(
    vtodo: Any, span: tuple[Any, ...], old: Any, exceptions: Collection[Any]
) -> None:
    """Refuse to add or clear a start that changes the days a series is due on."""
    start, due = _span(vtodo)
    if (span[0] is None) == (start is None) or due is None:
        return
    if old == span[1] if start is None else counts_from(vtodo, exceptions) == "DUE":
        return
    counted, last = _day(span[0] if start is None else start, None), _day(due, None)
    recur = vtodo["RRULE"]
    if counted != last and (
        any(recur.get(part) for part in _DAY_PARTS)
        or (
            _by_month(recur)
            and (
                (counted.year, counted.month) != (last.year, last.month)
                or last.day > _SHORTEST_MONTH
            )
        )
    ):
        raise Refused("due_days_not_kept")


def _keep_zone(vtodo: Any, start: Any) -> None:
    """Keep a series whose start was cleared in the zone it repeats in.

    Nextcloud Tasks writes a due date in UTC beside the start of another app.
    """
    zone = getattr(start, "tzinfo", None)
    if zone is None or "DTSTART" in vtodo or "DUE" not in vtodo:
        return
    due = vtodo["DUE"].dt
    if getattr(due, "tzinfo", None) is not None:
        replace(vtodo, "due", due.astimezone(zone))


def _day(value: Any, zone: Any) -> date:
    if not isinstance(value, datetime):
        return value
    if value.tzinfo is None:
        return value.date()
    return value.astimezone(zone).date() if zone else dt_util.as_local(value).date()


def _set_moment(vtodo: Any, name: str, value: Any) -> None:
    """Write a time in the zone, or the floating form, already stored.

    That of the other date where this one is new. Core hands every time back
    in its own zone.
    """
    if value is None:
        vtodo.pop(name, None)
        return
    other = "DUE" if name == "DTSTART" else "DTSTART"
    old = next((vtodo[key].dt for key in (name, other) if key in vtodo), None)
    if isinstance(old, datetime) and isinstance(value, datetime):
        if name in vtodo and to_utc(old) == to_utc(value):
            return
        if old.tzinfo is None:
            value = dt_util.as_local(value).replace(tzinfo=None)
        elif str(value.tzinfo) != str(old.tzinfo):
            value = value.astimezone(old.tzinfo)
    replace(vtodo, name, value)


def _span(vtodo: Any) -> tuple[Any, ...]:
    return tuple(vtodo[key].dt if key in vtodo else None for key in _KEYS)


def _check_span(vtodo: Any) -> None:
    """RFC 5545: DUE is later in time than DTSTART, and shares its value type.

    Another client may have set a DTSTART that core never shows, hence the
    start in the refusal.
    """
    if "DTSTART" not in vtodo or "DUE" not in vtodo:
        return
    start, due = vtodo["DTSTART"].dt, vtodo["DUE"].dt
    if isinstance(start, datetime) != isinstance(due, datetime):
        raise Refused("mixed_start_and_due", start=_written_out(start))
    if to_utc(due) < to_utc(start):
        raise Refused("due_before_start", start=_written_out(start))


def _written_out(value: date | datetime) -> str:
    if not isinstance(value, datetime):
        return value.isoformat()
    shown = dt_util.as_local(value) if value.tzinfo is not None else value
    return shown.strftime("%Y-%m-%d %H:%M")


def _retype_dates(vtodo: Any, old: Any, anchor: date) -> None:
    """RFC 5545 3.8.5.1: EXDATE takes the value type of the start."""
    timed = isinstance(anchor, datetime)
    if old is None or isinstance(old, datetime) == timed:
        return
    values = date_values(vtodo, "EXDATE")
    if not values or any(isinstance(value, tuple) for value in values):
        return
    retyped = [_retyped(value, old, anchor) for value in values]
    vtodo.pop("EXDATE")
    for value in retyped:
        vtodo.add("EXDATE", vDDDTypes(value))


def _retyped(value: Any, old: Any, anchor: date) -> Any:
    """Return a date of a series in the value type of its new start."""
    if isinstance(anchor, datetime) and not isinstance(value, datetime):
        return datetime.combine(value, anchor.time(), tzinfo=anchor.tzinfo)
    if not isinstance(anchor, datetime) and isinstance(value, datetime):
        if value.tzinfo is not None:
            value = (
                value.astimezone(old.tzinfo)
                if old.tzinfo is not None
                else dt_util.as_local(value)
            )
        return value.date()
    return value


def counts_from(vtodo: Any, exceptions: Collection[Any] = ()) -> str:
    """Return the date the rule of a to-do counts from.

    RFC 5545 3.8.5.3 has it count from DTSTART, Tasks.org and Nextcloud Tasks
    count from DUE. So does a rule naming the day of either, unless an EXDATE or
    RECURRENCE-ID names an occurrence by its start.
    """
    if "DTSTART" not in vtodo:
        return "DUE"
    if "RRULE" not in vtodo or "DUE" not in vtodo:
        return "DTSTART"
    if not _on_rule(vtodo, "DTSTART"):
        return "DUE"
    if (
        exceptions
        or "EXDATE" in vtodo
        or not any(vtodo["RRULE"].get(part) for part in _DAY_PARTS)
        or _day(vtodo["DTSTART"].dt, None) == _day(vtodo["DUE"].dt, None)
    ):
        return "DTSTART"
    return "DUE" if _on_rule(vtodo, "DUE") else "DTSTART"


def _on_rule(vtodo: Any, key: str) -> bool:
    moment = counted_in(vtodo[key].dt)
    slot = as_datetime(moment)
    try:
        rule = rule_from(vtodo["RRULE"], moment).replace(count=None, until=slot)
        return slot in rule
    except Refused, TypeError, ValueError:
        return key == "DTSTART"


def _anchor(vtodo: Any, exceptions: Collection[Any] = ()) -> date | None:
    key = counts_from(vtodo, exceptions)
    return counted_in(vtodo[key].dt) if key in vtodo else None


def _set_rule(vtodo: Any, rrule: str | None) -> None:
    """Write a recurrence rule, an empty one removing it.

    RFC 5545 3.8.5.3 counts from DTSTART; a to-do without one is counted
    from its DUE by every client that repeats it.
    """
    if not rrule:
        vtodo.pop("RRULE", None)
        return
    anchor = _anchor(vtodo)
    if anchor is None:
        raise Refused("rrule_needs_date")
    recur = framed_rule(parse_rule(rrule), anchor)
    check_rule(recur, anchor)
    old = vtodo.get("RRULE")
    replace(vtodo, "rrule", recur)
    if old is None or rule_parts(old) != rule_parts(recur):
        move_onto_rule(vtodo, recur, _anchor(vtodo), _KEYS)


def _anchored(vtodo: Any, alarms: list[Any]) -> list[Any]:
    """Return the alarms counting from a date the to-do has.

    RFC 5545 3.8.6.3: an offset counts from DTSTART, and from DUE only with
    RELATED=END. One at a fixed time counts from nothing.
    """
    if "DTSTART" in vtodo:
        return alarms
    specs = [
        {"minutes_before": alarm} if isinstance(alarm, int) else dict(alarm)
        for alarm in alarms
    ]
    if all(spec.get("at") is not None for spec in specs):
        return specs
    if "DUE" not in vtodo:
        raise Refused("alarm_needs_date")
    return [
        spec
        if spec.get("at") is not None
        else {**spec, "related": spec.get("related") or "END"}
        for spec in specs
    ]


class Tree:
    """How the to-dos of one list nest, by uid."""

    def __init__(self, parents: dict[str, str | None]) -> None:
        """Build the tree from the parent each uid names, if any."""
        self.parents = parents
        self._children: dict[str, list[str]] = {}
        for uid, parent in parents.items():
            if parent is not None:
                self._children.setdefault(parent, []).append(uid)

    def children(self, uid: str) -> list[str]:
        """Return the direct subtasks of an item."""
        return self._children.get(uid, [])

    def descendants(self, uid: str) -> list[str]:
        """Return everything below an item, each parent ahead of its subtasks.

        Another client may have stored a cycle, which is walked once.
        """
        found: list[str] = []
        seen = {uid}
        pending = [uid]
        while pending:
            for child in self.children(pending.pop(0)):
                if child not in seen:
                    seen.add(child)
                    found.append(child)
                    pending.append(child)
        return found

    def ancestors(self, uid: str) -> list[str]:
        """Return the parents above an item that are on the list, nearest first."""
        found: list[str] = []
        current = self.parents.get(uid)
        while current in self.parents and current != uid and current not in found:
            found.append(current)
            current = self.parents.get(current)
        return found
