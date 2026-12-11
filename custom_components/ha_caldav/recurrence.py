"""Write operations for CalDAV events.

CalDAV has no occurrence-level call: the whole series lives in one calendar
object that is rewritten by hand. RFC 5545 requires EXDATE, RECURRENCE-ID and
UNTIL to follow DTSTART, in both value type and zone; a floating DTSTART keeps
them floating, a zoned one puts them in UTC.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from contextlib import suppress
from copy import deepcopy
from datetime import UTC, date, datetime, time, timedelta
from functools import partial
from heapq import merge
from itertools import chain, islice, zip_longest
import logging
from operator import itemgetter
from typing import Any

import caldav
from dateutil.rrule import rruleset
from homeassistant.util import dt as dt_util
from icalendar import (
    Calendar as ICalCalendar,
    Event as ICalEvent,
    vDDDLists,
    vDDDTypes,
    vRecur,
)

from .api import (
    as_written,
    collapse_repeated,
    delete_components,
    delete_resource,
    held_etag,
    object_by_uid,
    only_personal,
    organized_elsewhere,
    put_resource,
    save_document,
    stamp,
    zoned_document,
)
from .const import ATTR_ORGANIZER, ATTR_TIME_ZONE
from .errors import NETWORK_ERRORS, WRITE_ERRORS, Refused
from .extras import (
    apply_extras,
    as_datetime,
    check_rule,
    comparable_address,
    date_values,
    framed_rule,
    holders,
    parse_rule,
    replace,
    replace_text,
    reset_replies,
    rule_from,
    shifted,
    start_of,
    to_utc,
    until_frame,
)

_LOGGER = logging.getLogger(__name__)

_MAX_OCCURRENCES = 100_000

_RECURRING = ("RRULE", "RDATE", "EXDATE", "EXRULE")

_COMPARED = 500


def update_event(
    calendar: caldav.Calendar,
    uid: str,
    data: dict[str, Any],
    recurrence_id: str | None = None,
    this_and_future: bool = False,
    expected_etag: str | None = None,
    own_address: str | None = None,
    addresses: list[str] | None = None,
    from_editor: bool = False,
) -> None:
    """Update a whole series, a single occurrence, or an occurrence onwards.

    An rrule of "" ends the recurrence, an absent one leaves it as it is.
    """
    dav_event = object_by_uid(calendar, uid)
    tag = held_etag(dav_event, expected_etag)
    ical = _collapsed(dav_event.icalendar_instance)
    master = _master(ical)
    # Aligned once: to_utc reads a bare date as local midnight and an aware
    # id as its own instant.
    occurrence = (
        None
        if recurrence_id is None
        else _align(master, parse_recurrence_id(recurrence_id))
    )
    if this_and_future and occurrence is not None:
        _back_on_its_slot(ical, master, occurrence, data)
    if from_editor:
        data = _editor_rule(
            master,
            data,
            _offset(ical, master, occurrence),
            _added_date(ical, master, occurrence),
        )
    quiet = only_personal(data)
    save = partial(_save, dav_event, ical, addresses=addresses, tag=tag, quiet=quiet)

    if occurrence is None:
        if data.get("rrule") and "RECURRENCE-ID" in master:
            # No series head here; a rule on a detached instance is inert.
            raise Refused("not_recurring")
        _update_series(ical, master, data, own_address, save, addresses)
        return

    if this_and_future and "RECURRENCE-ID" in master:
        raise Refused("not_recurring")

    if not this_and_future:
        target = _exception(ical, master, occurrence, recurrence_id)
        before = _timing(target)
        _apply(target, _without_rrule(data), own_address)
        if _timing(target) != before:
            _ask_again(ical, target, addresses)
        _share_organizer(ical, target)
        save(target)
        return

    first = _first_shown(ical, master, occurrence)
    early = to_utc(occurrence) < to_utc(master["DTSTART"].dt)
    slots = None
    if (
        first
        or (
            early
            and _reshaped(master, data)
            and not _shown_before(ical, master, occurrence)
        )
    ) and _rule_rewritten(master, data):
        if _added_date(ical, master, occurrence) is not None:
            slots = _positions(ical, master, occurrence)
        data = _advance(ical, master, occurrence, data)
        first = early = False
    if first or to_utc(occurrence) <= to_utc(master["DTSTART"].dt):
        # From the first occurrence onwards is the whole series. The frontend
        # names the start of an exception there, the master sits on the slot.
        head = master["DTSTART"].dt if first or early else occurrence
        split = _override(ical, occurrence)
        if split is not None and _rule_rewritten(master, data) and not data["rrule"]:
            data = {**_shown_span(split), **data}
        else:
            if split is not None:
                _apply(split, _without_times(data), own_address)
                stamp(split, addresses, quiet)
            shown = occurrence if split is None else split["DTSTART"].dt
            data = _rebased(master, data, head, shown)
        _update_series(ical, master, data, own_address, save, addresses, slots)
        return

    if "RRULE" not in master and "RDATE" not in master:
        raise Refused("not_recurring")
    # A scheduled copy follows a split only when its organizer announces it.
    vevents = ical.walk("VEVENT")
    if any(organized_elsewhere(item, addresses) for item in vevents):
        raise Refused("invitation_split")
    if quiet and any("ATTENDEE" in item for item in vevents):
        raise Refused("alarm_split")

    if not _has_occurrences_from(master, occurrence):
        return

    # A date added by hand is no slot of the rule, and a series anchored on
    # one would be rescheduled. It leaves as an event of its own.
    detached: list[Any] = []
    edited = True
    if (
        master.get("RRULE") is not None
        and not _rule_rewritten(master, data)
        and not _ends_before(master, occurrence)
        and not _on_rule(master, occurrence)
        and (following := _next_on_rule(master, occurrence)) is not None
    ):
        edited = _override(ical, following) is None
        detached, data = _detach_dates(
            calendar,
            ical,
            master,
            data,
            occurrence,
            following,
            own_address,
            addresses,
            quiet,
        )
        occurrence = following

    # RFC 4791 allows one UID per object; a derived UID lets a retry overwrite
    # the tail instead of duplicating it.
    tail = save_document(
        calendar,
        _tail_document(
            ical, master, data, occurrence, own_address, addresses, edited, quiet
        ),
        as_todo=False,
        overwrite=True,
        quiet=quiet,
    )
    try:
        _cap_series(master, occurrence)
        _drop_overrides(ical, master, occurrence, from_occurrence=True)
        # Nextcloud refuses an object left with no instance at all.
        if _series_empty(master) and not _overrides(ical):
            delete_components(dav_event, "VEVENT", tag)
        else:
            _save(dav_event, ical, master, addresses, tag, quiet)
    except WRITE_ERRORS:
        # The server may have committed the cap before the timeout.
        if _head_uncapped(calendar, uid, occurrence):
            for written in (tail, *detached):
                _discard(written)
        else:
            _LOGGER.warning(
                "Keeping the split-off series; the head state could not be"
                " verified after a failed update"
            )
        raise


def _update_series(
    ical: Any,
    master: Any,
    data: dict[str, Any],
    own_address: str | None,
    save: Callable[[Any], None],
    addresses: list[str] | None = None,
    slots: list[datetime | date] | None = None,
) -> None:
    """Apply an edit to every occurrence of a series and save it.

    Exceptions and exclusions on the slots given move to the slot at the same
    position in the new series.
    """
    # As written, not as an instant: to_utc reads a bare date as local midnight.
    old_start = master["DTSTART"].dt
    old_timing = _timing(master)
    old_rule = master.get("RRULE")
    old_text = _rule_string(master)
    _apply(master, data, own_address)
    if ATTR_ORGANIZER in data:
        for override in _overrides(ical):
            if override is not master:
                apply_extras(override, {ATTR_ORGANIZER: data[ATTR_ORGANIZER]})
                stamp(override, addresses)
    else:
        _share_organizer(ical, master)
    new_start = master["DTSTART"].dt
    move = _mover(master, old_start)
    start_moved = move is not None or to_utc(new_start) != to_utc(old_start)
    recur = master.get("RRULE")
    rule_changed = _rule_string(master) != old_text and not _same_rule(
        old_rule, old_start, recur, new_start, move
    )
    if move and _rule_string(master) == old_text and recur and recur.get("UNTIL"):
        # A rule left as it was ends where it did relative to the series; one
        # at the end of time stays there.
        with suppress(OverflowError):
            recur["UNTIL"] = [move(recur["UNTIL"][0])]
            if _frame(new_start) != _frame(old_start):
                replace(master, "rrule", framed_rule(recur, new_start))
    if start_moved and not rule_changed and not _self_anchored(master):
        raise Refused("rrule_mismatch")
    keyed = _rekeyed(master, move, slots) if slots and recur is not None else {}
    if rule_changed or start_moved or keyed:
        if "RECURRENCE-ID" in master and len(ical.walk("VEVENT")) > 1:
            # No series head: the other components are detached instances.
            raise Refused("not_recurring")
        if rule_changed and recur is None:
            _drop_overrides(
                ical, master, old_start, from_occurrence=False, all_overrides=True
            )
            _clear_dates(master)
        else:
            # Moved before the new rule is checked: the editor re-spells the
            # rule whenever the start moves.
            if move or keyed:
                for override in _overrides(ical):
                    if override is master:
                        continue
                    moment = to_utc(override["RECURRENCE-ID"].dt)
                    if moment in keyed and keyed[moment] is None:
                        ical.subcomponents.remove(override)
                        continue
                    if (follow := keyed.get(moment) or move) is not None:
                        _shift_override(override, follow, master, old_start)
                        _ask_again(ical, override, addresses)
                        stamp(override, addresses)
                if keyed:
                    _filter_dates(
                        master,
                        "EXDATE",
                        lambda value: (
                            to_utc(value) not in keyed
                            or keyed[to_utc(value)] is not None
                        ),
                    )
                    _shift_dates(
                        master,
                        lambda value: (
                            keyed.get(to_utc(start_of(value))) or move or _unmoved
                        )(value),
                    )
                else:
                    _shift_dates(master, move)
            if rule_changed:
                _filter_dates(master, "EXDATE", partial(_has_slot, master))
                for override in sorted(
                    _overrides(ical),
                    key=lambda item: to_utc(item["RECURRENCE-ID"].dt),
                    reverse=True,
                ):
                    rid = override["RECURRENCE-ID"].dt
                    if override is not master and not _is_occurrence(master, rid):
                        if _is_ranged(override):
                            _extend_range(
                                ical, master, override, _slots_after(master, rid)
                            )
                        ical.subcomponents.remove(override)
    if start_moved or rule_changed or _timing(master) != old_timing:
        _ask_again(ical, master, addresses)
    save(master)


def _reshaped(master: Any, data: dict[str, Any]) -> bool:
    """Return whether an edit removes the rule or changes more than its end."""
    if "rrule" not in data:
        return False
    if not data["rrule"] or "RRULE" not in master:
        return True
    return _parts(parse_rule(data["rrule"])) != _parts(master["RRULE"])


def _canceled(ical: Any) -> set[datetime]:
    return {
        to_utc(item["RECURRENCE-ID"].dt)
        for item in _overrides(ical)
        if str(item.get("STATUS", "")).upper() == "CANCELLED"
    }


def _added_between(
    ical: Any, master: Any, after: datetime | date, before: datetime | date
) -> list[Any]:
    """Return the RDATE values a series shows between two moments."""
    excluded = {to_utc(value) for value in date_values(master, "EXDATE")}
    excluded |= _canceled(ical)
    low, high = to_utc(after), to_utc(before)
    return [
        value
        for value in date_values(master, "RDATE")
        if low < to_utc(start_of(value)) < high
        and to_utc(start_of(value)) not in excluded
    ]


def _shown_before(ical: Any, master: Any, occurrence: datetime | date) -> bool:
    """Return whether a date added by hand shows before an occurrence."""
    return bool(
        _added_between(ical, master, datetime.min.replace(tzinfo=UTC), occurrence)
    )


def _first_shown(ical: Any, master: Any, occurrence: datetime | date) -> bool:
    """Return whether an occurrence is the first left of a series without its start.

    Home Assistant shows no excluded occurrence, so its dialog reaches such a
    series as a whole only there.
    """
    if "RECURRENCE-ID" in master or ("RRULE" not in master and "RDATE" not in master):
        return False
    head, target = master["DTSTART"].dt, to_utc(occurrence)
    canceled = _canceled(ical)
    excluded = {to_utc(value) for value in date_values(master, "EXDATE")} | canceled
    if target <= to_utc(head) or to_utc(head) not in excluded:
        return False
    if any(
        (when := to_utc(item["RECURRENCE-ID"].dt)) < target and when not in canceled
        for item in _overrides(ical)
    ):
        return False
    if any(
        to_utc(start_of(value)) < to_utc(head)
        and to_utc(start_of(value)) not in excluded
        for value in date_values(master, "RDATE")
    ):
        return False
    shown = next(
        (slot for slot in _slots_after(master, head) if to_utc(slot) not in canceled),
        None,
    )
    return shown is not None and to_utc(shown) == target


def _advance(
    ical: Any, master: Any, occurrence: datetime | date, data: dict[str, Any]
) -> dict[str, Any]:
    """Start a series at an occurrence with none shown before it.

    Returns the edit with the COUNT the editor echoes for the whole series cut
    down to what is left. Dates added by hand before the old start join the
    rule, the hidden ones leave with what hides them.
    """
    kept = _tail_rrule(master, occurrence)
    head = master["DTSTART"].dt
    folded = _added_between(ical, master, occurrence, head)
    if kept is not None and kept.get("COUNT"):
        # RFC 5545 counts DTSTART, here maybe an added date, as an occurrence.
        own = 0 if _on_rule(master, occurrence) else 1
        kept["COUNT"] = [kept["COUNT"][0] + len(folded) + own]
    if data.get("rrule"):
        wanted = _wanted_rule(master, data, kept)
        data = {**data, "rrule": wanted.to_ical().decode("utf-8")}
    replace(master, "rrule", kept)
    target, start = to_utc(occurrence), to_utc(head)
    joined = {to_utc(start_of(value)) for value in folded}
    hidden = {
        moment
        for value in date_values(master, "RDATE")
        if target < (moment := to_utc(start_of(value))) < start and moment not in joined
    }
    if hidden:
        _filter_dates(master, "EXDATE", lambda value: to_utc(value) not in hidden)
        for override in _overrides(ical):
            if to_utc(override["RECURRENCE-ID"].dt) in hidden:
                ical.subcomponents.remove(override)
    _filter_dates(
        master,
        "RDATE",
        lambda value: (
            target < to_utc(start_of(value)) and start <= to_utc(start_of(value))
        ),
    )
    _keep_dates(master, "EXDATE", occurrence, before=False)
    _anchor_at(master, master, occurrence)
    return data


def _positions(
    ical: Any, master: Any, occurrence: datetime | date
) -> list[datetime | date]:
    """Return the dates a series has from an added date on, up to its last exception.

    The rule's excluded and canceled dates count, as its COUNT does. Dates
    added after the start of the series do not.
    """
    head, target = master["DTSTART"].dt, to_utc(occurrence)
    last = max(
        (
            to_utc(value)
            for value in chain(
                date_values(master, "EXDATE"),
                (item["RECURRENCE-ID"].dt for item in _overrides(ical)),
            )
        ),
        default=target,
    )
    found = [
        occurrence,
        *(
            _align(master, start_of(value))
            for value in _added_between(ical, master, occurrence, head)
        ),
    ]
    for value in islice(rule_from(master["RRULE"], head), _MAX_OCCURRENCES):
        if to_utc(value) > last:
            break
        if to_utc(value) > target:
            found.append(_align(master, value))
    return found


def _rekeyed(
    master: Any,
    move: Callable[[Any], Any] | None,
    slots: list[datetime | date],
) -> dict[datetime, Callable[[Any], Any] | None]:
    """Return how an exception or exclusion on each old slot moves onto the new one.

    The n-th old slot maps to the n-th new one, or to None past its end.
    """
    start = master["DTSTART"].dt
    rule = islice(rule_from(master["RRULE"], start), _MAX_OCCURRENCES)
    fresh = chain(
        [start],
        (_align(master, value) for value in rule if to_utc(value) > to_utc(start)),
    )
    base = move or _unmoved
    zone = _zone(master)
    keyed: dict[datetime, Callable[[Any], Any] | None] = {}
    for old, new in zip_longest(slots, islice(fresh, len(slots))):
        if new is None:
            keyed[to_utc(old)] = None
            continue
        delta = _wall(master, new) - _wall(master, base(old))
        keyed[to_utc(old)] = partial(_moved_by, base, delta, zone)
    return keyed


def _moved_by(
    base: Callable[[Any], Any], delta: timedelta, zone: Any, value: Any
) -> Any:
    return shifted(base(value), delta, zone)


def _unmoved(value: Any) -> Any:
    return value


def _timing(component: Any) -> tuple[Any, ...]:
    """Return when a component starts and ends, as instants beside their value type."""
    start = component["DTSTART"].dt if "DTSTART" in component else None
    end = component["DTEND"].dt if "DTEND" in component else None
    if end is None and start is not None and "DURATION" in component:
        end = start + component["DURATION"].dt
    elif end is None and start is not None:
        # RFC 5545 3.6.1: without an end a date lasts the day, a time no time.
        end = start if isinstance(start, datetime) else start + timedelta(days=1)
    return tuple(
        None if value is None else (isinstance(value, datetime), to_utc(value))
        for value in (start, end)
    )


def _ask_again(ical: Any, component: Any, addresses: list[str] | None) -> None:
    """Have the attendees answer again, unless this is someone else's invitation.

    Without an own address any organizer may be someone else, so nobody is asked.
    """
    vevents = ical.walk("VEVENT")
    if not addresses and any("ORGANIZER" in item for item in vevents):
        return
    if not any(organized_elsewhere(item, addresses) for item in vevents):
        reset_replies(component, addresses)


_EDITOR_PARTS = frozenset({"FREQ", "INTERVAL", "COUNT", "UNTIL"})
_WEEKDAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")


def _offset(ical: Any, master: Any, occurrence: datetime | date | None) -> timedelta:
    """Return how far the occurrence edited shows off its own slot."""
    if occurrence is None or "RECURRENCE-ID" in master:
        return timedelta(0)
    shown = _override(ical, occurrence)
    if shown is None:
        shown = _governing(ical, master, occurrence)
    if shown is None or "DTSTART" not in shown:
        return timedelta(0)
    return _wall(master, shown["DTSTART"].dt) - _wall(master, shown["RECURRENCE-ID"].dt)


def _back_on_its_slot(
    ical: Any, master: Any, occurrence: datetime | date, data: dict[str, Any]
) -> None:
    """Put an exception moved off its slot back on it once an edit picks another day.

    The day picked is then the one the series is meant to take, and the
    exception moves there with the series.
    """
    split = _override(ical, occurrence)
    if split is None or "RECURRENCE-ID" in master or "dtstart" not in data:
        return
    start = split["DTSTART"].dt
    if _day_shown(data["dtstart"]) == _day_shown(start):
        return
    back = _wall(master, split["RECURRENCE-ID"].dt) - _wall(master, start)
    for key in ("DTSTART", "DTEND"):
        if key in split:
            replace(split, key.lower(), shifted(split[key].dt, back, _zone(master)))


def _added_date(
    ical: Any, master: Any, occurrence: datetime | date | None
) -> datetime | date | None:
    """Return the occurrence when it is a date added by hand off the rule, else None."""
    if occurrence is None or "RRULE" not in master or "RECURRENCE-ID" in master:
        return None
    target = to_utc(occurrence)
    if not any(
        to_utc(start_of(value)) == target for value in date_values(master, "RDATE")
    ):
        return None
    return None if _on_rule(master, occurrence) else occurrence


def _day_shown(value: datetime | date) -> date:
    local = _local(value)
    return local.date() if isinstance(local, datetime) else local


def _editor_rule(
    master: Any,
    data: dict[str, Any],
    offset: timedelta,
    added: datetime | date | None = None,
) -> dict[str, Any]:
    """Return the edit with the rule the Home Assistant editor meant.

    Once the start moves, ha-recurrence-rule-editor.ts rebuilds the rule from
    the parts it shows and takes a single day from the start as the browser's
    time zone reads it, also from an occurrence moved off its slot or a date
    added by hand.
    """
    sent, stored = data.get("rrule"), master.get("RRULE")
    if not sent or stored is None:
        return data
    new, held = parse_rule(sent), master["DTSTART"].dt
    start = data.get("dtstart", held)
    slot = shifted(start, -offset, _zone(master)) if offset else start
    shown, own = _local(start), _in_zone_of(slot, held)
    if (
        added is not None
        and _day_shown(slot) == _day_shown(added)
        and _parts(new) == _parts(_unchanged(stored, shown))
    ):
        kept = vRecur({k: v for k, v in stored.items() if k not in ("COUNT", "UNTIL")})
        kept.update({k: v for k, v in new.items() if k in ("COUNT", "UNTIL")})
        return {**data, "rrule": kept.to_ical().decode("utf-8")}
    if _hidden_from_editor(stored) and _parts(new) == _parts(_unchanged(stored, shown)):
        kept = vRecur({k: v for k, v in stored.items() if k not in ("COUNT", "UNTIL")})
        if _part(stored, "FREQ") == "WEEKLY" and len(stored.get("BYDAY", [])) == 1:
            kept["BYDAY"] = [_WEEKDAYS[own.weekday()]]
        kept.update({k: v for k, v in new.items() if k in ("COUNT", "UNTIL")})
        if _first_is(kept, own) or not _first_is(new, own):
            return {**data, "rrule": kept.to_ical().decode("utf-8")}
    if not offset and (
        not isinstance(start, datetime) or getattr(held, "tzinfo", None) is None
    ):
        return data
    fixed = vRecur(dict(new))
    if (
        _part(new, "FREQ") == "WEEKLY"
        and new.get("BYDAY") == [_WEEKDAYS[shown.weekday()]]
        and shown.weekday() != own.weekday()
    ):
        fixed["BYDAY"] = [_WEEKDAYS[own.weekday()]]
    elif (
        _part(new, "FREQ") == "MONTHLY"
        and new.get("BYMONTHDAY") == [shown.day]
        and shown.day != own.day
    ):
        fixed["BYMONTHDAY"] = [own.day]
    else:
        return data
    return {**data, "rrule": fixed.to_ical().decode("utf-8")}


def _unchanged(rule: Any, shown: date) -> dict[str, list[Any]]:
    """Return what the Home Assistant editor sends for a rule nobody changed in it."""
    freq, days = _part(rule, "FREQ"), list(rule.get("BYDAY", []))
    sent: dict[str, list[Any]] = {"FREQ": [freq], "INTERVAL": [_part(rule, "INTERVAL")]}
    if freq == "WEEKLY":
        sent["BYDAY"] = days if len(days) > 1 else [_WEEKDAYS[shown.weekday()]]
    elif freq == "MONTHLY" and len(days) == 1:
        sent["BYDAY"] = days
    elif freq == "MONTHLY" and rule.get("BYMONTHDAY"):
        sent["BYMONTHDAY"] = rule["BYMONTHDAY"][:1]
    return sent


def _parts(rule: Any) -> dict[str, frozenset[str]]:
    """Return a rule's parts other than its end, spelled alike."""
    parts = {
        key: frozenset(str(value).upper().lstrip("+") for value in values)
        for key, values in rule.items()
        if key not in ("COUNT", "UNTIL")
    }
    if parts.get("INTERVAL") == {"1"}:
        del parts["INTERVAL"]
    return parts


def _first_is(rule: Any, start: datetime | date) -> bool:
    """Return whether a rule anchored at a start produces that start first."""
    try:
        return next(iter(rule_from(rule, start)), None) == as_datetime(start)
    except Refused, ValueError:
        return False


def _local(start: datetime | date) -> datetime | date:
    if isinstance(start, datetime) and start.tzinfo is not None:
        return dt_util.as_local(start)
    return start


def _in_zone_of(start: datetime | date, held: datetime | date) -> datetime | date:
    """Return a start as the series' own start reads its wall clock."""
    if not isinstance(start, datetime) or not isinstance(held, datetime):
        return start
    if start.tzinfo is None:
        return start
    if held.tzinfo is None:
        return dt_util.as_local(start).replace(tzinfo=None)
    return start.astimezone(held.tzinfo)


def _hidden_from_editor(rule: Any) -> bool:
    """Return whether a rule has parts the Home Assistant editor cannot show."""
    rest = set(rule) - _EDITOR_PARTS
    days = [str(day) for day in rule.get("BYDAY", [])]
    match _part(rule, "FREQ"):
        case "WEEKLY":
            return bool(rest - {"BYDAY"}) or not all(day.isalpha() for day in days)
        case "MONTHLY":
            return bool(rest) and not (
                (rest == {"BYMONTHDAY"} and len(rule["BYMONTHDAY"]) == 1)
                or (rest == {"BYDAY"} and len(days) == 1 and not days[0].isalpha())
            )
        case "DAILY" | "YEARLY":
            return bool(rest)
    return True


def _part(rule: Any, key: str) -> str:
    return str(rule.get(key, [1 if key == "INTERVAL" else ""])[0]).upper()


def _same_rule(
    old: Any,
    old_start: datetime | date,
    new: Any,
    new_start: datetime | date,
    move: Callable[[Any], Any] | None,
) -> bool:
    """Return whether a rule yields the old occurrences moved as the start was.

    The Home Assistant editor re-emits a rule in its own spelling whenever the
    start moves: BYDAY added, INTERVAL=1 dropped, UNTIL recomputed.
    """
    if old is None or new is None:
        return old is None and new is None
    if old.to_ical() == new.to_ical():
        return True
    if _bounded(old) != _bounded(new):
        return False
    # A bounded rule is compared to its end, so a moved end reads as a change.
    limit = _MAX_OCCURRENCES if _bounded(old) else _COMPARED
    moved = [
        as_datetime(move(moment) if move else moment)
        for moment in islice(rule_from(old, old_start), limit)
    ]
    return moved == list(islice(rule_from(new, new_start), limit))


def _bounded(recur: Any) -> bool:
    return bool(recur.get("COUNT") or recur.get("UNTIL"))


def delete_event(
    calendar: caldav.Calendar,
    uid: str,
    recurrence_id: str | None = None,
    this_and_future: bool = False,
    expected_etag: str | None = None,
    addresses: list[str] | None = None,
) -> None:
    """Delete a whole series, a single occurrence, or an occurrence onwards."""
    dav_event = object_by_uid(calendar, uid)
    tag = held_etag(dav_event, expected_etag)

    if recurrence_id is None:
        delete_components(dav_event, "VEVENT", tag)
        return

    ical = _collapsed(dav_event.icalendar_instance)
    master = _master(ical)
    occurrence = _align(master, parse_recurrence_id(recurrence_id))

    if this_and_future:
        if "RECURRENCE-ID" in master and len(ical.walk("VEVENT")) > 1:
            # No series head, so which instance stands in for it is the
            # order the server listed them in.
            raise Refused("not_recurring")
        if to_utc(occurrence) <= to_utc(master["DTSTART"].dt) or _first_shown(
            ical, master, occurrence
        ):
            delete_components(dav_event, "VEVENT", tag)
            return
        if any(organized_elsewhere(item, addresses) for item in ical.walk("VEVENT")):
            raise Refused("invitation_shortened")
        _cap_series(master, occurrence)
        _drop_overrides(ical, master, occurrence, from_occurrence=True)
        if _series_empty(master) and not _overrides(ical):
            delete_components(dav_event, "VEVENT", tag)
            return
    elif "RECURRENCE-ID" in master:
        target = _override(ical, occurrence)
        if target is None:
            raise Refused("occurrence_not_found", recurrence_id=recurrence_id)
        remaining = [v for v in _overrides(ical) if v is not target]
        if not remaining:
            delete_components(dav_event, "VEVENT", tag)
            return
        ical.subcomponents.remove(target)
        _save(dav_event, ical, None, addresses, tag)
        return
    else:
        if "RRULE" not in master and "RDATE" not in master:
            raise Refused("not_recurring")
        if (held := _override(ical, occurrence)) is not None:
            _narrowed(ical, master, held)
        _add_exdate(master, occurrence)
        _drop_overrides(ical, master, occurrence, from_occurrence=False)
        if _series_empty(master) and not _overrides(ical):
            delete_components(dav_event, "VEVENT", tag)
            return

    _save(dav_event, ical, master, addresses, tag)


def respond_to_invitation(
    calendar: caldav.Calendar,
    uid: str,
    partstat: str,
    addresses: list[str],
    recurrence_id: str | None = None,
) -> None:
    """Set our own participation status on an event, or on one occurrence of it."""
    event = object_by_uid(calendar, uid)
    tag = held_etag(event, None)
    instance = event.icalendar_instance
    wanted = {comparable_address(address) for address in addresses}
    components = instance.walk("VEVENT")
    if recurrence_id is not None:
        master = _master(_collapsed(instance))
        occurrence = _align(master, parse_recurrence_id(recurrence_id))
        if _override(instance, occurrence) is None and not _invited(master, wanted):
            raise Refused("not_an_attendee")
        components = [_exception(instance, master, occurrence, recurrence_id)]
    changed = False
    for component in components:
        for attendee in _invited(component, wanted):
            attendee.params["PARTSTAT"] = partstat
            # An RFC 6638 server relays the reply only once RSVP is off.
            attendee.params["RSVP"] = "FALSE"
            changed = True
    if not changed:
        raise Refused("not_an_attendee")
    # The document, not its text, which caldav would run through vcal.fix.
    event.icalendar_instance = as_written(instance)
    put_resource(event, tag)


def _invited(component: Any, wanted: set[str]) -> list[Any]:
    """Return the attendee lines of a component that name one of these addresses."""
    attendees = component.get("ATTENDEE")
    if attendees is None:
        return []
    return [
        attendee
        for attendee in (attendees if isinstance(attendees, list) else [attendees])
        if comparable_address(str(attendee)) in wanted
    ]


def _exception(
    ical: Any, master: Any, occurrence: datetime | date, recurrence_id: str
) -> Any:
    """Return the component that stands for one occurrence, adding it if needed."""
    if (target := _override(ical, occurrence)) is not None:
        return _narrowed(ical, master, target)
    # An object of nothing but detached instances has no slots to add.
    if "RECURRENCE-ID" in master:
        raise Refused("occurrence_not_found", recurrence_id=recurrence_id)
    if "RRULE" not in master and "RDATE" not in master:
        raise Refused("not_recurring")
    if not _is_occurrence(master, occurrence):
        raise Refused("occurrence_not_found", recurrence_id=recurrence_id)
    return _new_override(ical, master, occurrence)


def parse_recurrence_id(value: str) -> datetime | date:
    """Parse the recurrence id Home Assistant echoes back.

    Dates first: parse_datetime accepts a date-only string too and would lose
    the value type EXDATE and UNTIL have to match.
    """
    parsed = dt_util.parse_date(value) or dt_util.parse_datetime(value)
    if parsed is None:
        raise Refused("bad_recurrence_id", value=str(value))
    return parsed


def _collapsed(ical: Any) -> Any:
    """Return the object with each repeated single-value property reduced."""
    for component in ical.walk("VEVENT"):
        collapse_repeated(component)
    return ical


def _master(ical: Any) -> Any:
    vevents = list(ical.walk("VEVENT"))
    if not vevents:
        raise Refused("no_event_in_object")
    for vevent in vevents:
        if "RECURRENCE-ID" not in vevent:
            return _dated(vevent)
    return _dated(vevents[0])


def _dated(vevent: Any) -> Any:
    """Return the component, refusing one stored without a start.

    RFC 5545 leaves DTSTART out once an object carries a METHOD.
    """
    if "DTSTART" not in vevent:
        raise Refused("no_start_in_object")
    return vevent


def _rule_string(master: Any) -> str | None:
    rrule = master.get("RRULE")
    return rrule.to_ical().decode("utf-8") if rrule is not None else None


def _overrides(ical: Any) -> list[Any]:
    return [vevent for vevent in ical.walk("VEVENT") if "RECURRENCE-ID" in vevent]


def _is_ranged(override: Any) -> bool:
    """Return whether an exception stands for its occurrence and every later one.

    RFC 5545 3.2.13. Apple Calendar and Outlook write it.
    """
    params = getattr(override["RECURRENCE-ID"], "params", None) or {}
    return str(params.get("RANGE", "")).upper() == "THISANDFUTURE"


def _governing(ical: Any, master: Any, occurrence: datetime | date) -> Any | None:
    """Return the ranged exception an occurrence takes its values from."""
    target = to_utc(occurrence)
    found = None
    for override in _overrides(ical):
        if override is master or not _is_ranged(override):
            continue
        moment = to_utc(override["RECURRENCE-ID"].dt)
        if moment <= target and (
            found is None or moment > to_utc(found["RECURRENCE-ID"].dt)
        ):
            found = override
    return found


def _follow(
    component: Any, master: Any, ranged: Any, occurrence: datetime | date
) -> None:
    """Move a copy of a ranged exception as far off an occurrence as it is off its own.

    RFC 5545 3.8.4.4: the later occurrences keep the exception's offset from
    its slot, and its length.
    """
    delta = _wall(master, occurrence) - _wall(master, ranged["RECURRENCE-ID"].dt)
    for key in ("DTSTART", "DTEND"):
        if key in ranged:
            replace(
                component,
                key.lower(),
                shifted(ranged[key].dt, delta, _zone(master)),
            )


def _slots_after(master: Any, moment: datetime | date) -> Iterator[datetime | date]:
    """Yield the occurrences of a series after a moment, the excluded ones left out."""
    target = to_utc(moment)
    excluded = {to_utc(value) for value in date_values(master, "EXDATE")}
    added = sorted(
        (
            (to_utc(start_of(value)), start_of(value))
            for value in date_values(master, "RDATE")
        ),
        key=itemgetter(0),
    )
    ruled: Iterable[tuple[datetime, Any]] = ()
    if (recur := master.get("RRULE")) is not None:
        rule = islice(rule_from(recur, master["DTSTART"].dt), _MAX_OCCURRENCES)
        ruled = ((to_utc(value), value) for value in rule)
    last = None
    for instant, value in merge(added, ruled, key=itemgetter(0)):
        if instant > target and instant not in excluded and instant != last:
            last = instant
            yield _align(master, value)


def _extend_range(
    ical: Any, master: Any, ranged: Any, slots: Iterable[datetime | date]
) -> Any | None:
    """Give the first of these occurrences without an exception a copy of a ranged one.

    Up to another ranged exception, which takes over from there anyway.
    """
    for slot in slots:
        if (held := _override(ical, slot)) is None:
            successor = ICalEvent.from_ical(ranged.to_ical())
            del successor["RECURRENCE-ID"]
            rid = _align(master, slot)
            if (zone := _zone(master)) is not None:
                # recurring_ical_events shifts a range on the wall clock only when
                # its id shares the zone of its start.
                rid = rid.astimezone(zone)
            successor.add("RECURRENCE-ID", vDDDTypes(rid))
            successor["RECURRENCE-ID"].params["RANGE"] = "THISANDFUTURE"
            _follow(successor, master, ranged, slot)
            ical.add_component(successor)
            return successor
        if _is_ranged(held):
            return None
    return None


def _narrowed(ical: Any, master: Any, override: Any) -> Any:
    """Return an exception that stands for its own occurrence alone.

    A ranged one hands its range on to the occurrence after it first.
    """
    if _is_ranged(override):
        _extend_range(
            ical, master, override, _slots_after(master, override["RECURRENCE-ID"].dt)
        )
        del override["RECURRENCE-ID"].params["RANGE"]
    return override


def _override(ical: Any, occurrence: datetime | date) -> Any | None:
    target = to_utc(occurrence)
    for vevent in _overrides(ical):
        if to_utc(vevent["RECURRENCE-ID"].dt) == target:
            return vevent
    return None


def _new_override(ical: Any, master: Any, occurrence: datetime | date) -> Any:
    """Add an exception for an occurrence, copied from what it shows as now."""
    ranged = _governing(ical, master, occurrence)
    override = ICalEvent.from_ical((master if ranged is None else ranged).to_ical())
    for key in (*_RECURRING, "RECURRENCE-ID"):
        if key in override:
            del override[key]
    override.add("RECURRENCE-ID", vDDDTypes(_align(master, occurrence)))
    if ranged is None:
        _anchor_at(override, master, occurrence)
    else:
        _follow(override, master, ranged, occurrence)
    ical.add_component(override)
    return override


def _anchor_at(component: Any, master: Any, occurrence: datetime | date) -> None:
    """Move a component cloned from the master onto the occurrence."""
    aligned = _align(master, occurrence)
    delta = _wall(master, aligned) - _wall(master, master["DTSTART"].dt)
    _set_time(component, "dtstart", _rule_wall(master, occurrence) or aligned)
    if "DTEND" in component:
        _set_time(component, "dtend", shifted(master["DTEND"].dt, delta, _zone(master)))


def _rule_wall(master: Any, occurrence: datetime | date) -> datetime | None:
    """Return the occurrence as the rule itself dates it, or None if not on it.

    An occurrence in a DST gap arrives resolved to an instant, which converted
    back lands an hour past the slot; the rule still holds the wall clock.
    """
    recur = master.get("RRULE")
    dtstart = master["DTSTART"].dt
    if recur is None or not isinstance(dtstart, datetime):
        return None
    target = to_utc(occurrence)
    for count, moment in enumerate(rule_from(recur, dtstart)):
        if count > _MAX_OCCURRENCES:
            raise Refused("rrule_too_dense")
        if to_utc(moment) >= target:
            return moment if to_utc(moment) == target else None
    return None


def _drop_overrides(
    ical: Any,
    master: Any,
    occurrence: datetime | date,
    from_occurrence: bool,
    all_overrides: bool = False,
) -> None:
    """Remove overrides, but never the component _master() returned."""
    target = to_utc(occurrence)
    for vevent in _overrides(ical):
        if vevent is master:
            continue
        moment = to_utc(vevent["RECURRENCE-ID"].dt)
        if all_overrides or (moment >= target if from_occurrence else moment == target):
            ical.subcomponents.remove(vevent)


def _align(master: Any, occurrence: datetime | date) -> datetime | date:
    """Return the occurrence in the value type and zone the master DTSTART uses."""
    dtstart = master["DTSTART"].dt
    if not isinstance(dtstart, datetime):
        return occurrence.date() if isinstance(occurrence, datetime) else occurrence
    if not isinstance(occurrence, datetime):
        occurrence = datetime.combine(occurrence, time.min)
    if dtstart.tzinfo is None:
        # A floating series is dated in local terms; the frontend echoes an
        # aware id back.
        if occurrence.tzinfo is None:
            return occurrence
        # An instant has two wall clocks in a DST gap or fold, and only the
        # rule knows which one it produced.
        return _rule_wall(master, occurrence) or dt_util.as_local(occurrence).replace(
            tzinfo=None
        )
    return to_utc(occurrence)


def _add_exdate(master: Any, occurrence: datetime | date) -> None:
    """Cancel an occurrence, once. A retry must not append a second line."""
    aligned = _align(master, occurrence)
    target = to_utc(aligned)
    if any(to_utc(value) == target for value in date_values(master, "EXDATE")):
        return
    master.add("EXDATE", vDDDTypes(aligned))


def _is_occurrence(master: Any, occurrence: datetime | date) -> bool:
    target = to_utc(occurrence)
    # An excluded slot is not one; an override there would stay hidden.
    if any(to_utc(value) == target for value in date_values(master, "EXDATE")):
        return False
    return _has_slot(master, occurrence)


def _has_slot(master: Any, moment: datetime | date) -> bool:
    """Return whether the series produces this moment, excluded or not."""
    target = to_utc(moment)
    if target == to_utc(master["DTSTART"].dt):
        return True
    if master.get("RRULE") is not None and _on_rule(master, moment):
        return True
    return any(
        to_utc(start_of(value)) == target for value in date_values(master, "RDATE")
    )


def _series_empty(master: Any) -> bool:
    recur = master.get("RRULE")
    if recur is not None and not _bounded(recur):
        return False
    exdates = [to_utc(value) for value in date_values(master, "EXDATE")]
    remaining = rruleset()
    remaining.rdate(to_utc(master["DTSTART"].dt))
    for value in date_values(master, "RDATE"):
        remaining.rdate(to_utc(start_of(value)))
    if recur is not None:
        rule = rule_from(recur, master["DTSTART"].dt)
        for count, moment in enumerate(rule):
            if count > len(exdates):
                return False
            remaining.rdate(to_utc(moment))
    for value in exdates:
        remaining.exdate(value)
    return next(iter(remaining), None) is None


def _tail_document(
    ical: Any,
    master: Any,
    data: dict[str, Any],
    occurrence: datetime | date,
    own_address: str | None = None,
    addresses: list[str] | None = None,
    edited: bool = True,
    quiet: bool = False,
) -> ICalCalendar:
    """Return the tail of a split as a document of its own.

    The document, not its text, which caldav would run through vcal.fix. Only
    the series moves: a VTODO sharing the resource keeps its uid there.
    """
    source = ICalCalendar.from_ical(ical.to_ical())
    vevent = _master(source)
    target = to_utc(_align(master, occurrence))
    ranged = _governing(source, vevent, occurrence)
    if ranged is not None and to_utc(ranged["RECURRENCE-ID"].dt) < target:
        slots = chain([_align(master, occurrence)], _slots_after(vevent, occurrence))
        made = _extend_range(source, vevent, ranged, slots)
        if not edited and made is not None:
            _apply(made, _without_times(data), own_address)
    rewritten = _rule_rewritten(master, data)
    removed = rewritten and not data["rrule"]
    # The frontend names the exception's start when the split point carries
    # one, while the tail master is anchored on the rule slot.
    split = _override(source, occurrence)
    if split is not None and removed:
        data = {**_shown_span(split), **data}
        split = None
    baseline = split["DTSTART"].dt if split is not None else occurrence
    if not quiet:
        _ask_again(source, vevent, addresses)
    _anchor_at(vevent, master, occurrence)
    slot = vevent["DTSTART"].dt
    _apply(
        vevent,
        _without_rrule(_rebased(master, data, occurrence, baseline)),
        own_address,
    )
    move = _mover(vevent, slot)
    kept = _tail_rrule(master, occurrence)
    wanted = _wanted_rule(master, data, kept) if rewritten and not removed else None
    replaced = removed or (
        rewritten
        and (
            kept is None
            or not _same_rule(kept, slot, wanted, vevent["DTSTART"].dt, move)
        )
    )
    carried = [
        override
        for override in _overrides(source)
        if not removed and to_utc(override["RECURRENCE-ID"].dt) >= target
    ]
    if edited and split is not None and any(override is split for override in carried):
        _apply(split, _without_times(data), own_address)
    uid = _tail_uid(str(master["UID"]), occurrence)
    now = dt_util.utcnow()
    for component in (vevent, *carried):
        replace(component, "uid", uid)
        replace(component, "dtstamp", now)
        replace(component, "last-modified", now)
        replace(component, "sequence", None)
    _keep_dates(vevent, "RDATE", occurrence, before=False)
    _keep_dates(vevent, "EXDATE", occurrence, before=False)
    start = vevent["DTSTART"].dt
    if replaced:
        rule = None if wanted is None else framed_rule(wanted, start)
        replace(vevent, "rrule", rule)
        if wanted is None:
            _clear_dates(vevent)
        else:
            check_rule(vevent["RRULE"], start)
            if move:
                _shift_dates(vevent, move)
                for override in carried:
                    _shift_override(override, move, vevent, slot)
            _filter_dates(vevent, "EXDATE", partial(_has_slot, vevent))
            carried = [
                override
                for override in carried
                if _is_occurrence(vevent, override["RECURRENCE-ID"].dt)
            ]
    else:
        replace(vevent, "rrule", kept if wanted is None else framed_rule(wanted, start))
        if vevent.get("RRULE") is not None and not _self_anchored(vevent):
            raise Refused("rrule_mismatch")
        if move:
            _shift_dates(vevent, move)
            # A rule given in the editor's spelling carries its own end.
            recur = vevent.get("RRULE")
            if wanted is None and recur is not None and (until := recur.get("UNTIL")):
                recur["UNTIL"] = [move(until[0])]
                if _frame(start) != _frame(slot):
                    replace(vevent, "rrule", framed_rule(recur, start))
            for override in carried:
                _shift_override(override, move, vevent, slot)
    for override in carried if not quiet else ():
        _ask_again(source, override, addresses)
    zones = [sub for sub in source.subcomponents if sub.name == "VTIMEZONE"]
    # Master first: caldav reads the first non-timezone component, and a
    # RECURRENCE-ID there sends it looking for a uid that does not exist yet.
    source.subcomponents = [*zones, vevent, *carried]
    _share_organizer(source, vevent)
    return zoned_document(source)


def _share_organizer(ical: Any, source: Any) -> None:
    """Give the organizer an edit named on one component to those without one.

    RFC 6638 3.1 wants one organizer on every component of the object.
    """
    if (organizer := source.get("ORGANIZER")) is None:
        return
    for vevent in ical.walk("VEVENT"):
        if vevent is not source and "ORGANIZER" not in vevent:
            vevent.add("ORGANIZER", deepcopy(organizer), encode=False)


def _shown_span(component: Any) -> dict[str, Any]:
    """Return the start and end an exception shows, as event fields."""
    return {
        key.lower(): component[key].dt
        for key in ("DTSTART", "DTEND")
        if key in component
    }


def _rebased(
    master: Any,
    data: dict[str, Any],
    occurrence: datetime | date,
    baseline: datetime | date,
) -> dict[str, Any]:
    """Return the span moved off the exception's own start onto its rule slot."""
    if baseline == occurrence or "dtstart" not in data:
        return data
    if isinstance(data["dtstart"], datetime) != isinstance(baseline, datetime):
        return data
    back = _wall(master, occurrence) - _wall(master, baseline)
    moved = dict(data)
    for key in ("dtstart", "dtend"):
        if moved.get(key) is not None:
            moved[key] = shifted(moved[key], back, _zone(master))
    return moved


def _shift_override(
    override: Any, move: Callable[[Any], Any], master: Any, old_start: datetime | date
) -> None:
    """Move an exception with its series, RECURRENCE-ID included.

    Once the series changes between all-day and timed, the exception takes
    the length of the series: its own was counted in the other unit.
    """
    reframed = _frame(master["DTSTART"].dt) != _frame(old_start)
    for key in ("RECURRENCE-ID", "DTSTART", "DTEND"):
        if key in override:
            moved = move(override[key].dt)
            params = override[key].params
            del override[key]
            override.add(key, moved)
            if not reframed:
                override[key].params = params
            elif "RANGE" in params:
                override[key].params["RANGE"] = params["RANGE"]
    switched = isinstance(old_start, datetime) != isinstance(
        master["DTSTART"].dt, datetime
    )
    if switched and "DTSTART" in override:
        replace(override, "duration", None)
        replace(override, "dtend", None)
        if "DTEND" in master:
            length = master["DTEND"].dt - master["DTSTART"].dt
            override.add("DTEND", override["DTSTART"].dt + length)


def _tail_uid(uid: str, occurrence: datetime | date) -> str:
    """Return the uid of the series split off at an occurrence.

    Off the value as written, so a retry derives the same uid in every zone.
    """
    if isinstance(occurrence, datetime) and occurrence.tzinfo is not None:
        stamp = occurrence.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    else:
        stamp = as_datetime(occurrence).strftime("%Y%m%dT%H%M%S")
    return f"{uid}-{stamp}"


def _tail_rrule(master: Any, occurrence: datetime | date) -> vRecur | None:
    """Return the master's rule with COUNT reduced by the capped head."""
    rrule = master.get("RRULE")
    if rrule is None or _ends_before(master, occurrence):
        return None
    recur = vRecur(dict(rrule))
    if count := recur.get("COUNT"):
        recur["COUNT"] = [count[0] - _occurrences_before(master, occurrence)]
    return recur


def _occurrences_before(master: Any, occurrence: datetime | date) -> int:
    target = as_datetime(_align(master, occurrence))
    rule = rule_from(master["RRULE"], master["DTSTART"].dt)
    count = 0
    for moment in rule:
        if moment >= target:
            break
        count += 1
        if count > _MAX_OCCURRENCES:
            raise Refused("rrule_too_dense")
    return count


def _rule_rewritten(master: Any, data: dict[str, Any]) -> bool:
    """Return whether the fields carry a rule spelled otherwise than the stored one."""
    supplied = data.get("rrule")
    if supplied is None:
        return False
    if not supplied:
        return "RRULE" in master
    return (
        "RRULE" not in master
        or parse_rule(supplied).to_ical() != master["RRULE"].to_ical()
    )


def _wanted_rule(master: Any, data: dict[str, Any], kept: vRecur | None) -> vRecur:
    """Return the supplied rule for a tail, a COUNT of the whole series cut down.

    The editor echoes the COUNT of the whole series.
    """
    wanted = parse_rule(data["rrule"])
    count = master["RRULE"].get("COUNT") if "RRULE" in master else None
    if kept is not None and count and wanted.get("COUNT") == count:
        wanted["COUNT"] = kept["COUNT"]
    return wanted


def _next_on_rule(master: Any, occurrence: datetime | date) -> datetime | date | None:
    """Return the first occurrence the rule itself produces after a moment."""
    target = to_utc(occurrence)
    excluded = {to_utc(value) for value in date_values(master, "EXDATE")}
    rule = rule_from(master["RRULE"], master["DTSTART"].dt)
    for count, moment in enumerate(rule):
        if count > _MAX_OCCURRENCES:
            raise Refused("rrule_too_dense")
        if to_utc(moment) > target and to_utc(moment) not in excluded:
            return _align(master, moment)
    return None


def _detach_dates(
    calendar: caldav.Calendar,
    ical: Any,
    master: Any,
    data: dict[str, Any],
    occurrence: datetime | date,
    following: datetime | date,
    own_address: str | None,
    addresses: list[str] | None = None,
    quiet: bool = False,
) -> tuple[list[Any], dict[str, Any]]:
    """Write the added dates from a split up to the next rule slot as single events.

    Returns what was written and the edit moved onto that slot, where the
    series is then split. The dates and their exceptions leave the series.
    """
    split = _override(ical, occurrence)
    baseline = split["DTSTART"].dt if split is not None else occurrence
    delta = timedelta(0)
    if isinstance(data.get("dtstart"), datetime) == isinstance(baseline, datetime):
        delta = _wall(master, data.get("dtstart", baseline)) - _wall(master, baseline)
    low, high = to_utc(occurrence), to_utc(following)

    def leaving(value: Any) -> bool:
        return low <= to_utc(start_of(value)) < high

    moments = {
        to_utc(start_of(value)): start_of(value)
        for value in date_values(master, "RDATE")
        if leaving(value)
    }
    written = []
    for instant in sorted(moments):
        document = _alone(ical, master, moments[instant], addresses, quiet)
        vevent = _master(document)
        if instant == low:
            _apply(vevent, _without_rrule(data), own_address)
        else:
            _apply(vevent, _without_times(data), own_address)
            for key in ("DTSTART", "DTEND"):
                if delta and key in vevent:
                    moved = shifted(vevent[key].dt, delta, _zone(master))
                    replace(vevent, key.lower(), moved)
        written.append(
            save_document(
                calendar,
                zoned_document(document),
                as_todo=False,
                overwrite=True,
                quiet=quiet,
            )
        )
    ranged = _governing(ical, master, following)
    if ranged is not None and leaving(ranged["RECURRENCE-ID"].dt):
        slots = chain([following], _slots_after(master, following))
        made = _extend_range(ical, master, ranged, slots)
        if made is not None and to_utc(made["RECURRENCE-ID"].dt) != high:
            _apply(made, _without_times(data), own_address)
    _filter_dates(master, "RDATE", lambda value: not leaving(value))
    for override in _overrides(ical):
        if override is not master and leaving(override["RECURRENCE-ID"].dt):
            ical.subcomponents.remove(override)
    shown = _override(ical, following)
    target = following if shown is None else shown["DTSTART"].dt
    return written, _rebased(master, data, target, baseline)


def _alone(
    ical: Any,
    master: Any,
    moment: datetime | date,
    addresses: list[str] | None = None,
    quiet: bool = False,
) -> ICalCalendar:
    """Return one occurrence of a series as a document of its own."""
    source = ICalCalendar.from_ical(ical.to_ical())
    vevent = _override(source, moment)
    if vevent is None:
        vevent = ICalEvent.from_ical(_master(source).to_ical())
        _anchor_at(vevent, master, moment)
    for key in (*_RECURRING, "RECURRENCE-ID"):
        if key in vevent:
            del vevent[key]
    now = dt_util.utcnow()
    replace(vevent, "uid", _tail_uid(str(master["UID"]), moment))
    replace(vevent, "dtstamp", now)
    replace(vevent, "last-modified", now)
    replace(vevent, "sequence", None)
    if not quiet:
        _ask_again(source, vevent, addresses)
    zones = [sub for sub in source.subcomponents if sub.name == "VTIMEZONE"]
    source.subcomponents = [*zones, vevent]
    return source


def _self_anchored(master: Any) -> bool:
    """Return whether DTSTART is itself an occurrence of the rule."""
    rrule = master.get("RRULE")
    if rrule is None:
        return True
    start = as_datetime(master["DTSTART"].dt)
    return next(iter(rule_from(rrule, master["DTSTART"].dt)), None) == start


def _zone(component: Any) -> Any:
    """Return the zone the DTSTART is written in, None for a date or floating."""
    dtstart = component["DTSTART"].dt
    return dtstart.tzinfo if isinstance(dtstart, datetime) else None


def _frame(start: datetime | date) -> str:
    """Return what a start is written in: as a date, floating, or in a zone."""
    if not isinstance(start, datetime):
        return "date"
    return "floating" if start.tzinfo is None else str(start.tzinfo)


def _mover(master: Any, old_start: datetime | date) -> Callable[[Any], Any] | None:
    """Return how a date of the series follows its start, None if it stays.

    By wall clock, so the shift is stable across DST. A series that changed
    between all-day and timed, or its zone, has its dates written anew in
    the form of the new start: nine stays nine and a day stays the day.
    """
    new_start = master["DTSTART"].dt
    if _frame(new_start) == _frame(old_start):
        delta = _wall(master, new_start) - _wall(master, old_start)
        zone = _zone(master)
        return (lambda value: shifted(value, delta, zone)) if delta else None
    delta = _wall_at(new_start, new_start) - _wall_at(old_start, old_start)

    def move(value: Any) -> Any:
        wall = _wall_at(old_start, start_of(value)) + delta
        if not isinstance(new_start, datetime):
            return wall.date()
        return wall.replace(tzinfo=new_start.tzinfo)

    return move


def _wall(master: Any, value: datetime | date) -> datetime:
    """Return the value as wall-clock time in the DTSTART anchor."""
    return _wall_at(master["DTSTART"].dt, value)


def _wall_at(dtstart: datetime | date, value: datetime | date) -> datetime:
    """Return the value as wall-clock time in the anchor of a start."""
    if not isinstance(dtstart, datetime):
        day = value.date() if isinstance(value, datetime) else value
        return datetime.combine(day, time.min)
    zone = dtstart.tzinfo or dt_util.get_default_time_zone()
    if isinstance(value, datetime) and str(value.tzinfo) == str(zone):
        # Straight off the value: a spring-forward hour comes back an hour
        # later from a trip through UTC.
        return value.replace(tzinfo=None)
    return to_utc(value).astimezone(zone).replace(tzinfo=None)


def _on_rule(master: Any, occurrence: datetime | date) -> bool:
    # Both sides as instants: PEP 495 makes a wall clock in a DST gap or fold
    # compare unequal to the same instant in another zone.
    target = to_utc(_align(master, occurrence))
    rule = rule_from(master["RRULE"], master["DTSTART"].dt)
    for count, moment in enumerate(rule):
        moment = to_utc(moment)
        if moment >= target:
            return moment == target
        if count > _MAX_OCCURRENCES:
            raise Refused("rrule_too_dense")
    return False


def _ends_before(master: Any, occurrence: datetime | date) -> bool:
    """Return whether the rule's own occurrences all lie before the cutoff."""
    recur = master["RRULE"]
    if until := recur.get("UNTIL"):
        # As rule_from reads it: a DATE against a zoned start is midnight UTC.
        moment = until_frame(master["DTSTART"].dt, as_datetime(until[0]))
        return to_utc(moment) < to_utc(_align(master, occurrence))
    if count := recur.get("COUNT"):
        return _occurrences_before(master, occurrence) >= count[0]
    return False


def _has_occurrences_from(master: Any, occurrence: datetime | date) -> bool:
    if master.get("RRULE") is not None and not _ends_before(master, occurrence):
        return True
    return _has_dates_from(master, "RDATE", occurrence)


def _has_dates_from(component: Any, key: str, occurrence: datetime | date) -> bool:
    target = to_utc(occurrence)
    return any(
        to_utc(start_of(value)) >= target for value in date_values(component, key)
    )


def _head_uncapped(
    calendar: caldav.Calendar, uid: str, occurrence: datetime | date
) -> bool:
    try:
        ical = object_by_uid(calendar, uid).icalendar_instance
    except NETWORK_ERRORS:
        return False
    return _has_occurrences_from(_master(ical), occurrence)


def _discard(tail: Any) -> None:
    try:
        delete_resource(tail)
    except NETWORK_ERRORS as err:
        _LOGGER.warning(
            "The split-off series could not be removed after a failed update"
            " and may show duplicate events until the update is retried: %s",
            err,
        )


def _cap_series(master: Any, occurrence: datetime | date) -> None:
    rrule = master.get("RRULE")
    if rrule is None and "RDATE" not in master:
        raise Refused("not_recurring")
    # An UNTIL on a rule already ending before the cutoff would add occurrences.
    if rrule is not None and not _ends_before(master, occurrence):
        recur = vRecur(dict(rrule))
        recur.pop("COUNT", None)
        recur["UNTIL"] = [_until(master, occurrence)]
        replace(master, "rrule", recur)
    _keep_dates(master, "RDATE", occurrence, before=True)
    _keep_dates(master, "EXDATE", occurrence, before=True)


def _shift_dates(component: Any, move: Callable[[Any], Any]) -> None:
    for key in ("RDATE", "EXDATE"):
        if key not in component:
            continue
        entries = component[key]
        if not isinstance(entries, list):
            entries = [entries]
        moved = []
        for entry in entries:
            values = [move(item.dt) for item in holders(entry)]
            rebuilt = vDDDLists(values)
            if all(
                _frame(start_of(value)) == _frame(start_of(item.dt))
                for value, item in zip(values, holders(entry), strict=True)
            ):
                rebuilt.params = entry.params
            elif values and not isinstance(values[0], datetime):
                # icalendar names the zone of a list by itself, but not that
                # it holds dates.
                rebuilt.params["VALUE"] = "DATE"
            moved.append(rebuilt)
        del component[key]
        component[key] = moved if len(moved) > 1 else moved[0]


def _clear_dates(component: Any) -> None:
    for key in ("EXDATE", "EXRULE", "RDATE"):
        if key in component:
            del component[key]


def _keep_dates(
    component: Any, key: str, occurrence: datetime | date, before: bool
) -> None:
    """Keep the RDATE or EXDATE values on one side of the occurrence."""
    target = to_utc(occurrence)
    _filter_dates(
        component, key, lambda value: (to_utc(start_of(value)) < target) == before
    )


def _filter_dates(component: Any, key: str, keep: Callable[[Any], bool]) -> None:
    """Keep the RDATE or EXDATE values a test accepts.

    Lines are filtered one by one: merged, every value would share one TZID.
    """
    if key not in component:
        return
    entries = component[key]
    if not isinstance(entries, list):
        entries = [entries]
    kept_entries = []
    for entry in entries:
        items = holders(entry)
        kept = [item.dt for item in items if keep(item.dt)]
        if len(kept) == len(items):
            kept_entries.append(entry)
        elif kept:
            rebuilt = vDDDLists(kept)
            rebuilt.params = entry.params
            kept_entries.append(rebuilt)
    del component[key]
    if kept_entries:
        component[key] = kept_entries if len(kept_entries) > 1 else kept_entries[0]


_COARSE = frozenset({"DAILY", "WEEKLY", "MONTHLY", "YEARLY"})


def _until(master: Any, occurrence: datetime | date) -> datetime | date:
    """Return the start of the last occurrence the rule keeps before the cutoff.

    HA's editor shows the day of the UNTIL as the last one and rebuilds it
    with the start time.
    """
    aligned = _align(master, occurrence)
    if not isinstance(aligned, datetime):
        return aligned - timedelta(days=1)
    recur = master["RRULE"]
    kept = None
    # Walked from DTSTART, which only a rule of a day or more does quickly.
    if str((recur.get("FREQ") or [""])[0]).upper() in _COARSE and not any(
        key in recur for key in ("BYHOUR", "BYMINUTE", "BYSECOND")
    ):
        try:
            kept = rule_from(recur, master["DTSTART"].dt).before(aligned)
        except TypeError, ValueError:
            kept = None
    if kept is None:
        return aligned - timedelta(seconds=1)
    return to_utc(kept) if kept.tzinfo is not None else kept


def _apply(
    component: Any, data: dict[str, Any], own_address: str | None = None
) -> None:
    """Write the named fields onto a component, keyed on presence throughout.

    An absent key means "leave it" and a present None "clear it". The rule
    takes an empty string for that, since None is what an absent one looks
    like upstream.
    """
    zone = data.get(ATTR_TIME_ZONE)
    if "summary" in data:
        replace(component, "summary", data["summary"])
    if "dtstart" in data:
        if "dtend" not in data:
            _shift_end(component, data["dtstart"])
        _set_time(component, "dtstart", data["dtstart"], zone)
    if "dtend" in data:
        # RFC 5545 forbids DURATION alongside DTEND.
        replace(component, "duration", None)
        _set_time(component, "dtend", data["dtend"], zone)
    if zone is not None:
        for key in ("DTSTART", "DTEND"):
            held = component[key].dt if key in component else None
            if isinstance(held, datetime) and str(held.tzinfo) != str(zone):
                replace(component, key.lower(), to_utc(held).astimezone(zone))
    for key in ("description", "location"):
        if key in data:
            replace_text(component, key, data[key])
    if "rrule" in data:
        rrule = data["rrule"]
        recur = parse_rule(rrule) if rrule else None
        if recur is not None and "DTSTART" in component:
            recur = framed_rule(recur, component["DTSTART"].dt)
        replace(component, "rrule", recur)
        if recur is not None and "DTSTART" in component:
            check_rule(component["RRULE"], component["DTSTART"].dt)
    apply_extras(component, data, own_address)
    _check_span(component)


def _shift_end(component: Any, dtstart: datetime | date) -> None:
    """Move DTEND with DTSTART, so a start named on its own moves the event."""
    if "DTEND" not in component or "DTSTART" not in component:
        return
    old = component["DTSTART"].dt
    if isinstance(old, datetime) != isinstance(dtstart, datetime):
        return
    delta = _wall(component, dtstart) - _wall(component, old)
    _set_time(
        component, "dtend", shifted(component["DTEND"].dt, delta, _zone(component))
    )


def _without_times(data: dict[str, Any]) -> dict[str, Any]:
    """Return the fields without the rule and the span, which the series owns."""
    return {
        key: value
        for key, value in data.items()
        if key not in ("rrule", "dtstart", "dtend")
    }


def _without_rrule(data: dict[str, Any]) -> dict[str, Any]:
    """Return the fields with any recurrence rule left out.

    A rule belongs to the series, never to one occurrence or the tail.
    """
    return {key: value for key, value in data.items() if key != "rrule"}


def _check_span(component: Any) -> None:
    """RFC 5545: DTEND shares DTSTART's value type and never precedes it."""
    if "DTSTART" not in component or "DTEND" not in component:
        return
    start, end = component["DTSTART"].dt, component["DTEND"].dt
    if isinstance(start, datetime) != isinstance(end, datetime):
        raise Refused("mixed_time_types")
    if to_utc(end) < to_utc(start):
        raise Refused("end_before_start")


def _set_time(component: Any, key: str, value: Any, zone: Any = None) -> None:
    """Write a time in the anchor the component already uses, or in a zone named.

    Written as received, a summary-only edit would re-anchor a UTC, TZID or
    floating series and shift its occurrences across DST.
    """
    old = component[key].dt if key in component else None
    if zone is not None and isinstance(value, datetime):
        replace(component, key, value)
        return
    if (
        isinstance(old, datetime)
        and isinstance(value, datetime)
        and to_utc(old) == to_utc(value)
    ):
        return
    anchor = (
        old
        if old is not None
        else (component["DTSTART"].dt if "DTSTART" in component else None)
    )
    if isinstance(anchor, datetime) and isinstance(value, datetime):
        if anchor.tzinfo is None:
            value = dt_util.as_local(value).replace(tzinfo=None)
        elif str(value.tzinfo) != str(anchor.tzinfo):
            # A value already in the series zone keeps its wall clock, which
            # a trip through the instant would move out of a DST gap.
            value = value.astimezone(anchor.tzinfo)
    replace(component, key, value)


def _save(
    dav_event: caldav.Event,
    ical: Any,
    touched: Any | None,
    addresses: list[str] | None = None,
    tag: str | None = None,
    quiet: bool = False,
) -> None:
    """Write the object back over the version read, marking what the edit revised.

    A quiet edit is a personal one, no new version and announced to no one.
    """
    if touched is not None:
        stamp(touched, addresses, quiet)
    # An edit can introduce a TZID the object never defined. The document,
    # not its text, which caldav would run through vcal.fix.
    dav_event.icalendar_instance = zoned_document(ical)
    put_resource(dav_event, tag, quiet=quiet)
