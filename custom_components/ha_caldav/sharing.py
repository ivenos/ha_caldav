"""Sharing a calendar with other accounts, which no RFC covers.

Nextcloud speaks the ownCloud dialect and sabre/dav, Baikal with it, the
draft-pot-webdav-resource-sharing one. A server with neither is refused.
"""

from __future__ import annotations

import logging
from typing import Any, ClassVar
from urllib.parse import unquote

import caldav
from caldav.elements import cdav, dav
from caldav.elements.base import BaseElement
from caldav.lib.error import PutError, errmsg
from lxml import etree

from .capability import ShareAccess, href_in, objects_and_props, shared_in
from .connection import calendar_key, display_name
from .errors import Refused

_LOGGER = logging.getLogger(__name__)

_OC = "http://owncloud.org/ns"
_DAV = "DAV:"
_SABRE = "http://sabredav.org/ns"


class _OwncloudInvite(BaseElement):
    tag: ClassVar[str] = f"{{{_OC}}}invite"


class _DavInvite(BaseElement):
    tag: ClassVar[str] = f"{{{_DAV}}}invite"


def _invite(calendar: caldav.Calendar) -> tuple[str, Any, dict[str, Any]]:
    """Return the dialect a calendar is shared in, whom with, and all it answered."""
    response = calendar.get_properties(
        [_OwncloudInvite(), _DavInvite(), dav.Owner(), ShareAccess()],
        parse_response_xml=False,
    )
    for props in objects_and_props(response, calendar.url).values():
        for dialect, tag in ((_OC, _OwncloudInvite.tag), (_DAV, _DavInvite.tag)):
            if tag in props:
                return dialect, props[tag], props
    raise Refused("sharing_unsupported")


def _require_owned(calendar: caldav.Calendar, props: dict[str, Any]) -> None:
    """Refuse to change the shares of a calendar another account shared.

    sabre/dav gives the account a share access, Nextcloud names the account
    that shared it as the owner.
    """
    owner = href_in(props.get(dav.Owner.tag))
    if shared_in(props.get(ShareAccess.tag)) or (
        owner is not None
        and calendar_key(owner) != calendar_key(calendar.client.principal().url)
    ):
        raise Refused("shared_calendar", name=display_name(calendar))


def read_shares(calendar: caldav.Calendar) -> list[dict[str, Any]]:
    """Return who a calendar is shared with, its owner left out."""
    dialect, invite, _ = _invite(calendar)
    shares = []
    for sharee in invite:
        href = sharee.findtext(dav.Href.tag) or ""
        if dialect == _OC:
            writes = sharee.find(f"{{{_OC}}}access/{{{_OC}}}read-write") is not None
            access: str | None = "read_write" if writes else "read"
            name = sharee.findtext(f"{{{_OC}}}common-name")
        else:
            granted = sharee.find(f"{{{_DAV}}}share-access")
            kinds = (
                []
                if granted is None
                else [etree.QName(item).localname for item in granted]
            )
            access = {"read": "read", "read-write": "read_write"}.get("".join(kinds))
            name = sharee.findtext(f"{{{_DAV}}}prop/{dav.DisplayName.tag}")
        if not href or access is None:
            continue
        share = {"user": unquote(_short(href)), "href": href, "access": access}
        if name:
            share["name"] = name
        if sharee.find(f"{{{_DAV}}}invite-invalid") is not None:
            share["invalid"] = True
        shares.append(share)
    return shares


def share_calendar(calendar: caldav.Calendar, user: str, write: bool) -> None:
    """Share a calendar with an account, or change what that account may do.

    sabre/dav keeps a sharee it could not find, as invalid; Nextcloud drops
    one without a word. Neither is a share.
    """
    dialect, _, props = _invite(calendar)
    _require_owned(calendar, props)
    href = _href(dialect, user)
    if dialect == _DAV and {"?", "#"} & set(href):
        # sabre/dav reads the address of a share as a URI.
        raise Refused("sharee_not_found", user=user)
    access = "read-write" if write else "read"
    found = _principals(calendar.client, user)
    if dialect == _OC and len(found) == 1:
        # Nextcloud 35.0.4 no longer takes an email address as a principal.
        href = _below_root(found[0])
    sharees = [href, *found]
    shares = read_shares(calendar)
    before = {(share["href"], share["access"]) for share in shares}
    response = _request(calendar, dialect, href, access)
    if response.status not in (200, 204):
        # sabre/dav keeps one share per account and answers 500 to another address.
        if dialect == _OC or not _duplicate(response):
            raise PutError(errmsg(response))
        known = _listed_as(calendar.client, user, href, shares)
        retry = _href(dialect, _short(known[0]["href"])) if known else href
        if retry == href:
            raise PutError(errmsg(response))
        href = retry
        sharees.append(href)
        _post(calendar, dialect, href, access)
    after = read_shares(calendar)
    listed = [
        share
        for share in after
        if any(_same(share["href"], sharee) for sharee in sharees)
    ] or [
        # Nextcloud takes an email address and lists the account it belongs to.
        share
        for share in after
        if (share["href"], share["access"]) not in before
    ]
    if not listed or listed[0].get("invalid"):
        if listed:
            _post(calendar, dialect, href, None)
        raise Refused("sharee_not_found", user=user)


def unshare_calendar(calendar: caldav.Calendar, user: str) -> None:
    """Stop sharing a calendar with an account."""
    dialect, _, props = _invite(calendar)
    _require_owned(calendar, props)
    href = _href(dialect, user)
    before = read_shares(calendar)
    listed = [share for share in before if _same(share["href"], href)]
    if dialect == _OC and ":" not in user and "/" not in user:
        # Nextcloud lets a user and a group carry the same name.
        named = user.strip().lower()
        same_name = [
            share
            for share in before
            if named in {share["user"].lower(), _short(share["href"]).lower()}
        ]
        if len(same_name) > 1:
            raise Refused("sharee_unclear", user=user)
        listed = listed or same_name
    if not listed and dialect == _OC and "@" in user:
        found = _principals(calendar.client, user)
        listed = [
            share for share in before if any(_same(share["href"], key) for key in found)
        ]
        if len(listed) > 1:
            raise Refused("sharee_unclear", user=user)
        if not listed:
            _post(calendar, dialect, href, None)
            if len(read_shares(calendar)) < len(before):
                return
    if not listed and dialect == _DAV:
        listed = _listed_as(calendar.client, user, href, before, posted=False)
    if not listed:
        raise Refused("not_shared_with", user=user)
    # sabre/dav lists a principal by its path and drops it by the address it
    # was shared under.
    known = (
        listed[0]["href"]
        if dialect == _OC
        else _href(dialect, _short(listed[0]["href"]))
    )
    _post(calendar, dialect, known, None)


def _href(dialect: str, user: str) -> str:
    """Return the address a server knows an account by.

    Nextcloud names one by its principal, where sabre/dav takes that or an
    email address. Any other value that already is an address is left alone.
    """
    user = user.strip()
    if _email(user):
        address = user[len("mailto:") :]
        # Nextcloud drops a sharee sent as mailto: without a word.
        user = address if dialect == _OC else f"mailto:{address}"
    if ":" in user or "/" in user:
        return user
    if dialect == _OC:
        return f"principal:principals/users/{user}"
    return f"mailto:{user}" if "@" in user else f"principals/{user}"


def _principals(client: caldav.DAVClient, user: str) -> list[str]:
    """Return the principals an email address is a calendar user address of.

    Nextcloud lists a share made by address under the principal. RFC 3744
    matches a search by substring, so each answer is checked whole.
    """
    address = user.strip()
    if _email(address):
        address = address[len("mailto:") :]
    if "@" not in address or ":" in address or "/" in address:
        return []
    # Nextcloud finds no address searched for with its mailto: scheme.
    found = _search(client, cdav.CalendarUserAddressSet.tag, address)
    wanted = f"mailto:{address}".lower()
    return [
        key
        for key, props in found.items()
        if (held := props.get(cdav.CalendarUserAddressSet.tag)) is not None
        and any(
            (item.text or "").strip().lower() == wanted
            for item in held.iter(dav.Href.tag)
        )
    ]


def _listed_as(
    client: caldav.DAVClient,
    user: str,
    href: str,
    shares: list[dict[str, Any]],
    *,
    posted: bool = True,
) -> list[dict[str, Any]]:
    """Return the share of the account an address names, however sabre/dav lists it.

    sabre/dav lists a share under the principal or the email address it was
    made with, and hides the email address of a principal from other accounts.
    """
    found: dict[str, list[str]] = {}
    unclear = False
    for share in shares:
        if _same(share["href"], href):
            return [share]
        if share.get("invalid") or _email(share["href"]) == _email(href):
            continue
        address, path = (href, share["href"]) if _email(href) else (share["href"], href)
        if address not in found:
            found[address] = _holders(client, address.split(":", 1)[1])
        if any(_same(key, path) for key in found[address]):
            # sabre/dav's LIKE takes _ and % as wildcards; only a 500 proves a match.
            if len(found[address]) == 1 and (posted or not {"_", "%"} & set(address)):
                return [share]
            unclear = True
    if unclear:
        raise Refused("sharee_unclear", user=user)
    return []


def _duplicate(response: Any) -> bool:
    """Return whether sabre/dav refused a share for one the account has already."""
    # PDO's code for the UNIQUE (calendarid, principaluri) such a share breaks.
    return response.status == 500 and "SQLSTATE[23000]" in response.raw


def _holders(client: caldav.DAVClient, address: str) -> list[str]:
    """Return the principals whose sabre/dav email address may be the address.

    sabre/dav searches the address with SQL LIKE, where _ stands for any one
    character and % for any number, so the address is searched with _ in
    place of each %, and a principal it also finds with one more character
    holds a longer address. It finds none searched for with the mailto: scheme.
    """
    if "\\" in address:
        # MySQL and PostgreSQL take a backslash in LIKE as an escape character.
        return []
    tag = f"{{{_SABRE}}}email-address"
    pattern = address.replace("%", "_")
    longer = {
        *_search(client, tag, f"_{pattern}"),
        *_search(client, tag, f"{pattern}_"),
    }
    return [key for key in _search(client, tag, pattern) if key not in longer]


def _search(
    client: caldav.DAVClient, tag: str, match: str
) -> dict[str, dict[str, Any]]:
    """Return principal key -> properties for the principals a property matches."""
    root = etree.Element(
        f"{{{_DAV}}}principal-property-search",
        nsmap={"d": _DAV, "c": "urn:ietf:params:xml:ns:caldav", "s": _SABRE},
    )
    search = etree.SubElement(root, f"{{{_DAV}}}property-search")
    etree.SubElement(etree.SubElement(search, dav.Prop.tag), tag)
    etree.SubElement(search, f"{{{_DAV}}}match").text = match
    etree.SubElement(etree.SubElement(root, dav.Prop.tag), tag)
    etree.SubElement(root, f"{{{_DAV}}}apply-to-principal-collection-set")
    try:
        response = client.report(
            str(client.principal().url),
            etree.tostring(root, xml_declaration=True, encoding="utf-8"),
            0,
        )
        return objects_and_props(response, client.url)
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("Could not look up the principal of %s: %s", match, err)
        return {}


def _email(href: str) -> bool:
    return href.lower().startswith("mailto:")


def _below_root(key: str) -> str:
    """Return the address Nextcloud shares with for a principal's path."""
    return "principal:principals/" + key.rstrip("/").split("/principals/", 1)[1]


def _short(href: str) -> str:
    """Return the name or email address in a sharee's address."""
    bare = href.removeprefix("principal:").removeprefix("mailto:")
    return bare.rstrip("/").rsplit("/", 1)[-1]


def _same(listed: str, sent: str) -> bool:
    """Return whether a listed sharee is the one asked for.

    sabre/dav lists a principal by its full path, Nextcloud by its path below
    the DAV root.
    """
    listed, sent = (
        href.rstrip("/").lower().removeprefix("principal:") for href in (listed, sent)
    )
    return listed == sent or listed.endswith("/" + sent) or sent.endswith("/" + listed)


def _post(
    calendar: caldav.Calendar, dialect: str, href: str, access: str | None
) -> None:
    """Send one sharee with its access, None taking the share away."""
    response = _request(calendar, dialect, href, access)
    if response.status not in (200, 204):
        raise PutError(errmsg(response))


def _request(
    calendar: caldav.Calendar, dialect: str, href: str, access: str | None
) -> Any:
    if dialect == _OC:
        root = etree.Element(f"{{{_OC}}}share", nsmap={"d": _DAV, "o": _OC})
        change = etree.SubElement(root, f"{{{_OC}}}{'set' if access else 'remove'}")
        etree.SubElement(change, dav.Href.tag).text = href
        if access == "read-write":
            etree.SubElement(change, f"{{{_OC}}}read-write")
        content_type = "application/xml; charset=utf-8"
    else:
        root = etree.Element(f"{{{_DAV}}}share-resource", nsmap={"d": _DAV})
        sharee = etree.SubElement(root, f"{{{_DAV}}}sharee")
        etree.SubElement(sharee, dav.Href.tag).text = href
        granted = etree.SubElement(sharee, f"{{{_DAV}}}share-access")
        etree.SubElement(granted, f"{{{_DAV}}}{access or 'no-access'}")
        content_type = "application/davsharing+xml; charset=utf-8"
    body = etree.tostring(root, xml_declaration=True, encoding="utf-8")
    return calendar.client.request(
        str(calendar.url), "POST", body, {"Content-Type": content_type}
    )
