"""Calendar colors, names and rights read from the CalDAV server."""

from __future__ import annotations

import re
from typing import Any, ClassVar, NamedTuple

import caldav
from caldav.elements import cdav, dav, ical
from caldav.elements.base import BaseElement
from homeassistant.util.color import color_name_to_rgb

from .capability import (
    CurrentUserPrivilegeSet,
    home_properties,
    is_writable,
    objects_and_props,
)


class _ShowAlarms(BaseElement):
    """Whether SOGo hands this user the reminders of a calendar."""

    tag: ClassVar[str] = "{urn:inverse:params:xml:ns:inverse-dav}calendar-show-alarms"


_HEX = re.compile(r"[0-9a-fA-F]+")
_EXPANDABLE = (3, 4)
_FULL = (6, 8)


def normalize_color(value: object) -> str | None:
    """Return value as #rrggbb, or None if unusable.

    Clients write CSS shorthand, color names and trailing alpha pairs; core
    accepts none of them. Shorthand needs its "#", or "bad" would be a color.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text.startswith("#"):
        try:
            return "#{:02x}{:02x}{:02x}".format(*color_name_to_rgb(text))
        except ValueError:
            pass
    digits = text.removeprefix("#")
    if len(digits) in _EXPANDABLE and text.startswith("#"):
        digits = "".join(digit * 2 for digit in digits)
    if len(digits) not in _FULL or not _HEX.fullmatch(digits):
        return None
    return f"#{digits[:6].lower()}"


class Collection(NamedTuple):
    """The color, display name, kind and rights the server reports for one collection.

    A kind the server did not say is None, as are rights it was not asked for.
    Silenced is one SOGo leaves the reminders out of.
    """

    color: str | None
    name: str | None
    calendar: bool | None = None
    writable: bool | None = None
    silenced: bool = False


def fetch_collections(
    client: caldav.DAVClient,
    delegations: Any = (),
    rights: bool = False,
    sogo: bool = False,
) -> dict[str, Collection]:
    """Return calendar key -> color, name and kind for everything the home sets hold.

    Whatever a calendar lacks holds None. A calendar is what caldav lists as
    one: a collection whose resource type names it. The account's own
    calendars in a delegator's home and SOGo's copies of delegated ones stay
    out, as in the listing.
    """
    collections: dict[str, Collection] = {}
    left_out = {
        key
        for delegation in delegations
        for key in (*delegation.own, *delegation.copies)
    }
    asked = [ical.CalendarColor(), dav.DisplayName(), dav.ResourceType()]
    if sogo:
        asked.append(_ShowAlarms())
    if rights:
        asked.append(CurrentUserPrivilegeSet())
    for home, response in home_properties(client, delegations, asked):
        for key, props in objects_and_props(response, home.url).items():
            if key in left_out:
                continue
            color = props.get(ical.CalendarColor.tag)
            name = props.get(dav.DisplayName.tag)
            kind = props.get(dav.ResourceType.tag)
            alarms = props.get(_ShowAlarms.tag)
            collections[key] = Collection(
                None if color is None else normalize_color(color.text),
                None if name is None else name.text or None,
                None
                if kind is None
                else any(item.tag == cdav.Calendar.tag for item in kind),
                is_writable(props.get(CurrentUserPrivilegeSet.tag)) if rights else None,
                alarms is not None and alarms.text == "false",
            )
    return collections
