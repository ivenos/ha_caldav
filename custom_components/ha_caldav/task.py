"""The VTODO properties and the subtask relation core's to-do item has no room for.

Reading happens on vobject components, writing on icalendar ones, as in
:mod:`.event`.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from contextlib import suppress
from datetime import UTC, date, datetime, time, timedelta
from functools import partial
from typing import Any

from homeassistant.util import dt as dt_util
from icalendar import vDDDTypes, vRecur, vText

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
) -> None:
    """Write the named fields onto an icalendar VTODO.

    Only keys present in ``data`` are touched; an explicit None clears one.
    Exceptions of a series move with it.
    """
    span = _span(vtodo)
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
    if "RRULE" in vtodo and "rrule" not in data:
        _keep_zone(vtodo, span)
    if _span(vtodo) != span:
        _check_span(vtodo)
        old = next((v for v in span if v is not None), None)
        if "RRULE" in vtodo and "rrule" not in data:
            before = vRecur(dict(vtodo["RRULE"]))
            move = _move_dates(vtodo, old)
            _keep_due_days(vtodo, span, before)
            if ("DTSTART" in vtodo) == (span[0] is not None):
                own = move
            else:
                own = _mover(span[1], _span(vtodo)[1])
            for exception in exceptions:
                _shift_exception(exception, move, own)
        if "RRULE" in vtodo and "rrule" not in data and (anchor := _anchor(vtodo)):
            _date_until(vtodo, old, anchor)
            replace(vtodo, "rrule", framed_rule(vtodo["RRULE"], anchor))
        if (anchor := _anchor(vtodo)) is not None:
            _retype_dates(vtodo, old, anchor)
            if "RECURRENCE-ID" not in vtodo:
                for exception in exceptions:
                    _retype_exception(exception, vtodo, old, anchor)
    if "rrule" in data:
        _set_rule(vtodo, data["rrule"])
    if _span(vtodo) != span:
        check_movable(vtodo)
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


def check_movable(vtodo: Any) -> None:
    """Refuse to move a series whose RDATE or EXRULE values don't move along."""
    if "RDATE" in vtodo:
        raise Refused("added_dates_not_kept")
    if "EXRULE" in vtodo:
        raise Refused("exclusion_rule_not_kept")


def _move_dates(vtodo: Any, old: Any) -> Callable[[Any], Any] | None:
    """Move the EXDATE values and UNTIL of a series along with its start.

    Returns how a date of the series moves, None if it stays.
    """
    move = _mover(old, _anchor(vtodo))
    if move is None:
        return None
    values = date_values(vtodo, "EXDATE")
    if values and not any(isinstance(value, tuple) for value in values):
        vtodo.pop("EXDATE")
        for value in values:
            vtodo.add("EXDATE", vDDDTypes(move(value)))
    recur = vtodo["RRULE"]
    if until := recur.get("UNTIL"):
        with suppress(OverflowError):
            recur["UNTIL"] = [move(until[0])]
    return move


def _mover(old: Any, new: Any) -> Callable[[Any], Any] | None:
    """Return how a date of a series follows its start from old to new.

    By the wall clock of each, so the shift holds across DST. A time without
    a zone is read in the zone of the start beside it, so it takes the zone
    of a start that changes zone. None if the dates stay.
    """
    if old is None or new is None:
        return None
    if isinstance(old, datetime) != isinstance(new, datetime):
        zone = (old.tzinfo if isinstance(old, datetime) else None) or getattr(
            new, "tzinfo", None
        )
        days = _day(new, zone) - _day(old, zone)
        return partial(_moved_by, delta=days, days=days, zone=zone) if days else None
    if not isinstance(old, datetime):
        days = new - old
        return partial(_moved_by, delta=days, days=days, zone=None) if days else None
    delta = new.replace(tzinfo=None) - old.replace(tzinfo=None)
    days = new.date() - old.date()
    if str(old.tzinfo) == str(new.tzinfo):
        if not delta:
            return None
        return partial(_moved_by, delta=delta, days=days, zone=old.tzinfo)

    def reframed(value: Any) -> Any:
        if not isinstance(value, datetime):
            return value + days
        frame = old.tzinfo or dt_util.get_default_time_zone()
        wall = value if value.tzinfo is None else value.astimezone(frame)
        wall = wall.replace(tzinfo=None) + delta
        if value.tzinfo is None and new.tzinfo is None:
            return wall
        zone = new.tzinfo or dt_util.get_default_time_zone()
        return wall.replace(tzinfo=zone).astimezone(value.tzinfo or zone)

    return reframed


def _moved_by(value: Any, delta: timedelta, days: timedelta, zone: Any) -> Any:
    if not isinstance(value, datetime):
        return value + days
    return shifted(value, delta, zone)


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


def _keep_zone(vtodo: Any, span: tuple[Any, ...]) -> None:
    """Keep a series in the zone it repeats in once it counts from its other date.

    RFC 5545 repeats a rule by the wall clock of the date it counts from.
    """
    old = span[0] if span[0] is not None else span[1]
    key = "DTSTART" if "DTSTART" in vtodo else "DUE"
    if (span[0] is None) == (key == "DUE") or key not in vtodo:
        return
    new = vtodo[key].dt
    if not isinstance(old, datetime) or not isinstance(new, datetime) or not new.tzinfo:
        return
    if old.tzinfo is None:
        if str(new.tzinfo) != str(dt_util.get_default_time_zone()):
            replace(vtodo, key, dt_util.as_local(new).replace(tzinfo=None))
    elif str(old.tzinfo) != str(new.tzinfo):
        replace(vtodo, key, new.astimezone(old.tzinfo))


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
        replace(vtodo, "dtstart", start.date())


def _keep_due_days(vtodo: Any, span: tuple[Any, ...], before: Any) -> None:
    """Keep the days a series is due on when its start is added or cleared.

    A rule counts from DTSTART, else from DUE (RFC 5545 3.8.5.3), so its day
    parts move by the days between the two. Refuses what they can't keep.
    Before is the rule as it was.
    """
    old_start, (start, due) = span[0], _span(vtodo)
    if (old_start is None) == (start is None) or due is None:
        return
    counted, counting = (due, start) if start is not None else (old_start, due)
    recur = vtodo["RRULE"]
    moved = _days_moved(recur, counted, counting)
    if not any(recur.get(part) for part in _DAY_PARTS):
        return
    if start is not None:
        kept = _dues(before, due, None, due) == _dues(moved, start, start, due)
    else:
        kept = _dues(before, old_start, old_start, due) == _dues(moved, due, None, due)
    if not kept:
        raise Refused("due_days_not_kept")
    for part in ("BYDAY", "BYMONTHDAY", "WKST"):
        if part in moved:
            recur[part] = moved[part]


def _days_moved(recur: Any, counted: Any, counting: Any) -> Any:
    """Return the rule counted from counting instead, its day parts moved along.

    Refuses a rule whose parts can't move by whole days and keep its dues.
    """
    if isinstance(counting, datetime) and any(
        recur.get(part) and getattr(counted, unit) != getattr(counting, unit)
        for part, unit in _TIME_PARTS
    ):
        raise Refused("due_days_not_kept")
    moved = vRecur(dict(recur))
    first = _day(counted, getattr(counted, "tzinfo", None))
    then = _day(counting, getattr(counting, "tzinfo", None))
    shift = (then - first).days
    if not shift:
        return moved
    freq = str((recur.get("FREQ") or [""])[0]).upper()
    interval = int((recur.get("INTERVAL") or [1])[0])
    monthly = freq in ("MONTHLY", "YEARLY")
    weekdays = [str(day) for day in recur.get("BYDAY") or ()]
    monthdays = [int(day) for day in recur.get("BYMONTHDAY") or ()]
    if (
        any(recur.get(part) for part in ("BYYEARDAY", "BYWEEKNO"))
        or any(day[:-2] for day in weekdays)
        or (recur.get("BYMONTH") and not monthly)
        or (
            monthly
            and weekdays
            and (interval > 1 or any(recur.get(p) for p in ("BYMONTH", "BYSETPOS")))
        )
        or not all(_whole_month(day, day + shift) for day in monthdays)
        or (
            monthly
            and not weekdays
            and not monthdays
            and not _own_day_kept(recur, freq, first, then)
        )
    ):
        raise Refused("due_days_not_kept")
    if weekdays:
        moved["BYDAY"] = [_WEEKDAYS[(_WEEKDAYS.index(d) + shift) % 7] for d in weekdays]
    if monthdays:
        moved["BYMONTHDAY"] = [day + shift for day in monthdays]
    if weekdays and (
        "WKST" in recur
        or (freq == "WEEKLY" and (interval > 1 or recur.get("BYSETPOS")))
    ):
        week_start = _WEEKDAYS.index(str((recur.get("WKST") or ["MO"])[0]))
        moved["WKST"] = [_WEEKDAYS[(week_start + shift) % 7]]
    return moved


def _whole_month(day: int, moved: int) -> bool:
    """Return whether a day of the month and the one it moves to are in every month."""
    return (1 <= day <= _SHORTEST and 1 <= moved <= _SHORTEST) or (
        -_SHORTEST <= day <= -1 and -_SHORTEST <= moved <= -1
    )


def _own_day_kept(recur: Any, freq: str, first: date, then: date) -> bool:
    """Return whether the day a monthly or yearly rule takes from its start moves whole.

    It does within one month, when every month the rule falls in has both days.
    """
    interval = int((recur.get("INTERVAL") or [1])[0])
    months = {int(month) for month in recur.get("BYMONTH") or ()} or (
        {(first.month - 1 + step * interval) % 12 + 1 for step in range(12)}
        if freq == "MONTHLY"
        else {first.month}
    )
    return (
        (first.year, first.month) == (then.year, then.month)
        and months <= set(range(1, 13))
        and max(first.day, then.day) <= min(_LEAST_DAYS[month - 1] for month in months)
    )


_WEEKDAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
_LEAST_DAYS = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)
_DAY_PARTS = ("BYDAY", "BYMONTHDAY", "BYYEARDAY", "BYWEEKNO", "BYSETPOS")
_TIME_PARTS = (("BYHOUR", "hour"), ("BYMINUTE", "minute"), ("BYSECOND", "second"))
_SHORTEST = 28
_COMPARED_DAYS = 400
_MOST_COMPARED = 2000


def _dues(recur: Any, anchor: Any, start: Any, due: Any) -> list[date]:
    """Return the days a rule counted from an anchor is due on, through a start."""
    last = to_utc(due) + timedelta(days=_COMPARED_DAYS)
    frame = getattr(due, "tzinfo", None)
    found: list[date] = []
    for slot in rule_from(recur, anchor):
        if start is None:
            value = slot if isinstance(due, datetime) else slot.date()
        elif not isinstance(start, datetime):
            value = due + (slot.date() - start)
        else:
            zone = start.tzinfo
            wall = slot.astimezone(zone).replace(tzinfo=None) if zone else slot
            value = shifted(due, wall - start.replace(tzinfo=None), zone)
        if to_utc(value) > last or len(found) == _MOST_COMPARED:
            break
        found.append(_day(value, frame))
    return found


def _day(value: Any, zone: Any) -> date:
    if not isinstance(value, datetime):
        return value
    if value.tzinfo is None:
        return value.date()
    return value.astimezone(zone).date() if zone else dt_util.as_local(value).date()


def _set_moment(vtodo: Any, name: str, value: Any) -> None:
    """Write a time in the zone, or the floating form, already stored.

    Core hands every time back in its own zone.
    """
    if value is None:
        vtodo.pop(name, None)
        return
    old = vtodo[name].dt if name in vtodo else None
    if isinstance(old, datetime) and isinstance(value, datetime):
        if to_utc(old) == to_utc(value):
            return
        if old.tzinfo is None:
            value = dt_util.as_local(value).replace(tzinfo=None)
        elif str(value.tzinfo) != str(old.tzinfo):
            value = value.astimezone(old.tzinfo)
    replace(vtodo, name, value)


def _span(vtodo: Any) -> tuple[Any, ...]:
    return tuple(vtodo[key].dt if key in vtodo else None for key in ("DTSTART", "DUE"))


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


def _anchor(vtodo: Any) -> date | None:
    return next((vtodo[key].dt for key in ("DTSTART", "DUE") if key in vtodo), None)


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
        move_onto_rule(vtodo, recur, ("DTSTART", "DUE"))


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
