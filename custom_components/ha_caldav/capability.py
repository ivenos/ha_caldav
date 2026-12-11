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

from .connection import calendar_key, display_name, origin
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

    Copies map the key of each calendar the listing leaves out to the one it
    lists in its place, for a calendar the account reaches more than once:
    through its own home, as SOGo's subscription or a share, or through
    several accounts it acts for. Own holds the keys of the account's own
    calendars it shared into this home, which the listing leaves out too.
    Listed is False when the home could not be listed.
    """

    home: Any
    addresses: list[str]
    owner: str
    copies: Mapping[str, str] = field(default_factory=dict)
    own: frozenset[str] = frozenset()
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

    A delegated calendar is named with its owner, as it may share its name
    with one of the account's own. SOGo names it so by itself. A calendar
    reached more than once, in the account's own home as SOGo's subscription
    or a share, or through several accounts it acts for, is listed once, and
    an own calendar shared with the delegator is not listed again. The
    delegations are None when the server could not tell them.
    """
    principal = client.principal()
    # caldav moves the client to the host of the home on reading it, as on iCloud.
    principal.calendar_home_set  # noqa: B018
    own = list(principal.calendars())
    calendars = list(own)
    delegations = fetch_delegations(client, principal)
    seen = {calendar_key(calendar.url) for calendar in calendars}
    own_names = {_name(calendar.url): calendar_key(calendar.url) for calendar in own}
    owners = cache(partial(_owners, principal.calendar_home_set))
    links: list[tuple[str, str]] = []
    places: dict[str, int | None] = {}
    held: dict[str, _Holder] = {}
    kinds: dict[tuple[str, ...], set[str]] = {}
    instances: set[str] = set()
    for index, delegation in enumerate(delegations or []):
        try:
            delegated = delegation.home.calendars()
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug(
                "Could not list the calendars of %s: %s", delegation.owner, err
            )
            delegations[index] = replace(delegation, listed=False)
            continue
        theirs = _owners(delegation.home) if delegated else {}
        held.update(theirs)
        for copy, original in {
            **_copies(own_names, delegation, delegated, theirs, owners),
            **_shared_with_us(theirs, owners),
        }.items():
            links.append((copy, original))
            places[copy] = None
            places.setdefault(original, index)
        mine = _shared_back(theirs, principal, owners)
        if mine:
            delegations[index] = replace(delegation, own=frozenset(mine))
        for calendar in delegated:
            key = calendar_key(calendar.url)
            places.setdefault(key, index)
            if key not in mine and (kind := _kind(key, theirs, delegation.owner)):
                kinds.setdefault(kind, set()).add(key)
            if (holder := theirs.get(key)) and (
                holder.shared_in or holder.owner not in (None, delegation.owner)
            ):
                instances.add(key)
            if key not in seen and key not in mine:
                seen.add(key)
                name = display_name(calendar)
                if delegation.owner.lower() not in name.lower():
                    name = f"{name} ({delegation.owner})"
                calendars.append(
                    caldav.Calendar(
                        client=client,
                        url=calendar.url,
                        parent=calendar.parent,
                        name=name,
                    )
                )
    links += [
        (key, min(keys)) for keys in kinds.values() if len(keys) > 1 for key in keys
    ]
    if delegations and links:
        if None in places.values():
            held.update(owners())
        for index, copies in _kept(links, places, held, instances).items():
            delegations[index] = replace(delegations[index], copies=copies)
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
    delegated: list[Any],
    theirs: dict[str, _Holder],
    owners: Callable[[], dict[str, _Holder]],
) -> dict[str, str]:
    """Return own calendar key -> delegated calendar key, for copies by name.

    SOGo subscribes a delegate to each calendar it may act on, in the
    delegate's own home as <owner>_<name>. Nextcloud keeps a calendar shared
    with the account there as <name>_shared_by_<owner>, and one a third
    account shared with both under that name in each home. Each copy names the
    account it copies from as the owner.
    """
    login = delegation.owner.translate(_CSS_ESCAPES)
    if login[:1].isdecimal():
        login = f"_{login}"
    found = {}
    for calendar in delegated:
        name, key = _name(calendar.url), calendar_key(calendar.url)
        named = {
            f"{login}_{name}": delegation.owner,
            f"{name}_shared_by_{delegation.owner}": delegation.owner,
        }
        holder = theirs.get(key)
        if holder and holder.owner and name.endswith(f"_shared_by_{holder.owner}"):
            named[name] = holder.owner
        for copy, owner in named.items():
            if (
                (mine := own.get(copy)) is not None
                and (ours := owners().get(mine)) is not None
                and ours.owner == owner
            ):
                found[mine] = key
    return found


def _kind(key: str, holders: dict[str, _Holder], account: str) -> tuple[str, ...]:
    """Return what a delegated calendar is the same as, empty if unknown.

    sabre/dav names the resource every instance of a calendar shares.
    Nextcloud names an instance <name>_shared_by_<owner>, after the original.
    """
    if (holder := holders.get(key)) is None:
        return ()
    if holder.resource:
        return (holder.resource,)
    name = _name(key)
    if holder.owner and name.endswith(suffix := f"_shared_by_{holder.owner}"):
        return (holder.owner, name.removesuffix(suffix))
    return (account, name) if holder.owner == account else ()


def _kept(
    links: list[tuple[str, str]],
    places: dict[str, int | None],
    held: dict[str, _Holder],
    instances: set[str],
) -> dict[int, dict[str, str]]:
    """Return delegation index -> key left out -> key listed in its place.

    Linked keys show the same calendar. The one listed is one the account can
    write through, a delegated one before its own copy, a delegator's original
    before an instance shared with a delegator, and the first by key among
    equals, so a poll does not flip it.
    """
    root: dict[str, str] = {}

    def find(key: str) -> str:
        while (up := root.get(key, key)) != key:
            key = up
        return key

    for one, other in links:
        root[find(one)] = find(other)
    groups: dict[str, set[str]] = {}
    for key in {key for link in links for key in link}:
        groups.setdefault(find(key), set()).add(key)

    def rank(key: str) -> tuple[bool, bool, bool, str]:
        holder = held.get(key)
        writable = holder is None or holder.writable
        return not writable, places[key] is None, key in instances, key

    copies: dict[int, dict[str, str]] = {}
    for keys in groups.values():
        if len(keys) < 2:
            continue
        kept = min(keys, key=rank)
        index = min(place for key in keys if (place := places[key]) is not None)
        copies.setdefault(index, {}).update({key: kept for key in keys if key != kept})
    return copies


class _Holder(NamedTuple):
    owner: str | None
    resource: str | None
    shared_in: bool
    writable: bool


def _owners(home: Any) -> dict[str, _Holder]:
    """Return calendar key -> owner, shared resource and access, for a home.

    Shared in means another account shared it with this one.
    """
    try:
        response = home.get_properties(
            [dav.Owner(), ShareResourceUri(), ShareAccess(), CurrentUserPrivilegeSet()],
            depth=1,
            parse_response_xml=False,
        )
        found = objects_and_props(response, home.url)
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("Could not read who owns the calendars: %s", err)
        return {}
    holders = {}
    for key, props in found.items():
        owner = href_in(props.get(dav.Owner.tag))
        holders[key] = _Holder(
            _name(owner) if owner else None,
            href_in(props.get(ShareResourceUri.tag)),
            shared_in(props.get(ShareAccess.tag)),
            _writable(props.get(CurrentUserPrivilegeSet.tag)),
        )
    return holders


_SHARED_IN = {ns("D", "read"), ns("D", "read-write")}


def shared_in(access: Any) -> bool:
    """Return whether a sabre/dav share-access says another account shared it."""
    return access is not None and any(item.tag in _SHARED_IN for item in access)


def href_in(holder: Any) -> str | None:
    """Return the href a property holds, None for none."""
    return None if holder is None else holder.findtext(dav.Href.tag) or None


def _shared_with_us(
    theirs: dict[str, _Holder], owners: Callable[[], dict[str, _Holder]]
) -> dict[str, str]:
    """Return own calendar key -> delegated calendar key, by sabre/dav's resource.

    sabre/dav keeps a calendar shared with an account in that account's home,
    owned by it and naming the resource of the calendar shared, which is the
    delegator's own or one shared with the delegator too.
    """
    resources = {item.resource: key for key, item in theirs.items() if item.resource}
    if not resources:
        return {}
    return {
        key: resources[item.resource]
        for key, item in owners().items()
        if item.shared_in and item.resource in resources
    }


def _shared_back(
    theirs: dict[str, _Holder], principal: Any, owners: Callable[[], dict[str, _Holder]]
) -> set[str]:
    """Return the keys in a delegator's home of calendars the account owns.

    Nextcloud names the account as their owner, sabre/dav names the resource
    of one of the account's own calendars.
    """
    if not theirs:
        return set()
    login = _name(principal.url)
    shared: set[str] = set()
    if any(item.shared_in and item.resource for item in theirs.values()):
        shared = {
            item.resource
            for item in owners().values()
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
                writable=_writable(props.get(CurrentUserPrivilegeSet.tag)),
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


def _writable(element: Any) -> bool:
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
