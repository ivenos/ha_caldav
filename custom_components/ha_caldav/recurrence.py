"""Write operations for CalDAV events.

CalDAV has no occurrence-level call: the whole series lives in one calendar
object that is rewritten by hand. RFC 5545 requires EXDATE, RECURRENCE-ID and
UNTIL to follow DTSTART, in both value type and zone; a floating DTSTART keeps
them floating, a zoned one puts them in UTC.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterator
from contextlib import suppress
from copy import deepcopy
from datetime import UTC, date, datetime, time, timedelta
from functools import partial
from hashlib import sha256
from itertools import islice, takewhile
import logging
import re
from typing import Any

import caldav
from dateutil.rrule import rruleset
from homeassistant.util import dt as dt_util
from icalendar import (
    Calendar as ICalCalendar,
    Event as ICalEvent,
    vCalAddress,
    vDDDLists,
    vDDDTypes,
    vRecur,
    vText,
)

from .api import (
    as_written,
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
from .capability import may_change
from .connection import on_sogo
from .const import ATTR_ORGANIZER, ATTR_TIME_ZONE
from .errors import NETWORK_ERRORS, WRITE_ERRORS, Refused
from .extras import (
    alarm_key,
    apply_extras,
    as_datetime,
    check_rule,
    comparable_address,
    date_values,
    framed_rule,
    holders,
    move_onto_rule,
    parse_rule,
    replace,
    replace_text,
    reset_replies,
    rule_from,
    rule_parts,
    shifted,
    start_of,
    to_utc,
    until_frame,
)

_LOGGER = logging.getLogger(__name__)

_MAX_OCCURRENCES = 100_000

_RECURRING = ("RRULE", "RDATE", "EXDATE", "EXRULE")

_COMPARED = 500

_BY_MONTH = frozenset({"MONTHLY", "YEARLY"})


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
    ical = dav_event.icalendar_instance
    _name_days(ical)
    _drop_doubles(ical)
    held = ical.to_ical()
    master = _master(ical)
    # Aligned once: to_utc reads a bare date as local midnight and an aware
    # id as its own instant.
    occurrence = (
        None
        if recurrence_id is None
        else _align(master, parse_recurrence_id(recurrence_id))
    )
    if this_and_future and occurrence is not None:
        if _gone(ical, master, occurrence):
            raise Refused("occurrence_not_found", recurrence_id=recurrence_id)
        _back_on_its_slot(ical, master, occurrence, data)
        if "dtend" in data and "dtstart" not in data:
            data = {**data, "dtstart": _shown_start(ical, occurrence)}
    if from_editor:
        slot = _slot(ical, master, occurrence, data)
        data = _editor_rule(master, data, slot, occurrence)
    quiet = only_personal(data)
    if sogo := on_sogo(dav_event):
        _check_rights(dav_event)
    repeat = sogo and bool(_overrides(ical))
    save = partial(
        _save,
        dav_event,
        ical,
        addresses=addresses,
        tag=tag,
        quiet=quiet,
        repeat=repeat,
    )

    if occurrence is None:
        if data.get("rrule") and "RECURRENCE-ID" in master:
            # No series head here; a rule on a detached instance is inert.
            raise Refused("not_recurring")
        _update_series(ical, master, data, own_address, save, addresses, sogo=sogo)
        return

    if this_and_future and "RECURRENCE-ID" in master:
        raise Refused("not_recurring")

    if not this_and_future:
        _check_kept(ical, master)
        target = _exception(ical, master, occurrence, recurrence_id)
        before, compared = _timing(target), _compared(target)
        _apply(target, _without_rrule(data), own_address)
        if _timing(target) != before:
            _ask_again(ical, target, addresses)
        _share_organizer(ical, target)
        # Nextcloud follows the cancellation of a new exception with a request
        # that takes it back.
        unseen = _compared(target) == compared if sogo else _is_canceled(target)
        save(target, repeat=unseen)
        return

    first = _first_shown(ical, master, occurrence)
    whole = first or to_utc(occurrence) <= to_utc(master["DTSTART"].dt)
    rewritten = first and (
        _rule_rewritten(master, data) or _start_moved(ical, occurrence, data)
    )
    if not whole or rewritten or _may_mean_later(ical, master, occurrence):
        _check_kept(ical, master)
    if rewritten:
        data = _advance(master, occurrence, data)
        first = False
    if whole:
        # From the first occurrence onwards is the whole series. The frontend
        # names the start of an exception there, the master sits on the slot.
        start = master["DTSTART"].dt
        head = start if first or to_utc(occurrence) < to_utc(start) else occurrence
        split = _override(ical, occurrence)
        revised, stored = [], deepcopy(master)
        if split is not None and _rule_rewritten(master, data) and not data["rrule"]:
            data = {**_shown_span(split), **data}
            _take_on(master, split)
        else:
            if split is not None:
                before = _timing(split)
                own, data = _divided(master, split, data)
                _apply(split, own, own_address)
                if _timing(split) != before:
                    _ask_again(ical, split, addresses)
                revised.append(split)
            shown = occurrence if split is None else split["DTSTART"].dt
            data = _rebased(master, data, head, shown)
        _update_series(
            ical, master, data, own_address, save, addresses, revised, sogo, stored
        )
        return

    if "RRULE" not in master:
        raise Refused("not_recurring")
    # A scheduled copy follows a split only when its organizer announces it.
    vevents = ical.walk("VEVENT")
    if any(organized_elsewhere(item, addresses) for item in vevents):
        raise Refused("invitation_split")
    if quiet and any("ATTENDEE" in item for item in vevents):
        raise Refused("alarm_split")
    # RFC 2445 4.8.5.2 counts an EXRULE from DTSTART, which the tail moves.
    if "EXRULE" in master:
        raise Refused("event_exclusion_rule_not_kept")

    if not _has_occurrences_from(master, occurrence):
        raise Refused("occurrence_not_found", recurrence_id=recurrence_id)

    # RFC 4791 allows one UID per object; a derived UID lets a retry overwrite
    # the tail instead of duplicating it.
    document = _tail_document(
        ical, master, data, occurrence, held, own_address, addresses, quiet
    )
    if not sogo:
        _put_series_last(document)
    tail = save_document(calendar, document, as_todo=False, overwrite=True, quiet=quiet)
    before, dropped = deepcopy(master), []
    try:
        _cap_series(master, occurrence)
        dropped = _drop_overrides(ical, master, occurrence, from_occurrence=True)
        # Nextcloud refuses an object left with no instance at all.
        if _series_empty(master) and not _overrides(ical):
            delete_resource(dav_event, tag)
        else:
            _save(dav_event, ical, master, addresses, tag, quiet, repeat, before=before)
    except WRITE_ERRORS:
        # The server may have committed the cap before the timeout.
        if _head_untouched(calendar, uid, occurrence, dropped):
            _discard(tail)
        else:
            _LOGGER.warning(
                "Keeping the split-off series; the head state could not be"
                " verified after a failed update"
            )
        raise


def _check_rights(dav_event: caldav.Event) -> None:
    """Refuse a change SOGo would answer with success but not save."""
    if not may_change(dav_event):
        raise caldav.error.AuthorizationError(str(dav_event.url))


def _update_series(
    ical: Any,
    master: Any,
    data: dict[str, Any],
    own_address: str | None,
    save: Callable[..., None],
    addresses: list[str] | None = None,
    revised: Collection[Any] = (),
    sogo: bool = False,
    stored: Any | None = None,
) -> None:
    """Apply an edit to every occurrence of a series and save it."""
    # As written, not as an instant: to_utc reads a bare date as local midnight.
    old_start = master["DTSTART"].dt
    old_timing = _timing(master)
    old_rule = master.get("RRULE")
    old_text = _rule_string(master)
    before, revised = stored or deepcopy(master), list(revised)
    _apply(master, data, own_address)
    recur = master.get("RRULE")
    if recur is not None and (
        old_rule is None or rule_parts(recur) != rule_parts(old_rule)
    ):
        move_onto_rule(master, recur, master["DTSTART"].dt)
    if ATTR_ORGANIZER in data:
        for override in _overrides(ical):
            if override is not master:
                apply_extras(override, {ATTR_ORGANIZER: data[ATTR_ORGANIZER]})
                revised.append(override)
    else:
        _share_organizer(ical, master)
    new_start = master["DTSTART"].dt
    move, kept, stays = _exception_mover(master, old_rule, old_start, recur)
    start_moved = move is not None or to_utc(new_start) != to_utc(old_start)
    rule_changed = _rule_string(master) != old_text and not _same_rule(
        old_rule, old_start, recur, new_start, move
    )
    if move and _rule_string(master) == old_text and recur and recur.get("UNTIL"):
        # A rule left as it was ends where it did relative to the series; one
        # at the end of time stays there.
        with suppress(OverflowError):
            recur["UNTIL"] = [_end_along(recur, old_start, new_start, move, stays)]
            if _frame(new_start) != _frame(old_start):
                replace(master, "rrule", framed_rule(recur, new_start))
    if (
        start_moved
        and (not rule_changed or _same_parts(old_rule, recur))
        and not _self_anchored(master)
        and not _days_follow(old_rule, old_start, recur, new_start, move)
    ):
        raise Refused("rrule_mismatch")
    if rule_changed or start_moved:
        _check_kept(ical, master)
        if recur is not None and "EXRULE" in master:
            raise Refused("event_exclusion_rule_not_kept")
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
            others = [item for item in _overrides(ical) if item is not master]
            for override in _shift_exceptions(others, master, old_start, kept, stays):
                _ask_again(ical, override, addresses)
                revised.append(override)
            _shift_dates(master, kept)
            if rule_changed or stays:
                for override in _fitted(master, _overrides(ical), stays):
                    if override is not master:
                        ical.subcomponents.remove(override)
    if start_moved or rule_changed or _timing(master) != old_timing:
        _ask_again(ical, master, addresses)
    for override in _overrides(ical):
        if override is master:
            continue
        timing = _timing(override)
        if _follow_series(override, before, master, sogo):
            revised.append(override)
        if _timing(override) != timing:
            _ask_again(ical, override, addresses)
    # A moved exception is a new one to Nextcloud, as in update_event, and so is
    # any to a new guest.
    invited = _attendees(master).keys() - _attendees(before).keys()
    unseen = {"repeat": True} if (move or invited) and _canceled(ical) else {}
    save(master, revised=revised, before=before, **unseen)


_OWN = frozenset(
    {
        *_RECURRING,
        "RECURRENCE-ID",
        "UID",
        "DTSTART",
        "DTEND",
        "DURATION",
        "DTSTAMP",
        "CREATED",
        "LAST-MODIFIED",
        "SEQUENCE",
        "ORGANIZER",
        "ATTENDEE",
        "REQUEST-STATUS",
    }
)


def _follow_series(override: Any, before: Any, series: Any, sogo: bool = False) -> bool:
    """Give an exception what an edit changed on its series and it had the same.

    An answer to one date makes a server store an exception that differs from
    the series in nothing else.
    """
    held = override.to_ical()
    for key in (before.keys() | series.keys()) - _OWN:
        new = _lines(series, key)
        if new == _lines(before, key):
            continue
        canceled = key == "STATUS" and _is_canceled(series)
        if canceled or _lines(override, key) == _lines(before, key):
            override.pop(key, None)
            if key in series:
                override[key] = deepcopy(series[key])
    _follow_attendees(override, before, series, sogo)
    old, new = _alarms(before), _alarms(series)
    if new != old and _reminders(override) == _reminders(before):
        override.subcomponents = [
            part for part in override.subcomponents if part.name != "VALARM"
        ] + deepcopy([part for part in series.subcomponents if part.name == "VALARM"])
    length = _length(series)
    if (
        length != _length(before)
        and _length(override) == _length(before)
        and _all_day(override["DTSTART"].dt) == _all_day(before["DTSTART"].dt)
    ):
        replace(override, "duration", None)
        _set_time(override, "dtend", override["DTSTART"].dt + length)
    return override.to_ical() != held


def _follow_attendees(override: Any, before: Any, series: Any, sogo: bool) -> None:
    """Invite to an exception, or uninvite from it, whom an edit did on its series.

    SOGo adds who is new to the series to its exceptions itself, listed or not.
    """
    old, new, own = (_attendees(item) for item in (before, series, override))
    kept = {
        address: line
        for address, line in own.items()
        if address in new or address not in old
    }
    added = {
        address: deepcopy(line)
        for address, line in new.items()
        if address not in old and address not in own and not sogo
    }
    organizer = comparable_address(str(override.get("ORGANIZER", "")))
    if old and not new and kept.keys() == {organizer}:
        kept = {}
    if added or len(kept) != len(own):
        override.pop("ATTENDEE", None)
        for line in (*kept.values(), *added.values()):
            override.add("ATTENDEE", line, encode=False)


def _attendees(component: Any) -> dict[str, Any]:
    held = component.get("ATTENDEE")
    lines = held if isinstance(held, list) else [] if held is None else [held]
    return {comparable_address(str(line)): line for line in lines}


def _lines(component: Any, key: str) -> list[tuple[bytes, dict[str, Any]]]:
    held = component.get(key)
    values = held if isinstance(held, list) else [] if held is None else [held]
    return [
        (value.to_ical(), dict(getattr(value, "params", {}) or {})) for value in values
    ]


def _alarms(component: Any) -> list[bytes]:
    return [part.to_ical() for part in component.subcomponents if part.name == "VALARM"]


def _reminders(component: Any) -> list[str]:
    """Return the alarms as Home Assistant shows them.

    Apple gives each one a UID of its own, DAVx5 the title of its event.
    """
    alarms = (part for part in component.subcomponents if part.name == "VALARM")
    return sorted(str(key) for part in alarms if (key := alarm_key(part)) is not None)


def _canceled(ical: Any) -> set[datetime]:
    return {
        to_utc(item["RECURRENCE-ID"].dt)
        for item in _overrides(ical)
        if _is_canceled(item)
    }


def _gone(ical: Any, master: Any, occurrence: datetime | date) -> bool:
    """Return whether a series lost the occurrence since it was read.

    Another app deleted it, or a write whose answer got lost moved the series,
    and to repeat that one would move it once more.
    """
    if (override := _override(ical, occurrence)) is not None:
        return _is_canceled(override)
    if _excluded(master, occurrence):
        return True
    target = to_utc(occurrence)
    if any(to_utc(start_of(value)) == target for value in date_values(master, "RDATE")):
        return False
    try:
        return master.get("RRULE") is not None and not _has_slot(master, occurrence)
    except Refused:
        return False


def _is_canceled(item: Any) -> bool:
    return str(item.get("STATUS", "")).upper() == "CANCELLED"


def _fitted(master: Any, overrides: list[Any], stays: bool) -> list[Any]:
    """Drop the excluded dates the rule doesn't give, and return such exceptions.

    Where the exceptions stay on their days, the start may be put on one deleted
    before, which then shows again.
    """
    start = to_utc(master["DTSTART"].dt)
    _filter_dates(
        master,
        lambda value: (
            _has_slot(master, value) and not (stays and to_utc(value) == start)
        ),
    )
    return [
        item
        for item in overrides
        if not _is_occurrence(master, rid := item["RECURRENCE-ID"].dt)
        or (stays and _is_canceled(item) and to_utc(rid) == start)
    ]


def _first_shown(ical: Any, master: Any, occurrence: datetime | date) -> bool:
    """Return whether an occurrence is the first left of a series without its start.

    Home Assistant shows no excluded occurrence, so its dialog reaches such a
    series as a whole only there.
    """
    if "RECURRENCE-ID" in master:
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
    if "RRULE" not in master:
        added = {to_utc(start_of(value)) for value in date_values(master, "RDATE")}
        return min(added - excluded, default=None) == target
    shown = next(
        (slot for slot in _slots_after(master, head) if to_utc(slot) not in canceled),
        None,
    )
    return shown is not None and to_utc(shown) == target


def _shown_start(ical: Any, occurrence: datetime | date) -> datetime | date:
    split = _override(ical, occurrence)
    start = occurrence if split is None else split["DTSTART"].dt
    return dt_util.as_local(to_utc(start)) if isinstance(start, datetime) else start


def _start_moved(ical: Any, occurrence: datetime | date, data: dict[str, Any]) -> bool:
    return "dtstart" in data and to_utc(data["dtstart"]) != to_utc(
        _shown_start(ical, occurrence)
    )


def _advance(
    master: Any, occurrence: datetime | date, data: dict[str, Any]
) -> dict[str, Any]:
    """Start a series at an occurrence with none shown before it.

    Returns the edit with the COUNT the editor echoes for the whole series cut
    down to what is left.
    """
    kept = _tail_rrule(master, occurrence)
    if data.get("rrule"):
        if "EXRULE" in master:
            raise Refused("event_exclusion_rule_not_kept")
        wanted = _wanted_rule(master, data, kept)
        data = {**data, "rrule": wanted.to_ical().decode("utf-8")}
    replace(master, "rrule", kept)
    _keep_dates(master, occurrence, before=False)
    _anchor_at(master, master, occurrence)
    return data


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


def _slot(
    ical: Any, master: Any, occurrence: datetime | date | None, data: dict[str, Any]
) -> datetime | date:
    """Return the start picked as a slot of the series.

    An occurrence may show off its own slot, and one made all-day leaves the
    series its time.
    """
    start = data.get("dtstart", master["DTSTART"].dt)
    if occurrence is None or "RECURRENCE-ID" in master or "dtstart" not in data:
        return start
    split = _override(ical, occurrence)
    if split is None or "DTSTART" not in split:
        return start
    shown, slot = split["DTSTART"].dt, split["RECURRENCE-ID"].dt
    if _all_day(shown) and _all_day(start):
        return shifted(slot, start - shown, _zone(master))
    if _all_day(shown) or _all_day(start):
        back = _day_shown(slot) - _day_shown(shown)
    else:
        back = _wall(master, slot) - _wall(master, shown)
    return shifted(start, back, _zone(master))


def _back_on_its_slot(
    ical: Any, master: Any, occurrence: datetime | date, data: dict[str, Any]
) -> None:
    """Put an exception moved off its slot back on it once an edit picks another day.

    The day picked is then the one the series is meant to take, and the
    exception moves there with the series.
    """
    split = _override(ical, occurrence)
    if split is None or "dtstart" not in data:
        return
    start = split["DTSTART"].dt
    if _day_shown(data["dtstart"]) == _day_shown(start):
        return
    back = _wall(master, split["RECURRENCE-ID"].dt) - _wall(master, start)
    for key in ("DTSTART", "DTEND"):
        if key in split:
            replace(split, key.lower(), shifted(split[key].dt, back, _zone(master)))


def _day_shown(value: datetime | date) -> date:
    local = _local(value)
    return local.date() if isinstance(local, datetime) else local


def _editor_rule(
    master: Any,
    data: dict[str, Any],
    slot: datetime | date,
    occurrence: datetime | date | None,
) -> dict[str, Any]:
    """Return the edit with the rule the Home Assistant editor meant."""
    sent, stored = data.get("rrule"), master.get("RRULE")
    if not sent:
        return data
    new, held = parse_rule(sent), master["DTSTART"].dt
    shown, own = _local(data.get("dtstart", held)), _in_zone_of(slot, held)
    if left := _end_as_stored(master, new):
        new["UNTIL"] = [left]
    old = held if occurrence is None else occurrence
    rule = new
    if stored is not None:
        rule = _rule_meant(stored, new, held, old, slot, own, shown)
        if (
            _day_shown(slot) != _day_shown(old)
            and rule_parts({**rule, "INTERVAL": [1]})
            == rule_parts({**stored, "INTERVAL": [1]})
            and not _first_is(_endless(rule), own)
        ):
            raise Refused("rrule_mismatch")
    end = _end_shown(master, new, rule, old, slot, own, shown)
    if end is None:
        end = _end_sent(new, held, old, slot, own, shown)
    if end is not None:
        if _all_day(shown) and isinstance(end, datetime):
            end = _day_shown(end)
        rule["UNTIL"] = [end]
    elif rule is new and not left:
        return data
    return {**data, "rrule": rule.to_ical().decode("utf-8")}


def _several_in_a_round(rule: Any) -> bool:
    """Return whether a monthly or yearly rule names more than one date in each."""
    named = ("BYSETPOS",) if "BYSETPOS" in rule else ("BYMONTH", "BYMONTHDAY", "BYDAY")
    return _part(rule, "FREQ") in _BY_MONTH and any(
        len(rule.get(key, [])) > 1 for key in named
    )


def _end_as_stored(master: Any, new: Any) -> datetime | date | None:
    """Return the end sent put back on the day stored, where it was left as shown."""
    held, ends = master["DTSTART"].dt, master.get("RRULE", {}).get("UNTIL")
    until = new.get("UNTIL", [None])[0]
    # A rule nobody changed comes back as stored.
    if until is None or not ends or not _all_day(held) or until == ends[0]:
        return None
    end, shown = _end_days(ends[0])
    if shown == end or _day_shown(until) != shown:
        return None
    return shifted(until, end - shown, dt_util.get_default_time_zone())


def _end_days(ends: datetime | date) -> tuple[date, date]:
    """Return the last day of a whole-day series, as stored and as the editor shows it.

    rrule.js reads a value without a zone as UTC. Nextcloud Calendar ends such a
    series at midnight of the browser's time zone, the day before in UTC.
    """
    moment = as_datetime(ends)
    moment = moment.replace(tzinfo=UTC) if moment.tzinfo is None else to_utc(moment)
    return moment.date(), _day_shown(moment)


def _end_sent(
    new: Any,
    held: datetime | date,
    old: datetime | date,
    slot: datetime | date,
    own: datetime | date,
    shown: datetime | date,
) -> datetime | date | None:
    """Return the end picked in the editor as the series counts it, None if as sent."""
    until = new.get("UNTIL", [None])[0]
    if _all_day(slot) and not _all_day(held) and isinstance(until, datetime):
        # The switch to all-day leaves the UNTIL of the times it had.
        day = _wall_at(held, until).date()
        return day + (_day_shown(old) - _wall_at(held, old).date())
    if not _all_day(slot) and _on_the_day_shown(until, shown):
        # The editor ends the last day at the time shown, which an occurrence
        # moved off its slot or a series in another time zone doesn't have there.
        last = shifted(own, _day_shown(until) - _day_shown(slot), own.tzinfo)
        return last if last.tzinfo is None else to_utc(last)
    return None


def _rule_meant(
    stored: Any,
    new: Any,
    held: datetime | date,
    old: datetime | date,
    slot: datetime | date,
    own: datetime | date,
    shown: datetime | date,
) -> Any:
    """Return the rule sent with the parts the editor lost, or as it is.

    Once the start moves, ha-recurrence-rule-editor.ts rebuilds the rule from
    the parts it shows and takes a single day from the start as the browser's
    time zone reads it, also from an occurrence moved off its slot or a start
    another app put off its rule.
    """
    crossed = _days_crossed(old, slot, held)
    retimed_off_rule = (
        to_utc(shown) != to_utc(held)
        and _day_shown(slot) == _day_shown(held)
        and not _first_is(stored, held)
    )
    meant = _unchanged(stored, shown)
    every = _part(new, "INTERVAL")
    respaced = every != _part(stored, "INTERVAL") and _part(stored, "FREQ") != "DAILY"
    if respaced:
        meant["INTERVAL"] = [int(every)]
    if (retimed_off_rule or _hidden_from_editor(stored)) and (
        rule_parts(new) == rule_parts(meant)
    ):
        kept = _endless(stored)
        kept.update({k: v for k, v in new.items() if k in ("COUNT", "UNTIL")})
        if respaced:
            kept["INTERVAL"] = meant["INTERVAL"]
        if retimed_off_rule:
            return kept
        if _part(stored, "FREQ") == "WEEKLY" and len(stored.get("BYDAY", [])) == 1:
            kept["BYDAY"] = [_WEEKDAYS[own.weekday()]]
        else:
            kept = _on_days_after(kept, crossed)
        # Only a day of the month reads the same from the start alone.
        if (
            not set(stored) <= {*_EDITOR_PARTS, "WKST", "BYMONTH", "BYMONTHDAY"}
            or _several_in_a_round(stored)
            or _first_is(_endless(kept), own)
            or not _first_is(_endless(new), own)
        ):
            return kept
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
    elif crossed and new.get("BYDAY") == stored.get("BYDAY"):
        fixed = _on_days_after(new, crossed)
    else:
        return new
    return fixed


def _end_shown(
    master: Any,
    new: Any,
    meant: Any,
    old: datetime | date,
    slot: datetime | date,
    own: datetime | date,
    shown: datetime | date,
) -> datetime | date | None:
    """Return the end the rule meant takes with an edit that left it as shown.

    None where the end sent stands.
    """
    stored, until = master.get("RRULE"), new.get("UNTIL", [None])[0]
    if stored is None or until is None:
        return None
    if not _another_day_of_month(stored, new) and not (
        to_utc(slot) != to_utc(old)
        and rule_parts(new)
        in (rule_parts(stored), rule_parts(_unchanged(stored, shown)))
    ):
        return None
    end = _end_moved(master, until, old, slot)
    if end is None:
        return None
    if _part(stored, "FREQ") in _BY_MONTH:
        end = _end_in_month(stored, master["DTSTART"].dt, old, meant, own) or end
    if _part(stored, "INTERVAL") != _part(new, "INTERVAL") and (
        _day_shown(end) < _day_shown(until)
    ):
        return None
    return end


def _end_moved(
    master: Any, until: Any, old: datetime | date, slot: datetime | date
) -> datetime | date | None:
    """Return the end of a series moved along with its start.

    None unless the edit left the end at the day the editor shows for it. That
    day may be the first one cut off: Nextcloud Calendar ends a series a second
    before it. A rule for several weekdays keeps them, so only the time of its
    end moves.
    """
    held, ends = master["DTSTART"].dt, master["RRULE"].get("UNTIL")
    if not ends or until is None:
        return None
    days = _day_shown(slot) - _day_shown(old)
    stays = days if len(master["RRULE"].get("BYDAY", [])) > 1 else timedelta(0)
    if _all_day(held):
        end, shown = _end_days(ends[0])
        if _day_shown(until) not in {end, shown}:
            return None
        return end + days - stays
    end = until_frame(held, ends[0])
    shown = {_day_shown(end)}
    if isinstance(end, datetime) and end.tzinfo is None:
        # It reads a floating end as UTC too.
        shown.add(_day_shown(end.replace(tzinfo=UTC)))
    if _day_shown(until) not in shown:
        return None
    if (last := _last_date(master["RRULE"], held)) is None:
        return None
    if _all_day(slot):
        return _day_shown(last) + days - stays
    move = _wall(master, slot) - _wall(master, old) - stays
    return shifted(last, move, _zone(master))


def _another_day_of_month(stored: Any, new: Any) -> bool:
    """Return whether two monthly rules name their day alike, but another one."""
    return (
        _part(stored, "FREQ") == _part(new, "FREQ") == "MONTHLY"
        and ("BYDAY" in stored) == ("BYDAY" in new)
        and rule_parts(stored) != rule_parts(new)
    )


def _end_in_month(
    stored: Any,
    held: datetime | date,
    old: datetime | date,
    new: Any,
    start: datetime | date,
) -> datetime | date | None:
    """Return the end that has a monthly rule reach the month the stored one did.

    None for one with several dates in a month.
    """
    dates = list(islice(rule_from(stored, held), _MAX_OCCURRENCES))
    if not 0 < len({*map(_month, dates)}) == len(dates) < _MAX_OCCURRENCES:
        return None
    last, first, old = dates[-1], as_datetime(start), _wall_at(held, old)
    months = (last.year + first.year - old.year) * 12 + last.month + first.month
    year, month = divmod(months - old.month, 12)
    limit = datetime(year, month + 1, 1, tzinfo=first.tzinfo)
    last = max(takewhile(limit.__gt__, rule_from(_endless(new), start)), default=None)
    return last if last is None or last.tzinfo is None else to_utc(last)


def _end_along(
    rule: Any,
    old_start: datetime | date,
    new_start: datetime | date,
    move: Callable[[Any], Any],
    stays: bool,
) -> datetime | date:
    """Return the end of a rule that keeps its parts while its start moves.

    From the last date itself once the series becomes whole-day, as the UNTIL
    may be a second before the first date cut off.
    """
    if _part(rule, "FREQ") in _BY_MONTH and not stays:
        end = _end_in_month(rule, old_start, old_start, rule, new_start)
        if end is not None:
            return end.date() if _all_day(new_start) else end
    if isinstance(old_start, datetime) and not isinstance(new_start, datetime):
        return move(_last_date(rule, old_start) or rule["UNTIL"][0])
    return move(rule["UNTIL"][0])


def _last_date(rule: Any, start: datetime | date) -> datetime | None:
    """Return the last date a rule with an end gives a timed series.

    None where that takes too long to tell or there is none.
    """
    if not _by_the_day(rule):
        return None
    dates = list(islice(rule_from(rule, start), _MAX_OCCURRENCES))
    if not 0 < len(dates) < _MAX_OCCURRENCES:
        return None
    last = dates[-1]
    return last if last.tzinfo is None else to_utc(last)


def _by_the_day(rule: Any) -> bool:
    """Return whether a rule gives one date a day at most, walked quickly."""
    return _part(rule, "FREQ") in _COARSE and not any(
        key in rule for key in ("BYHOUR", "BYMINUTE", "BYSECOND")
    )


def _days_crossed(
    old: datetime | date, new: datetime | date, held: datetime | date
) -> int:
    """Return the days a move takes in the zone of the series beyond those shown."""
    own = _wall_at(held, new).date() - _wall_at(held, old).date()
    return (own - (_day_shown(new) - _day_shown(old))).days


def _on_days_after(rule: Any, days: int) -> vRecur:
    """Return a rule for several weekdays with each of them days later."""
    moved, weekdays = vRecur(dict(rule)), [str(day) for day in rule.get("BYDAY", [])]
    if (
        not days
        or _part(rule, "FREQ") != "WEEKLY"
        or len(weekdays) < 2
        or not set(weekdays) <= set(_WEEKDAYS)
    ):
        return moved

    def after(day: str) -> str:
        return _WEEKDAYS[(_WEEKDAYS.index(day) + days) % 7]

    moved["BYDAY"] = [after(day) for day in weekdays]
    if _part(rule, "INTERVAL") != "1":
        # RFC 5545 3.3.10 counts the weeks of an INTERVAL from WKST.
        moved["WKST"] = [after(_part(rule, "WKST") or "MO")]
    return moved


def _on_the_day_shown(until: Any, shown: Any) -> bool:
    """Return whether an UNTIL is the last day the editor names for a start."""
    if not isinstance(until, datetime) or not isinstance(shown, datetime):
        return until is not None and _all_day(until) and _all_day(shown)
    return _local(until).time() == shown.time()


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
    return _follows(old, old_start, new, new_start, move, limit)


def _follows(
    old: Any,
    old_start: datetime | date,
    new: Any,
    new_start: datetime | date,
    move: Callable[[Any], Any] | None,
    limit: int,
) -> bool:
    moved = [
        as_datetime(move(moment) if move else moment)
        for moment in islice(rule_from(old, old_start), limit)
    ]
    return moved == list(islice(rule_from(new, new_start), limit))


def _days_follow(
    old: Any,
    old_start: datetime | date,
    new: Any,
    new_start: datetime | date,
    move: Callable[[Any], Any] | None,
) -> bool:
    """Return whether the dates of a rule moved as its start did, its end aside."""
    return _follows(_endless(old), old_start, _endless(new), new_start, move, _COMPARED)


def _days_stay(
    old: Any,
    old_start: datetime | date,
    new: Any,
    new_start: datetime | date,
    move: Callable[[Any], Any] | None,
) -> bool:
    """Return whether the next date of a rule stays one from another start on."""
    moved = (
        as_datetime(move(moment) if move else moment)
        for moment in rule_from(_endless(old), old_start)
    )
    day = next((moment for moment in moved if moment > as_datetime(new_start)), None)
    given = rule_from(_endless(new), new_start)
    return day is not None and day == next((m for m in given if m >= day), None)


def _endless(rule: Any) -> vRecur:
    return vRecur({k: v for k, v in rule.items() if k not in ("COUNT", "UNTIL")})


def _same_parts(old: Any, new: Any) -> bool:
    """Return whether two rules differ in nothing but their spelling and their end."""
    return old is not None and new is not None and rule_parts(old) == rule_parts(new)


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
        _delete_whole(dav_event, addresses, tag)
        return

    ical = dav_event.icalendar_instance
    _name_days(ical)
    _drop_doubles(ical)
    master = _master(ical)
    occurrence = _align(master, parse_recurrence_id(recurrence_id))
    if sogo := on_sogo(dav_event):
        _check_rights(dav_event)
    repeat = sogo and bool(_overrides(ical))

    if this_and_future:
        if "RECURRENCE-ID" in master and len(ical.walk("VEVENT")) > 1:
            # No series head, so which instance stands in for it is the
            # order the server listed them in.
            raise Refused("not_recurring")
        if _gone(ical, master, occurrence):
            raise Refused("occurrence_not_found", recurrence_id=recurrence_id)
        if to_utc(occurrence) <= to_utc(master["DTSTART"].dt) or _first_shown(
            ical, master, occurrence
        ):
            if _may_mean_later(ical, master, occurrence):
                _check_kept(ical, master)
            _delete_whole(dav_event, addresses, tag)
            return
    _check_kept(ical, master)
    before = deepcopy(master)
    if this_and_future:
        if any(organized_elsewhere(item, addresses) for item in ical.walk("VEVENT")):
            raise Refused("invitation_shortened")
        _cap_series(master, occurrence)
        _drop_overrides(ical, master, occurrence, from_occurrence=True)
    elif "RECURRENCE-ID" in master:
        target = _override(ical, occurrence)
        if target is None:
            raise Refused("occurrence_not_found", recurrence_id=recurrence_id)
        remaining = [
            v for v in _overrides(ical) if v is not target and not _is_canceled(v)
        ]
        if not remaining:
            _delete_whole(dav_event, addresses, tag)
            return
        invited = organized_elsewhere(target, addresses)
        if repeat and invited:
            _decline(dav_event, ical, target, addresses, tag)
            return
        if invited:
            ical, tag = _declined_first(dav_event, [target], addresses, tag)
            target = _override(ical, occurrence)
        ical.subcomponents.remove(target)
        _save(dav_event, ical, None, addresses, tag, quiet=invited)
        return
    else:
        if "RRULE" not in master:
            raise Refused("not_recurring")
        if repeat and organized_elsewhere(master, addresses):
            target = _exception(ical, master, occurrence, recurrence_id)
            _decline(dav_event, ical, target, addresses, tag)
            return
        if (
            _override(ical, occurrence) is None
            and not _excluded(master, occurrence)
            and _gone(ical, master, occurrence)
        ):
            raise Refused("occurrence_not_found", recurrence_id=recurrence_id)
        _add_exdate(master, occurrence)
        _drop_overrides(ical, master, occurrence, from_occurrence=False)
        if _series_empty(master) and not _overrides(ical):
            delete_resource(dav_event, tag)
            return

    _save(dav_event, ical, master, addresses, tag, repeat=repeat, before=before)


def _delete_whole(
    dav_event: caldav.Event, addresses: list[str] | None, tag: str | None
) -> None:
    """Delete an event, declining it first where the account has single dates only."""
    vevents = dav_event.icalendar_instance.walk("VEVENT")
    declines = (
        not on_sogo(dav_event)
        and all("RECURRENCE-ID" in item for item in vevents)
        and any(
            _invited(item, addresses or []) and organized_elsewhere(item, addresses)
            for item in vevents
        )
    )
    if declines:
        _, tag = _declined_first(dav_event, vevents, addresses, tag)
    delete_resource(dav_event, tag, quiet=declines)


def _declined_first(
    dav_event: caldav.Event,
    components: list[Any],
    addresses: list[str] | None,
    tag: str | None,
) -> tuple[Any, str | None]:
    """Decline dates about to be deleted, and return the event as stored then.

    Without the series, sabre answers a DELETE with a 500 and a date left out
    with nothing.
    """
    _answer(components, "DECLINED", addresses or [])
    dav_event.icalendar_instance = as_written(dav_event.icalendar_instance)
    put_resource(dav_event, tag)
    dav_event.load()
    return dav_event.icalendar_instance, held_etag(dav_event, None)


def _decline(
    dav_event: caldav.Event,
    ical: Any,
    target: Any,
    addresses: list[str] | None,
    tag: str | None,
) -> None:
    """Hide one date from an invited account and decline it.

    In a series with exceptions SOGo passes on no excluded date, and answers a
    removed exception with a 403 or for the other dates.
    """
    _answer([target], "DECLINED", addresses or [])
    replace(target, "status", "CANCELLED")
    _put_last(ical, target)
    dav_event.icalendar_instance = as_written(ical)
    put_resource(dav_event, tag)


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
    components = instance.walk("VEVENT")
    if recurrence_id is not None:
        _name_days(instance)
        master = _master(instance)
        if _ranged(instance):
            raise Refused("event_ranged_change_not_kept")
        occurrence = _align(master, parse_recurrence_id(recurrence_id))
        if _override(instance, occurrence) is None:
            if not _invited(master, addresses):
                raise Refused("not_an_attendee")
            if on_sogo(event):
                _check_rights(event)
        components = [_exception(instance, master, occurrence, recurrence_id)]
    components = [item for item in components if _invited(item, addresses)]
    if not components:
        raise Refused("not_an_attendee")
    sogo = on_sogo(event)
    if (
        sogo
        and any("RECURRENCE-ID" not in item for item in components)
        and any(_answered(item) for item in _overrides(instance))
    ):
        raise Refused("series_answer_not_passed_on")
    if len(components) > 1 and sogo:
        # SOGo passes on one answer per write, and one to an exception first.
        for slot in sorted(_slot_key(item) for item in components):
            event.load()
            instance = event.icalendar_instance
            (answered,) = [v for v in instance.walk("VEVENT") if _slot_key(v) == slot]
            _answer([answered], partstat, addresses)
            _put_last(instance, answered)
            event.icalendar_instance = as_written(instance)
            put_resource(event, held_etag(event, None))
        return
    _answer(components, partstat, addresses)
    if sogo:
        _put_last(instance, components[0])
    else:
        _put_series_last(instance)
    # The document, not its text, which caldav would run through vcal.fix.
    event.icalendar_instance = as_written(instance)
    put_resource(event, tag)


def _put_last(ical: Any, component: Any) -> None:
    """Put an exception last, the first SOGo compares and the only one it passes on."""
    if "RECURRENCE-ID" in component:
        others = [part for part in ical.subcomponents if part is not component]
        ical.subcomponents = [*others, component]


def _put_series_last(ical: Any) -> None:
    """Order the components for sabre, the series last if it has a canceled date.

    sabre takes the last STATUS of an object for that of the whole series.
    """
    if not any("ATTENDEE" in item for item in ical.walk("VEVENT")):
        return
    master = _master(ical)
    # It also reads every RECURRENCE-ID in the zone of the first.
    parts = sorted(ical.subcomponents, key=_named_in_utc)
    if "RECURRENCE-ID" not in master and any(map(_is_canceled, _overrides(ical))):
        if "STATUS" not in master:
            master.add("STATUS", "CONFIRMED")
        parts = [*(part for part in parts if part is not master), master]
    ical.subcomponents = parts


def _named_in_utc(component: Any) -> bool:
    name = component.get("RECURRENCE-ID")
    return name is not None and name.to_ical().endswith(b"Z")


def _answered(component: Any) -> bool:
    """Return whether SOGo takes an exception for changed on every write.

    It removes RSVP from who answered and adds it to each write before comparing.
    """
    return any(not line.params.get("RSVP") for line in _attendees(component).values())


def _slot_key(component: Any) -> str:
    """Return the slot of an exception, or an empty text for the series itself."""
    if "RECURRENCE-ID" not in component:
        return ""
    return to_utc(component["RECURRENCE-ID"].dt).isoformat()


def _answer(components: list[Any], partstat: str, addresses: list[str]) -> None:
    """Set the participation status of these addresses."""
    for component in components:
        for attendee in _invited(component, addresses):
            attendee.params["PARTSTAT"] = partstat
            # An RFC 6638 server relays the reply only once RSVP is off.
            attendee.params["RSVP"] = "FALSE"


def _invited(component: Any, addresses: list[str]) -> list[Any]:
    """Return the attendee lines of a component that name one of these addresses."""
    wanted = {comparable_address(address) for address in addresses}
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
        return target
    # An object of nothing but detached instances has no slots to add.
    if "RECURRENCE-ID" in master:
        raise Refused("occurrence_not_found", recurrence_id=recurrence_id)
    if "RRULE" not in master:
        raise Refused("not_recurring")
    if not _is_occurrence(master, occurrence):
        if "RDATE" in master:
            raise Refused("event_added_dates_not_kept")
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


def _name_days(ical: Any) -> None:
    """Name the exceptions of a whole-day series by their day.

    SOGo's web interface names them by midnight UTC.
    """
    start = _master(ical).get("DTSTART")
    if start is None or isinstance(start.dt, datetime):
        return
    for item in _overrides(ical):
        slot = item["RECURRENCE-ID"].dt
        if isinstance(slot, datetime) and slot.time() == time.min:
            replace(item, "recurrence-id", slot.date())


def _drop_doubles(ical: Any) -> None:
    """Keep one exception for each date, the newest and of those the first.

    sabre writes them twice when a guest deletes a series, reads the last one and
    answers in the first.
    """
    kept: dict[datetime, Any] = {}
    for item in _overrides(ical):
        slot = to_utc(item["RECURRENCE-ID"].dt)
        held = kept.setdefault(slot, item)
        if int(item.get("SEQUENCE", 0)) > int(held.get("SEQUENCE", 0)):
            kept[slot] = item
    ones = {id(item) for item in kept.values()}
    ical.subcomponents = [
        part
        for part in ical.subcomponents
        if "RECURRENCE-ID" not in part or id(part) in ones
    ]


def _overrides(ical: Any) -> list[Any]:
    return [vevent for vevent in ical.walk("VEVENT") if "RECURRENCE-ID" in vevent]


def _ranged(ical: Any) -> bool:
    """Return whether an exception also stands for every later occurrence.

    RFC 5545 3.2.13.
    """
    return any("RANGE" in item["RECURRENCE-ID"].params for item in _overrides(ical))


def _check_kept(ical: Any, master: Any) -> None:
    """Refuse to change the dates of a series with added dates or ranged exceptions."""
    if "RDATE" in master:
        raise Refused("event_added_dates_not_kept")
    if _ranged(ical):
        raise Refused("event_ranged_change_not_kept")


def _may_mean_later(ical: Any, master: Any, moment: datetime | date) -> bool:
    """Return whether the dialog may name this date for a write from a later one on.

    An added date can show before it, and recurring-ical-events 3.8 names every
    date under a ranged exception with the exception's RECURRENCE-ID.
    """
    target = to_utc(moment)
    override = _override(ical, moment)
    if override is not None and "RANGE" in override["RECURRENCE-ID"].params:
        return True
    excluded = {to_utc(value) for value in date_values(master, "EXDATE")}
    excluded |= _canceled(ical)
    return any(
        (when := to_utc(start_of(value))) < target and when not in excluded
        for value in date_values(master, "RDATE")
    )


def _slots_after(master: Any, moment: datetime | date) -> Iterator[datetime | date]:
    """Yield the dates the rule gives after a moment, the excluded ones left out."""
    target = to_utc(moment)
    excluded = {to_utc(value) for value in date_values(master, "EXDATE")}
    rule = rule_from(master["RRULE"], master["DTSTART"].dt)
    for value in islice(rule, _MAX_OCCURRENCES):
        instant = to_utc(value)
        if instant > target and instant not in excluded:
            yield _align(master, value)


def _override(ical: Any, occurrence: datetime | date) -> Any | None:
    target = to_utc(occurrence)
    for vevent in _overrides(ical):
        if to_utc(vevent["RECURRENCE-ID"].dt) == target:
            return vevent
    return None


def _new_override(ical: Any, master: Any, occurrence: datetime | date) -> Any:
    """Add an exception for an occurrence, copied from what it shows as now."""
    override = ICalEvent.from_ical(master.to_ical())
    for key in (*_RECURRING, "RECURRENCE-ID"):
        if key in override:
            del override[key]
    # sabre puts the bare value in the EXDATE of a guest left out, without a TZID.
    override.add("RECURRENCE-ID", vDDDTypes(_align(master, occurrence)))
    _anchor_at(override, master, occurrence)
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
    if "RRULE" not in master or not isinstance(master["DTSTART"].dt, datetime):
        return None
    return _rule_moment(master, to_utc(occurrence))


def _rule_moment(master: Any, target: datetime) -> datetime | None:
    # Both sides as instants: PEP 495 makes a wall clock in a DST gap or fold
    # compare unequal to the same instant in another zone.
    for count, moment in enumerate(rule_from(master["RRULE"], master["DTSTART"].dt)):
        if to_utc(moment) >= target:
            return moment if to_utc(moment) == target else None
        if count > _MAX_OCCURRENCES:
            raise Refused("rrule_too_dense")
    return None


def _drop_overrides(
    ical: Any,
    master: Any,
    occurrence: datetime | date,
    from_occurrence: bool,
    all_overrides: bool = False,
) -> list[Any]:
    """Remove overrides, but never the component _master() returned."""
    target, dropped = to_utc(occurrence), []
    for vevent in _overrides(ical):
        if vevent is master:
            continue
        moment = to_utc(vevent["RECURRENCE-ID"].dt)
        if all_overrides or (moment >= target if from_occurrence else moment == target):
            ical.subcomponents.remove(vevent)
            dropped.append(vevent)
    return dropped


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
    if not _excluded(master, aligned):
        master.add("EXDATE", vDDDTypes(aligned))


def _excluded(master: Any, occurrence: datetime | date) -> bool:
    target = to_utc(occurrence)
    return any(to_utc(value) == target for value in date_values(master, "EXDATE"))


def _is_occurrence(master: Any, occurrence: datetime | date) -> bool:
    # An excluded slot is not one; an override there would stay hidden.
    return not _excluded(master, occurrence) and _has_slot(master, occurrence)


def _has_slot(master: Any, moment: datetime | date) -> bool:
    """Return whether the start or the rule gives this moment, excluded or not."""
    target = to_utc(moment)
    if target == to_utc(master["DTSTART"].dt):
        return True
    return master.get("RRULE") is not None and (
        _rule_moment(master, to_utc(_align(master, moment))) is not None
    )


def _series_empty(master: Any) -> bool:
    recur = master.get("RRULE")
    if recur is not None and not _bounded(recur):
        return False
    exdates = [to_utc(value) for value in date_values(master, "EXDATE")]
    remaining = rruleset()
    remaining.rdate(to_utc(master["DTSTART"].dt))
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
    held: bytes,
    own_address: str | None = None,
    addresses: list[str] | None = None,
    quiet: bool = False,
) -> ICalCalendar:
    """Return the tail of a split as a document of its own.

    The document, not its text, which caldav would run through vcal.fix. Only
    the series moves: a VTODO sharing the resource keeps its uid there.
    """
    uid = _tail_uid(str(master["UID"]), occurrence, held)
    source = ICalCalendar.from_ical(ical.to_ical())
    vevent = _master(source)
    target = to_utc(_align(master, occurrence))
    rewritten = _rule_rewritten(master, data)
    removed = rewritten and not data["rrule"]
    # The frontend names the exception's start when the split point carries
    # one, while the tail master is anchored on the rule slot.
    split = _override(source, occurrence)
    if split is not None and removed:
        data = {**_shown_span(split), **data}
        _take_on(vevent, split)
        split = None
    baseline, own = occurrence, {}
    if split is not None:
        baseline = split["DTSTART"].dt
        own, data = _divided(master, split, data)
    if not quiet:
        _ask_again(source, vevent, addresses)
    _anchor_at(vevent, master, occurrence)
    before = deepcopy(vevent)
    slot = vevent["DTSTART"].dt
    _apply(
        vevent,
        _without_rrule(_rebased(master, data, occurrence, baseline)),
        own_address,
    )
    kept = _tail_rrule(master, occurrence)
    wanted = _wanted_rule(master, data, kept) if rewritten and not removed else None
    if wanted is not None and not _same_parts(kept, wanted):
        move_onto_rule(vevent, wanted, vevent["DTSTART"].dt)
    move, moved, stays = _exception_mover(vevent, kept, slot, wanted or kept)
    replaced = removed or (
        rewritten and not _same_rule(kept, slot, wanted, vevent["DTSTART"].dt, move)
    )
    carried = [
        override
        for override in _overrides(source)
        if not removed and to_utc(override["RECURRENCE-ID"].dt) >= target
    ]
    if split is not None and any(override is split for override in carried):
        _apply(split, own, own_address)
    now = dt_util.utcnow()
    for component in (vevent, *carried):
        replace(component, "uid", uid)
        replace(component, "dtstamp", now)
        replace(component, "last-modified", now)
        replace(component, "sequence", None)
    _keep_dates(vevent, occurrence, before=False)
    start = vevent["DTSTART"].dt
    if removed:
        _clear_dates(vevent)
    replace(
        vevent,
        "rrule",
        None if removed else framed_rule(wanted, start) if wanted else kept,
    )
    if replaced and not removed:
        check_rule(vevent["RRULE"], start)
    _shift_dates(vevent, moved)
    _shift_exceptions(carried, vevent, slot, moved, stays)
    if move:
        # A rule given in the editor's spelling carries its own end.
        recur = vevent.get("RRULE")
        if wanted is None and recur is not None and recur.get("UNTIL"):
            recur["UNTIL"] = [_end_along(recur, slot, start, move, stays)]
            if _frame(start) != _frame(slot):
                replace(vevent, "rrule", framed_rule(recur, start))
    if not _self_anchored(vevent):
        raise Refused("rrule_mismatch")
    if stays or (replaced and not removed):
        gone = _fitted(vevent, carried, stays)
        carried = [item for item in carried if not any(item is one for one in gone)]
    for override in carried:
        if ATTR_ORGANIZER in data:
            apply_extras(override, {ATTR_ORGANIZER: data[ATTR_ORGANIZER]})
        _follow_series(override, before, vevent)
        _keep_a_guest(vevent, override)
        if not quiet:
            _ask_again(source, override, addresses)
    zones = [sub for sub in source.subcomponents if sub.name == "VTIMEZONE"]
    # SOGo takes the first component of a new object for the series.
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


def _take_on(component: Any, exception: Any) -> None:
    """Give a component what an exception holds beyond its date."""
    kept = _OWN - {"ORGANIZER", "ATTENDEE"}
    for key in [key for key in component if key not in kept]:
        del component[key]
    for key in [key for key in exception if key not in kept]:
        component[key] = deepcopy(exception[key])
    component.subcomponents = deepcopy(exception.subcomponents)


def _rebased(
    master: Any,
    data: dict[str, Any],
    occurrence: datetime | date,
    baseline: datetime | date,
) -> dict[str, Any]:
    """Return the span moved off the exception's own start onto its rule slot."""
    if baseline == occurrence or "dtstart" not in data:
        return data
    if _all_day(data["dtstart"]) or _all_day(baseline):
        back = _day_shown(occurrence) - _day_shown(baseline)
    else:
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
    whole_days = isinstance(old_start, datetime) and (
        _all_day(master["DTSTART"].dt)
        or ("DTSTART" in override and _all_day(override["DTSTART"].dt))
    )
    slot = override["RECURRENCE-ID"].dt
    days = _day_shown(move(slot)) - _day_shown(slot)
    off = _wall(master, move(slot)) - _wall(master, slot) if not reframed else None
    for key in ("RECURRENCE-ID", "DTSTART", "DTEND"):
        if key in override:
            value = override[key].dt
            if whole_days and key != "RECURRENCE-ID":
                moved = _day_shown(value) + days
            elif key == "RECURRENCE-ID" or reframed:
                moved = move(value)
            else:
                moved = shifted(value, off, _zone(master))
            params = override[key].params
            del override[key]
            override.add(key, moved)
            if not reframed:
                override[key].params = params
    switched = isinstance(old_start, datetime) != isinstance(
        master["DTSTART"].dt, datetime
    )
    if switched and "DTSTART" in override:
        replace(override, "duration", None)
        replace(override, "dtend", None)
        if "DTEND" in master:
            length = master["DTEND"].dt - master["DTSTART"].dt
            override.add("DTEND", override["DTSTART"].dt + length)


def _shift_exceptions(
    overrides: list[Any],
    master: Any,
    old_start: datetime | date,
    move: Callable[[Any], Any] | None,
    stays: bool,
) -> list[Any]:
    """Move the exceptions with their series, and return those moved.

    Where they keep their days, the one at the start goes along to the new
    start, unless that has one of its own.
    """
    start, along = to_utc(master["DTSTART"].dt), None
    slots = [item["RECURRENCE-ID"].dt for item in overrides]
    taken = {
        to_utc(move(slot) if move else slot)
        for item, slot in zip(overrides, slots, strict=True)
        if not _is_canceled(item)
    }
    if stays and start not in taken:
        along = _mover(master, old_start)
    moved = []
    for override, slot in zip(overrides, slots, strict=True):
        if how := along if along and to_utc(slot) == to_utc(old_start) else move:
            _shift_override(override, how, master, old_start)
            moved.append(override)
    return moved


_SPLIT_OFF = re.compile(r"(-\d{8}T\d{6}Z?(-[0-9a-f]{8})?)+$")


def _tail_uid(uid: str, occurrence: datetime | date, held: bytes) -> str:
    """Return the uid of the series an edit splits off at an occurrence.

    Off the value and the object as stored, so a retry derives the same uid in
    every zone, and a later split at the same occurrence one of its own. The
    mark of an earlier split goes: servers take 255 characters at most.
    """
    if isinstance(occurrence, datetime) and occurrence.tzinfo is not None:
        stamp = occurrence.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    else:
        stamp = as_datetime(occurrence).strftime("%Y%m%dT%H%M%S")
    return f"{_SPLIT_OFF.sub('', uid)}-{stamp}-{sha256(held).hexdigest()[:8]}"


def _tail_rrule(master: Any, occurrence: datetime | date) -> vRecur | None:
    """Return the master's rule with COUNT reduced by the capped head."""
    if _ends_before(master, occurrence):
        return None
    recur = vRecur(dict(master["RRULE"]))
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
    old_wall = _wall_at(old_start, old_start)
    if not isinstance(new_start, datetime):
        days = new_start - old_wall.date()
        return lambda value: _wall_at(old_start, value).date() + days
    delta = _wall_at(new_start, new_start) - old_wall
    return lambda value: (_wall_at(old_start, value) + delta).replace(
        tzinfo=new_start.tzinfo
    )


def _exception_mover(
    master: Any, old: Any, old_start: datetime | date, new: Any
) -> tuple[Callable[[Any], Any] | None, Callable[[Any], Any] | None, bool]:
    """Return how the end and the exceptions follow the start.

    Last, whether the exceptions keep their days. A rule for several days, such
    as Monday to Friday, gives the same days from another start on, and so does
    a weekly one moved by whole weeks, so only the time of its exceptions moves.
    A daily one moved by an hour past midnight takes them along.
    """
    move, start = _mover(master, old_start), master["DTSTART"].dt
    days = _day_shown(start) - _day_shown(old_start)
    monthly = _month_mover(old, old_start, new, start, move)
    if (
        move is None
        or not days
        or old is None
        or new is None
        or _spelled_out(old, old_start) != _spelled_out(new, start)
        or not _first_is(new, start)
    ):
        return monthly, monthly, False
    zone = old_start.tzinfo if isinstance(old_start, datetime) else None
    stay = _mover(master, shifted(old_start, days, zone))
    follows = _days_follow(old, old_start, new, start, move)
    off = _wall_at(start, start) - _wall_at(old_start, old_start)
    if not (follows and abs(off) < timedelta(hours=12)) and _days_stay(
        old, old_start, new, start, stay
    ):
        return move if follows else stay, stay, True
    return monthly, monthly, False


def _spelled_out(rule: Any, start: datetime | date) -> dict[str, frozenset[str]]:
    """Return a rule's parts with the day it leaves to its start."""
    parts, day = rule_parts(rule), _wall_at(start, start)
    if _part(rule, "FREQ") == "WEEKLY":
        parts.setdefault("BYDAY", frozenset({_WEEKDAYS[day.weekday()]}))
    elif _part(rule, "FREQ") == "MONTHLY" and "BYDAY" not in parts:
        parts.setdefault("BYMONTHDAY", frozenset({str(day.day)}))
    return parts


def _month_mover(
    old: Any,
    old_start: datetime | date,
    new: Any,
    start: datetime | date,
    move: Callable[[Any], Any] | None,
) -> Callable[[Any], Any] | None:
    """Return how the dates of a monthly rule follow it to another day, by month."""
    if (
        move is None
        or old is None
        or new is None
        or _part(old, "FREQ") != _part(new, "FREQ")
        or _part(new, "FREQ") not in _BY_MONTH
        or not _first_is(new, start)
    ):
        return move
    slots = list(islice(rule_from(_endless(old), old_start), _COMPARED))
    given = list(islice(rule_from(_endless(new), start), _COMPARED))
    by_month = {_month(slot): slot for slot in given}
    if len(by_month) < len(given) or len({*map(_month, slots)}) < len(slots):
        return move
    later = _month(as_datetime(start)) - _month(as_datetime(old_start))
    pairs = {to_utc(slot): by_month.get(_month(slot) + later) for slot in slots}

    def moved(value: Any) -> Any:
        if (found := pairs.get(to_utc(value))) is None:
            return move(value)
        if not isinstance(start, datetime):
            return found.date()
        zone = getattr(value, "tzinfo", None)
        return found.astimezone(zone) if zone and found.tzinfo else found

    return moved


def _month(value: datetime) -> int:
    return value.year * 12 + value.month


def _wall(master: Any, value: datetime | date) -> datetime:
    """Return the value as wall-clock time in the DTSTART anchor."""
    return _wall_at(master["DTSTART"].dt, value)


def _wall_at(dtstart: datetime | date, value: datetime | date) -> datetime:
    """Return the value as wall-clock time in the anchor of a start."""
    if not isinstance(dtstart, datetime):
        day = value.date() if isinstance(value, datetime) else value
        return datetime.combine(day, time.min)
    if not isinstance(value, datetime):
        return datetime.combine(value, time.min)
    zone = dtstart.tzinfo or dt_util.get_default_time_zone()
    if value.tzinfo is None or str(value.tzinfo) == str(zone):
        # Straight off the value: a spring-forward hour comes back an hour
        # later from a trip through UTC.
        return value.replace(tzinfo=None)
    return to_utc(value).astimezone(zone).replace(tzinfo=None)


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
    return master.get("RRULE") is not None and not _ends_before(master, occurrence)


def _head_untouched(
    calendar: caldav.Calendar,
    uid: str,
    occurrence: datetime | date,
    dropped: list[Any],
) -> bool:
    """Return whether a series still has its later dates, the changed ones included."""
    try:
        ical = object_by_uid(calendar, uid).icalendar_instance
    except NETWORK_ERRORS:
        return False
    _name_days(ical)
    held = {_slot_key(item) for item in _overrides(ical)}
    return held.issuperset(map(_slot_key, dropped)) and _has_occurrences_from(
        _master(ical), occurrence
    )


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
    if rrule is None:
        raise Refused("not_recurring")
    # An UNTIL on a rule already ending before the cutoff would add occurrences.
    if not _ends_before(master, occurrence):
        recur = vRecur(dict(rrule))
        recur.pop("COUNT", None)
        recur["UNTIL"] = [_until(master, occurrence)]
        replace(master, "rrule", recur)
    _keep_dates(master, occurrence, before=True)


def _shift_dates(component: Any, move: Callable[[Any], Any] | None) -> None:
    if move is None or "EXDATE" not in component:
        return
    entries = component["EXDATE"]
    if not isinstance(entries, list):
        entries = [entries]
    moved = []
    for entry in entries:
        values = [move(item.dt) for item in holders(entry)]
        rebuilt = vDDDLists(values)
        if all(
            _frame(value) == _frame(item.dt)
            for value, item in zip(values, holders(entry), strict=True)
        ):
            rebuilt.params = entry.params
        elif values and not isinstance(values[0], datetime):
            # icalendar names the zone of a list by itself, but not that
            # it holds dates.
            rebuilt.params["VALUE"] = "DATE"
        moved.append(rebuilt)
    del component["EXDATE"]
    component["EXDATE"] = moved if len(moved) > 1 else moved[0]


def _clear_dates(component: Any) -> None:
    for key in ("EXDATE", "EXRULE"):
        if key in component:
            del component[key]


def _keep_dates(component: Any, occurrence: datetime | date, before: bool) -> None:
    """Keep the EXDATE values on one side of the occurrence."""
    target = to_utc(occurrence)
    _filter_dates(component, lambda value: (to_utc(value) < target) == before)


def _filter_dates(component: Any, keep: Callable[[Any], bool]) -> None:
    """Keep the EXDATE values a test accepts.

    Lines are filtered one by one: merged, every value would share one TZID.
    """
    if "EXDATE" not in component:
        return
    entries = component["EXDATE"]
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
    del component["EXDATE"]
    if kept_entries:
        component["EXDATE"] = kept_entries if len(kept_entries) > 1 else kept_entries[0]


_COARSE = frozenset({"DAILY", "WEEKLY", "MONTHLY", "YEARLY"})


def _until(master: Any, occurrence: datetime | date) -> datetime | date:
    """Return the start of the last occurrence the rule keeps before the cutoff.

    HA's editor shows the day of the UNTIL as the last one and rebuilds it
    with the start time.
    """
    aligned = _align(master, occurrence)
    recur = master["RRULE"]
    kept = None
    # Walked from DTSTART.
    if _by_the_day(recur):
        try:
            kept = rule_from(recur, master["DTSTART"].dt).before(as_datetime(aligned))
        except TypeError, ValueError:
            kept = None
    if not isinstance(aligned, datetime):
        # SOGo's web interface shows a weekly event on the day after its UNTIL
        # too, and drops the last date of a monthly one that is the UNTIL.
        if kept is not None and recur["FREQ"] == ["WEEKLY"]:
            return kept.date()
        return aligned - timedelta(days=1)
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
        replace_text(component, "summary", data["summary"])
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


def _divided(
    master: Any, split: Any, data: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return an edit made at an exception as fields for it and for the series.

    Times or a length the edit left as the exception shows them aren't meant for
    the series.
    """
    own = _without_times(data)
    start, end, held = data.get("dtstart"), data.get("dtend"), split["DTSTART"].dt
    if start is None or end is None or _all_day(start) != _all_day(held):
        return own, data
    if end - start == _length(split) and to_utc(start) == to_utc(held):
        return own, {k: v for k, v in data.items() if k not in ("dtstart", "dtend")}
    if end - start != _length(split):
        own["dtend"] = shifted(held, end - start, _zone(split))
    elif _all_day(start) == _all_day(master["DTSTART"].dt):
        data = {**data, "dtend": start + _length(master)}
    return own, data


def _all_day(value: datetime | date) -> bool:
    return not isinstance(value, datetime)


def _length(component: Any) -> timedelta:
    start = component["DTSTART"].dt
    if "DTEND" in component:
        return _wall(component, component["DTEND"].dt) - _wall(component, start)
    if "DURATION" in component:
        return component["DURATION"].dt
    return timedelta(days=_all_day(start))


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
    repeat: bool = False,
    revised: Collection[Any] = (),
    before: Any | None = None,
) -> None:
    """Write the object back over the version read, marking what the edit revised.

    A quiet edit is a personal one, no new version and announced to no one.
    Repeated on SOGo, which passes on one component per write, an exception
    before the series, and not every change to an exception, and for a canceled
    date. An edited series goes there as it was before with the first write: SOGo
    mails the guests only about what the write it is passed on with changes.
    """
    sogo = on_sogo(dav_event)
    # SOGo passes on a series with a new time stamp whatever else changed.
    if touched is not None and not (quiet and sogo):
        for item in {id(part): part for part in (*revised, touched)}.values():
            # SOGo drops the answer to an older SEQUENCE, and tells the guests of
            # only one exception about a new one, of none about a description.
            unseen = item is not touched or (repeat and "RECURRENCE-ID" in item)
            stamp(item, addresses, quiet or (sogo and unseen))
            if not (sogo or quiet):
                _keep_a_guest(_master(ical), item)
    if touched is not None and sogo and not quiet:
        _put_last(ical, touched)
    if not sogo:
        _put_series_last(ical)
    vevents = ical.walk("VEVENT")
    again = (
        repeat
        and not quiet
        and touched is not None
        and any("ATTENDEE" in item for item in (*vevents, before or {}))
        and not any(organized_elsewhere(item, addresses) for item in vevents)
    )
    held_back = again and sogo and before is not None
    if held_back:
        _replace_part(ical, touched, before)
    # An edit can introduce a TZID the object never defined. The document,
    # not its text, which caldav would run through vcal.fix.
    dav_event.icalendar_instance = zoned_document(ical)
    put_resource(dav_event, tag, quiet=quiet)
    if not again:
        return
    held = touched if held_back else None
    finish = partial(_save_rest, dav_event, held, addresses)
    try:
        finish()
    except (*WRITE_ERRORS, Refused):
        # Half of the edit is on the server.
        finish()


def _save_rest(
    dav_event: caldav.Event,
    held_back: Any | None,
    addresses: list[str] | None,
) -> None:
    """Write the object a second time, with what the first write left out."""
    dav_event.load()
    stored = dav_event.icalendar_instance
    series = _master(stored)
    if held_back is None:
        stamp(series, addresses, personal=True)
    else:
        _replace_part(stored, series, held_back)
    _save(dav_event, stored, None, addresses, held_etag(dav_event, None))


def _keep_a_guest(series: Any, component: Any) -> None:
    """List the organizer on an exception nobody else is invited to.

    sabre passes over one without attendees, and who was taken off that date
    would keep it.
    """
    organizer = component.get("ORGANIZER")
    if (
        "RECURRENCE-ID" in component
        and "ATTENDEE" not in component
        and organizer is not None
        and "ATTENDEE" in series
    ):
        address = vCalAddress(str(organizer))
        address.params["PARTSTAT"] = vText("ACCEPTED")
        component.add("ATTENDEE", address, encode=False)


def _compared(component: Any) -> tuple[Any, ...]:
    """Return what SOGo compares of an exception to tell whether to pass it on."""
    return (
        _timing(component),
        [_lines(component, key) for key in ("SUMMARY", "LOCATION", "STATUS")],
        [_lines(component, key) for key in ("ORGANIZER", "ATTENDEE")],
    )


def _replace_part(ical: Any, old: Any, new: Any) -> None:
    ical.subcomponents = [new if part is old else part for part in ical.subcomponents]
