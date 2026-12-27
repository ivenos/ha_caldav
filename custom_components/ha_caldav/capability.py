"""What the account and its calendars let us do."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from functools import cache, partial
import logging
from typing import Any, ClassVar, NamedTuple
from urllib.parse import urljoin, urlparse

import caldav
from caldav.elements import cdav, dav
from caldav.elements.base import BaseElement
from caldav.lib.namespace import ns

from .connection import calendar_key, display_name, on_sogo, origin
from .const import COMPONENT_EVENT, COMPONENT_JOURNAL, COMPONENT_TODO, WRITE_PRIVILEGES

_LOGGER = logging.getLogger(__name__)


class CurrentUserPrivilegeSet(BaseElement):
    """RFC 3744 current-user-privilege-set, which caldav does not model."""

    tag: ClassVar[str] = ns("D", "current-user-privilege-set")


class ProxyReadFor(BaseElement):
    """The accounts this one may read as a delegate, by caldav-proxy."""

    tag: ClassVar[str] = "{http://calendarserver.org/ns/}calendar-proxy-read-for"


class ShareResourceUri(BaseElement):
    """The resource every instance of a shared calendar names, by sabre/dav."""

    tag: ClassVar[str] = ns("D", "share-resource-uri")


class ShareAccess(BaseElement):
    """What this account may do with a calendar shared with it, by sabre/dav."""

    tag: ClassVar[str] = ns("D", "share-access")


class ProxyWriteFor(BaseElement):
    """The accounts this one may write to as a delegate."""

    tag: ClassVar[str] = "{http://calendarserver.org/ns/}calendar-proxy-write-for"


@dataclass(frozen=True)
class Capability:
    """The component types and write access a calendar reports."""

    components: frozenset[str]
    writable: bool

    @property
    def supports_events(self) -> bool:
        """Return whether the calendar accepts VEVENT."""
        return COMPONENT_EVENT in self.components

    @property
    def supports_todos(self) -> bool:
        """Return whether the calendar accepts VTODO."""
        return COMPONENT_TODO in self.components

    @property
    def supports_journals(self) -> bool:
        """Return whether the calendar accepts VJOURNAL."""
        return COMPONENT_JOURNAL in self.components

    @property
    def shows_calendar(self) -> bool:
        """Return whether the calendar gets a calendar entity.

        One holding nothing but journal entries shows those that carry a date.
        """
        return self.supports_events or self.components == {COMPONENT_JOURNAL}


# A server answering neither property is saying nothing, not "nothing allowed".
UNKNOWN = Capability(frozenset({COMPONENT_EVENT, COMPONENT_TODO}), writable=True)


@dataclass(frozen=True)
class Delegation:
    """An account this one acts for, by its calendars and its addresses.

    Own holds the keys of the account's own calendars it shared into this
    home, which the listing leaves out. Copies map the keys of what SOGo keeps
    of these calendars in the account's own home, which the listing leaves out
    too, to the calendar each copies. Listed is False when the home could not
    be listed.
    """

    home: Any
    addresses: list[str]
    owner: str
    own: frozenset[str] = frozenset()
    copies: Mapping[str, str] = field(default_factory=dict)
    listed: bool = True


def fetch_delegations(
    client: caldav.DAVClient, principal: Any
) -> list[Delegation] | None:
    """Return the accounts that made this one their delegate.

    None when the server could not tell, which is not the same as none.
    """
    try:
        response = principal.get_properties(
            [ProxyReadFor(), ProxyWriteFor()], parse_response_xml=False
        )
        hrefs = [
            element.text
            for tag in (ProxyReadFor.tag, ProxyWriteFor.tag)
            for holder in response.tree.iter(tag)
            for element in holder.iter(dav.Href.tag)
            if element.text
        ]
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("Could not read the delegated accounts: %s", err)
        return None
    found = []
    own = client.url
    for href in dict.fromkeys(hrefs):
        try:
            delegator = caldav.Principal(client=client, url=client.url.join(href))
            home = delegator.calendar_home_set
            if client.url.hostname != own.hostname:
                _LOGGER.debug("Leaving out a delegated account on another host")
                continue
            found.append(
                Delegation(
                    home=home,
                    addresses=_addresses(client, delegator),
                    owner=calendar_key(href).rsplit("/", 1)[-1],
                )
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Could not read a delegated account: %s", err)
            return None
        finally:
            # caldav moves the client to the host of every home it reads.
            client.url = own
    return found


def account_calendars(
    client: caldav.DAVClient,
) -> tuple[list[caldav.Calendar], list[Delegation] | None]:
    """Return the calendars of the account and of those it is a delegate of.

    A delegated calendar is named with its owner unless its name holds it, as
    it may share its name with one of the account's own. SOGo names it so by
    itself until the account renames it, and lists a copy of it among the
    account's own, which is left out.
    An own calendar shared with the delegator is not listed again. The
    delegations are None when the server could not tell them.
    """
    principal = client.principal()
    # caldav moves the client to the host of the home on reading it, as on iCloud.
    principal.calendar_home_set  # noqa: B018
    calendars = list(principal.calendars())
    delegations = fetch_delegations(client, principal)
    seen = {calendar_key(calendar.url) for calendar in calendars}
    own_names = {_name(key): key for key in seen}
    owners = cache(partial(_owners, principal.calendar_home_set))
    for index, delegation in enumerate(delegations or []):
        try:
            delegated = delegation.home.calendars()
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug(
                "Could not list the calendars of %s: %s", delegation.owner, err
            )
            delegated = []
        # caldav 3.3 reads a refused request as a home without calendars.
        if not delegated:
            delegations[index] = replace(
                delegation,
                listed=False,
                copies=_copies(own_names, delegation, None, owners),
            )
            continue
        mine = _shared_back(delegation.home, principal, owners)
        copies = _copies(own_names, delegation, delegated, owners)
        if mine or copies:
            delegations[index] = replace(delegation, own=frozenset(mine), copies=copies)
        for calendar in delegated:
            if (key := calendar_key(calendar.url)) not in seen and key not in mine:
                seen.add(key)
                name = display_name(calendar)
                if (
                    not on_sogo(calendar)
                    and delegation.owner.lower() not in name.lower()
                ):
                    name = f"{name} ({delegation.owner})"
                calendars.append(
                    caldav.Calendar(
                        client=client,
                        url=calendar.url,
                        parent=calendar.parent,
                        name=name,
                    )
                )
    hidden = {key for delegation in delegations or [] for key in delegation.copies}
    return [
        calendar for calendar in calendars if calendar_key(calendar.url) not in hidden
    ], delegations


# SOGo's asCSSIdentifier (NSString+Utilities.m), which it names a subscription by.
_CSS_ESCAPES = str.maketrans(
    {
        "_": "_U_",
        ".": "_D_",
        "#": "_H_",
        "@": "_A_",
        "*": "_S_",
        ":": "_C_",
        ";": "_SC_",
        ",": "_CO_",
        " ": "_SP_",
        "'": "_SQ_",
        '"': "_DQ_",
        "(": "_LP_",
        ")": "_RP_",
        "[": "_LS_",
        "]": "_RS_",
        "{": "_LC_",
        "}": "_RC_",
        "&": "_AM_",
        "+": "_P_",
        "$": "_DS_",
    }
)


def _copies(
    own: dict[str, str],
    delegation: Delegation,
    delegated: list[Any] | None,
    owners: Callable[[], dict[str, _Holder] | None],
) -> dict[str, str]:
    """Return own calendar key -> delegated calendar key, for SOGo's copies.

    SOGo subscribes a delegate to each calendar it may act on, in the
    delegate's own home as <owner>_<name> and owned by the account it acts for.
    The name alone counts when the owners could not be read, and the owner
    alone when the delegated calendars, then None, could not be listed.
    """
    login = delegation.owner.translate(_CSS_ESCAPES)
    if login[:1].isdecimal():
        login = f"_{login}"
    if delegated is None:
        home = calendar_key(delegation.home.url)
        named = {
            key: f"{home}/{name.removeprefix(f'{login}_')}"
            for name, key in own.items()
            if name.startswith(f"{login}_")
        }
    else:
        named = {
            key: calendar_key(calendar.url)
            for calendar in delegated
            if (key := own.get(f"{login}_{_name(calendar.url)}")) is not None
        }
    if not named:
        return {}
    if (holders := owners()) is None:
        return {} if delegated is None else named
    return {
        key: theirs
        for key, theirs in named.items()
        if (holder := holders.get(key)) is not None and holder.owner == delegation.owner
    }


class _Holder(NamedTuple):
    owner: str | None
    resource: str | None
    shared_in: bool


def _owners(home: Any) -> dict[str, _Holder] | None:
    """Return calendar key -> who owns it and the resource it shares, for a home.

    Shared in means another account shared it with this one. None when the
    server could not tell.
    """
    try:
        response = home.get_properties(
            [dav.Owner(), ShareResourceUri(), ShareAccess()],
            depth=1,
            parse_response_xml=False,
        )
        found = objects_and_props(response, home.url)
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("Could not read who owns the calendars: %s", err)
        return None
    holders = {}
    for key, props in found.items():
        owner = href_in(props.get(dav.Owner.tag))
        holders[key] = _Holder(
            _name(owner) if owner else None,
            href_in(props.get(ShareResourceUri.tag)),
            shared_in(props.get(ShareAccess.tag)),
        )
    return holders


_SHARED_IN = {ns("D", "read"), ns("D", "read-write")}


def shared_in(access: Any) -> bool:
    """Return whether a sabre/dav share-access says another account shared it."""
    return access is not None and any(item.tag in _SHARED_IN for item in access)


def href_in(holder: Any) -> str | None:
    """Return the href a property holds, None for none."""
    return None if holder is None else holder.findtext(dav.Href.tag) or None


def _shared_back(
    home: Any, principal: Any, owners: Callable[[], dict[str, _Holder] | None]
) -> set[str]:
    """Return the keys in a delegator's home of calendars the account owns.

    Nextcloud names the account as their owner, sabre/dav names the resource
    of one of the account's own calendars.
    """
    if not (theirs := _owners(home)):
        return set()
    login = _name(principal.url)
    shared: set[str] = set()
    if any(item.shared_in and item.resource for item in theirs.values()):
        shared = {
            item.resource
            for item in (owners() or {}).values()
            if item.resource and not item.shared_in
        }
    return {
        key
        for key, item in theirs.items()
        if item.owner == login or (item.shared_in and item.resource in shared)
    }


def _name(url: Any) -> str:
    return calendar_key(url).rsplit("/", 1)[-1]


def home_properties(
    client: caldav.DAVClient, delegations: Any, props: list[Any]
) -> list[tuple[Any, Any]]:
    """Return each home set with its answer for the calendars it holds.

    A delegation that fails is left out, a failing own home raises.
    """
    homes = [client.principal().calendar_home_set, *(item.home for item in delegations)]
    found = []
    for index, home in enumerate(homes):
        try:
            # The parsed form collapses to the home set itself.
            response = home.get_properties(props, depth=1, parse_response_xml=False)
        except Exception as err:
            if not index:
                raise
            _LOGGER.debug("Could not read the calendars of a delegation: %s", err)
            continue
        found.append((home, response))
    return found


def fetch_capabilities(
    client: caldav.DAVClient, delegations: Any = ()
) -> dict[str, Capability]:
    """Return calendar key -> capability for everything the home sets report on."""
    capabilities: dict[str, Capability] = {}
    for home, response in home_properties(
        client,
        delegations,
        [cdav.SupportedCalendarComponentSet(), CurrentUserPrivilegeSet()],
    ):
        for href, props in objects_and_props(response, home.url).items():
            components = _components(props.get(cdav.SupportedCalendarComponentSet.tag))
            capabilities[href] = Capability(
                components=components or UNKNOWN.components,
                writable=is_writable(props.get(CurrentUserPrivilegeSet.tag)),
            )
    return capabilities


def objects_and_props(response: Any, base: Any = None) -> dict[str, dict[str, Any]]:
    """Return calendar key -> property tag -> element, past a refused propstat.

    RFC 4918 9.1 lets a server answer 403 for one property, on which caldav's
    own parser raises for the whole response. RFC 4918 8.3 lets an href be
    absolute, hence calendar_key.
    """
    found: dict[str, dict[str, Any]] = {}
    for entry in response.tree.findall(".//" + dav.Response.tag):
        element = entry.find("./" + dav.Href.tag)
        if element is None or not element.text:
            continue
        if not _same_server(element.text, base):
            # calendar_key drops the host, so this would key onto a real path.
            _LOGGER.debug("Ignoring a response for another server: %s", element.text)
            continue
        href = calendar_key(element.text)
        props = found.setdefault(href, {})
        for propstat in entry.findall("./" + dav.PropStat.tag):
            status = propstat.find("./" + dav.Status.tag)
            if status is not None and " 200 " not in (status.text or ""):
                _LOGGER.debug("Skipping %s on %s", status.text, href)
                continue
            for holder in propstat.findall("./" + dav.Prop.tag):
                for prop in holder:
                    props.setdefault(prop.tag, prop)
    return found


def _same_server(href: str, base: Any) -> bool:
    """Return whether an href is relative or names the server asked."""
    if not urlparse(href).netloc:
        return True
    return base is not None and origin(href) == origin(str(base)) is not None


def capability_for(
    capabilities: dict[str, Capability], calendar: caldav.Calendar
) -> Capability:
    """Return the capability recorded for a calendar, or the permissive default."""
    return capabilities.get(calendar_key(calendar.url), UNKNOWN)


def _components(element: Any) -> frozenset[str]:
    """Return the component names, empty when the server named none.

    Radicale answers an empty set as one nameless comp element, and RFC 5545
    makes the names case-insensitive.
    """
    if element is None:
        return frozenset()
    return frozenset(
        name.upper() for child in element if (name := child.get("name")) is not None
    )


def may_change(item: Any) -> bool:
    """Return whether the account may change an object on the server.

    SOGo can share a calendar for adding events without letting anyone change one,
    and takes a write of an account that may only respond without saving it.
    """
    response = item.get_properties(
        [CurrentUserPrivilegeSet()], depth=0, parse_response_xml=False
    )
    granted = [
        _privileges(props.get(CurrentUserPrivilegeSet.tag))
        for props in objects_and_props(response, item.url).values()
    ]
    return all(not names or names & {"write", "all"} for names in granted)


def is_writable(element: Any) -> bool:
    """Return whether a privilege set allows writing, true when it names none."""
    privileges = _privileges(element)
    return bool(privileges & WRITE_PRIVILEGES) if privileges else True


def _privileges(element: Any) -> frozenset[str]:
    """Return the granted privilege names, stripped of their namespace."""
    if element is None:
        return frozenset()
    names = set()
    for privilege in element:
        for granted in privilege:
            tag = str(granted.tag)
            names.add(tag.rsplit("}", 1)[-1])
    return frozenset(names)


def fetch_address_set(client: caldav.DAVClient) -> list[str]:
    """Return the calendar user addresses of the account, empty if unsupported.

    Only a server doing RFC 6638 scheduling answers this.
    """
    try:
        return _addresses(client, client.principal())
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("No calendar user address set: %s", err)
        return []


def _addresses(client: caldav.DAVClient, principal: Any) -> list[str]:
    addresses = principal.calendar_user_address_set()
    return [_absolute(client, str(address)) for address in addresses if address]


def _absolute(client: caldav.DAVClient, address: str) -> str:
    """Return a calendar user address as an absolute URI.

    RFC 6638 lets the set name the principal by a bare path; written onto an
    ATTENDEE, sabre/dav cannot resolve it and answers 500 to every DELETE.
    """
    try:
        return urljoin(str(client.url), address)
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("Leaving a calendar user address as it stands: %s", err)
        return address


def supports_scheduling(client: caldav.DAVClient) -> bool:
    """Return whether the account has a scheduling outbox (RFC 6638 2.1).

    Radicale names an address without one. Only an answer without an outbox
    counts as a no.
    """
    try:
        response = client.principal().get_properties(
            [cdav.ScheduleOutboxURL()], parse_response_xml=False
        )
        holders = list(response.tree.iter(cdav.ScheduleOutboxURL.tag))
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("Could not ask for the scheduling outbox: %s", err)
        return True
    return not holders or any(holder.findtext(dav.Href.tag) for holder in holders)


def fetch_sync_collection(
    client: caldav.DAVClient, delegations: Any = ()
) -> dict[str, bool]:
    """Return calendar key -> whether it offers the RFC 6578 sync REPORT.

    The answer covers everything the home sets report on, the homes included.
    Only an explicit report set without sync-collection counts as a no.
    """
    found: dict[str, bool] = {}
    for home, response in home_properties(
        client, delegations, [dav.SupportedReportSet()]
    ):
        for href, props in objects_and_props(response, home.url).items():
            element = props.get(dav.SupportedReportSet.tag)
            found[href] = element is None or any(
                "sync-collection" in str(node.tag) for node in element.iter()
            )
    return found
