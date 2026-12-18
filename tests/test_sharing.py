import re
from types import SimpleNamespace
from unittest.mock import Mock, patch

from caldav.lib.error import PutError
from caldav.lib.url import URL
from homeassistant.const import CONF_PASSWORD, CONF_URL, CONF_USERNAME, CONF_VERIFY_SSL
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from lxml import etree
import pytest
from pytest_homeassistant.common import MockConfigEntry, MockUser

from custom_components.ha_caldav.const import DOMAIN
from custom_components.ha_caldav.errors import Refused
from custom_components.ha_caldav.sharing import (
    read_shares,
    share_calendar,
    unshare_calendar,
)

D = "{DAV:}"
OC = "{http://owncloud.org/ns}"


class SharedCalendar:
    """A calendar that keeps its sharees the way Nextcloud ("oc") or sabre/dav
    ("dav") does: Nextcloud drops an account it does not know, sabre/dav keeps it
    as invalid and lists a principal by its full path."""

    def __init__(
        self,
        dialect: str | None,
        known: tuple[str, ...] = ("ann",),
        owner: str = "me",
        access: str = "",
    ) -> None:
        self.url = URL("https://dav.test/dav.php/calendars/me/work/")
        # Nextcloud resolves an email address to the account it belongs to.
        self.emails = {"ann@example.com": "ann"}
        self.resolves_emails = True
        self.client = self
        self.dialect = dialect
        self.known = known
        self.owner = owner
        self.access = access
        self.sharees: dict[str, str] = {}
        self.posts: list[tuple[str, bytes]] = []
        self.status = 200

    def principal(self):
        return SimpleNamespace(url=URL("https://dav.test/dav.php/principals/me/"))

    def get_properties(self, props, parse_response_xml=False):
        root = etree.Element(f"{D}multistatus")
        response = etree.SubElement(root, f"{D}response")
        etree.SubElement(response, f"{D}href").text = "/dav.php/calendars/me/work/"
        for tag, mine in ((f"{OC}invite", "oc"), (f"{D}invite", "dav")):
            propstat = etree.SubElement(response, f"{D}propstat")
            invite = etree.SubElement(etree.SubElement(propstat, f"{D}prop"), tag)
            found = self.dialect == mine
            etree.SubElement(propstat, f"{D}status").text = (
                "HTTP/1.1 200 OK" if found else "HTTP/1.1 404 Not Found"
            )
            if found:
                self._list(invite)
        propstat = etree.SubElement(response, f"{D}propstat")
        held = etree.SubElement(propstat, f"{D}prop")
        owner = etree.SubElement(held, f"{D}owner")
        etree.SubElement(owner, f"{D}href").text = f"/dav.php/principals/{self.owner}/"
        if self.access:
            etree.SubElement(etree.SubElement(held, f"{D}share-access"), self.access)
        etree.SubElement(propstat, f"{D}status").text = "HTTP/1.1 200 OK"
        return SimpleNamespace(tree=root)

    def report(self, url, body, depth=0):
        """Search principals by address as Nextcloud does: a substring, in any case."""
        searched = etree.XML(body).findtext(f".//{D}match").lower()
        root = etree.Element(f"{D}multistatus")
        for address, user in self.emails.items():
            if self.dialect != "oc" or searched not in address.lower():
                continue
            response = etree.SubElement(root, f"{D}response")
            etree.SubElement(
                response, f"{D}href"
            ).text = f"/remote.php/dav/principals/users/{user}/"
            propstat = etree.SubElement(response, f"{D}propstat")
            held = etree.SubElement(
                etree.SubElement(propstat, f"{D}prop"),
                "{urn:ietf:params:xml:ns:caldav}calendar-user-address-set",
            )
            etree.SubElement(held, f"{D}href").text = f"mailto:{address}"
            etree.SubElement(propstat, f"{D}status").text = "HTTP/1.1 200 OK"
        return SimpleNamespace(status=207, tree=root)

    def _list(self, invite) -> None:
        if self.dialect == "dav":
            owner = etree.SubElement(invite, f"{D}sharee")
            etree.SubElement(owner, f"{D}href").text = "/dav.php/principals/me"
            etree.SubElement(
                etree.SubElement(owner, f"{D}share-access"), f"{D}shared-owner"
            )
        for href, access in self.sharees.items():
            if self.dialect == "oc":
                user = etree.SubElement(invite, f"{OC}user")
                etree.SubElement(user, f"{D}href").text = href
                etree.SubElement(user, f"{OC}common-name").text = "Ann"
                granted = etree.SubElement(user, f"{OC}access")
                etree.SubElement(granted, f"{OC}{access}")
            else:
                sharee = etree.SubElement(invite, f"{D}sharee")
                etree.SubElement(sharee, f"{D}href").text = href
                etree.SubElement(
                    etree.SubElement(sharee, f"{D}share-access"), f"{D}{access}"
                )
                if not self._knows(href):
                    etree.SubElement(sharee, f"{D}invite-invalid")

    def _knows(self, href: str) -> bool:
        return href.rstrip("/").rsplit("/", 1)[-1].removeprefix("mailto:") in self.known

    def request(self, url, method, body, headers):
        self.posts.append((headers["Content-Type"], body))
        root = etree.XML(body)
        if self.status == 200 and self.dialect == "oc":
            for change in root:
                href = change.findtext(f"{D}href")
                address = href.rsplit("/", 1)[-1].lower()
                for known, user in self.emails.items():
                    if known.lower() == address and self.resolves_emails:
                        href = f"principal:principals/users/{user}"
                if etree.QName(change).localname == "remove":
                    self.sharees.pop(href, None)
                elif self._knows(href):
                    writes = change.find(f"{OC}read-write") is not None
                    self.sharees[href] = "read-write" if writes else "read"
        elif self.status == 200:
            for sharee in root:
                href = sharee.findtext(f"{D}href")
                if href.startswith("principals/"):
                    href = f"/dav.php/{href}"
                access = etree.QName(sharee.find(f"{D}share-access")[0]).localname
                if access == "no-access":
                    self.sharees.pop(href, None)
                else:
                    self.sharees[href] = access
        return SimpleNamespace(status=self.status, reason="", raw="")


def test_nextcloud_is_asked_to_share_with_a_principal() -> None:
    calendar = SharedCalendar("oc")

    share_calendar(calendar, "ann", write=True)

    content_type, body = calendar.posts[0]
    assert content_type.startswith("application/xml")
    assert b"<d:href>principal:principals/users/ann</d:href>" in body
    assert b"read-write" in body
    assert read_shares(calendar) == [
        {
            "user": "ann",
            "href": "principal:principals/users/ann",
            "access": "read_write",
            "name": "Ann",
        }
    ]


def test_nextcloud_shares_with_the_account_an_email_address_belongs_to() -> None:
    calendar = SharedCalendar("oc")

    share_calendar(calendar, "ann@example.com", write=False)

    assert [share["user"] for share in read_shares(calendar)] == ["ann"]


@pytest.mark.parametrize("address", ["ann@example.com", "mailto:ann@example.com"])
def test_nextcloud_that_takes_no_email_address_shares_with_its_account(
    address: str,
) -> None:
    calendar = SharedCalendar("oc")
    calendar.resolves_emails = False

    share_calendar(calendar, address, write=False)
    share_calendar(calendar, address, write=True)

    assert calendar.sharees == {"principal:principals/users/ann": "read-write"}


@pytest.mark.parametrize("address", ["ann@example.com", "mailto:ann@example.com"])
def test_nextcloud_that_takes_no_email_address_unshares_its_account(
    address: str,
) -> None:
    calendar = SharedCalendar("oc")
    calendar.resolves_emails = False
    share_calendar(calendar, "ann", write=False)

    unshare_calendar(calendar, address)

    assert calendar.sharees == {}


def test_sabre_is_asked_to_share_with_a_principal_or_an_address() -> None:
    calendar = SharedCalendar("dav", known=("ann", "ann@example.com"))

    share_calendar(calendar, "ann", write=False)
    share_calendar(calendar, "ann@example.com", write=True)

    content_type, body = calendar.posts[0]
    assert content_type.startswith("application/davsharing+xml")
    assert b"<d:href>principals/ann</d:href>" in body
    assert b"<d:read/>" in body
    assert read_shares(calendar) == [
        {"user": "ann", "href": "/dav.php/principals/ann", "access": "read"},
        {
            "user": "ann@example.com",
            "href": "mailto:ann@example.com",
            "access": "read_write",
        },
    ]


def test_an_address_given_whole_is_sent_as_it_is() -> None:
    calendar = SharedCalendar("oc", known=("staff",))

    share_calendar(calendar, "principal:principals/groups/staff", write=False)

    assert b"<d:href>principal:principals/groups/staff</d:href>" in calendar.posts[0][1]


def test_an_account_nextcloud_does_not_know_is_refused() -> None:
    """Nextcloud answers 200 and shares with nobody."""
    calendar = SharedCalendar("oc")

    with pytest.raises(Refused, match="sharee_not_found"):
        share_calendar(calendar, "nobody", write=False)


def test_an_account_sabre_does_not_know_is_taken_back_out() -> None:
    """sabre/dav keeps the sharee, marked invalid."""
    calendar = SharedCalendar("dav")

    with pytest.raises(Refused, match="sharee_not_found"):
        share_calendar(calendar, "nobody", write=False)

    assert calendar.sharees == {}
    assert b"no-access" in calendar.posts[-1][1]


@pytest.mark.parametrize("dialect", ["oc", "dav"])
def test_a_share_is_taken_away_by_the_name_it_is_listed_under(dialect: str) -> None:
    calendar = SharedCalendar(dialect)
    share_calendar(calendar, "ann", write=True)

    unshare_calendar(calendar, read_shares(calendar)[0]["user"])

    assert calendar.sharees == {}


def test_taking_away_a_share_that_is_not_there_is_refused() -> None:
    calendar = SharedCalendar("oc")

    with pytest.raises(Refused, match="not_shared_with"):
        unshare_calendar(calendar, "ann")

    assert calendar.posts == []


def test_a_server_with_neither_dialect_is_refused() -> None:
    calendar = SharedCalendar(None)

    with pytest.raises(Refused, match="sharing_unsupported"):
        read_shares(calendar)
    with pytest.raises(Refused, match="sharing_unsupported"):
        share_calendar(calendar, "ann", write=False)

    assert calendar.posts == []


def test_a_refused_share_is_an_error() -> None:
    calendar = SharedCalendar("oc")
    calendar.status = 403

    with pytest.raises(PutError):
        share_calendar(calendar, "ann", write=False)


ENTRY_DATA = {
    CONF_URL: "https://cloud.example.com/remote.php/dav",
    CONF_USERNAME: "iven",
    CONF_PASSWORD: "secret",
    CONF_VERIFY_SSL: True,
}


async def _setup(hass: HomeAssistant) -> Mock:
    calendar = Mock()
    calendar.name = "Personal"
    calendar.url = "https://cloud.example.com/remote.php/dav/Personal"
    calendar.search.return_value = []
    entry = MockConfigEntry(domain=DOMAIN, title="iven", data=ENTRY_DATA, unique_id="x")
    entry.add_to_hass(hass)
    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        client.return_value.principal.return_value.calendars.return_value = [calendar]
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return calendar


async def test_the_share_action_hands_on_the_account_and_its_access(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)

    with patch("custom_components.ha_caldav.services.share_calendar") as share:
        await hass.services.async_call(
            DOMAIN,
            "share_calendar",
            {"entity_id": "calendar.personal", "user": "ann", "access": "read_write"},
            blocking=True,
        )

    assert share.call_args.args[1:] == ("ann", True)


async def test_the_shares_of_a_calendar_are_returned(hass: HomeAssistant) -> None:
    await _setup(hass)
    shares = [{"user": "ann", "href": "principals/ann", "access": "read"}]

    with patch("custom_components.ha_caldav.services.read_shares", return_value=shares):
        result = await hass.services.async_call(
            DOMAIN,
            "get_calendar_shares",
            {"entity_id": "calendar.personal"},
            blocking=True,
            return_response=True,
        )

    assert result["calendar.personal"] == {"shares": shares}


@pytest.mark.parametrize(
    ("service", "data"),
    [("share_calendar", {"user": "ann"}), ("unshare_calendar", {"user": "ann"})],
)
async def test_only_an_administrator_shares_a_calendar(
    hass: HomeAssistant, service: str, data: dict
) -> None:
    await _setup(hass)
    user = MockUser(is_owner=False)
    user.add_to_hass(hass)
    user.mock_policy({"entities": {"entity_ids": {"calendar.personal": True}}})

    with (
        patch(f"custom_components.ha_caldav.services.{service}") as write,
        pytest.raises(Unauthorized),
    ):
        await hass.services.async_call(
            DOMAIN,
            service,
            {"entity_id": "calendar.personal", **data},
            blocking=True,
            context=Context(user_id=user.id),
        )

    write.assert_not_called()


async def test_only_an_administrator_lists_the_shares(hass: HomeAssistant) -> None:
    await _setup(hass)
    user = MockUser(is_owner=False)
    user.add_to_hass(hass)
    user.mock_policy({"entities": {"entity_ids": {"calendar.personal": True}}})

    with (
        patch("custom_components.ha_caldav.services.read_shares") as read,
        pytest.raises(Unauthorized),
    ):
        await hass.services.async_call(
            DOMAIN,
            "get_calendar_shares",
            {"entity_id": "calendar.personal"},
            blocking=True,
            return_response=True,
            context=Context(user_id=user.id),
        )

    read.assert_not_called()


def test_sharing_again_by_email_with_the_same_access_is_no_error() -> None:
    """Nextcloud lists the share under the principal the address belongs to."""
    calendar = SharedCalendar("oc")
    share_calendar(calendar, "ann@example.com", write=False)

    share_calendar(calendar, "ann@example.com", write=False)

    assert calendar.sharees == {"principal:principals/users/ann": "read"}


def test_sharing_again_by_email_in_another_case_is_no_error() -> None:
    calendar = SharedCalendar("oc")
    calendar.emails = {"Ann@Example.com": "ann"}
    share_calendar(calendar, "Ann@Example.com", write=False)

    share_calendar(calendar, "ann@EXAMPLE.com", write=False)

    assert calendar.sharees == {"principal:principals/users/ann": "read"}


def test_an_address_found_only_inside_another_does_not_count_as_shared() -> None:
    calendar = SharedCalendar("oc", known=("joann",))
    calendar.emails["joann@example.com"] = "joann"
    share_calendar(calendar, "joann@example.com", write=False)

    with pytest.raises(Refused, match="sharee_not_found"):
        share_calendar(calendar, "ann@example.com", write=False)


@pytest.mark.parametrize(
    ("dialect", "owner", "access"),
    [("oc", "boss", ""), ("dav", "me", f"{D}read-write")],
    ids=["nextcloud_names_the_sharer_as_owner", "sabre_gives_a_share_access"],
)
def test_a_calendar_shared_with_the_account_is_shared_only_by_its_owner(
    dialect: str, owner: str, access: str
) -> None:
    calendar = SharedCalendar(dialect, owner=owner, access=access)

    with pytest.raises(Refused, match="shared_calendar"):
        share_calendar(calendar, "ann", write=False)
    with pytest.raises(Refused, match="shared_calendar"):
        unshare_calendar(calendar, "ann")

    assert calendar.posts == []
    assert read_shares(calendar) == []


def test_an_own_calendar_shared_out_on_sabre_is_shared_further() -> None:
    calendar = SharedCalendar("dav", access=f"{D}shared-owner")

    share_calendar(calendar, "ann", write=False)

    assert calendar.sharees == {"/dav.php/principals/ann": "read"}


async def test_the_share_action_names_a_calendar_shared_with_the_account(
    hass: HomeAssistant,
) -> None:
    calendar = await _setup(hass)
    answer = SharedCalendar("oc", owner="boss")
    calendar.get_properties.side_effect = answer.get_properties
    calendar.client.principal.return_value.url = answer.principal().url

    with pytest.raises(ServiceValidationError) as refusal:
        await hass.services.async_call(
            DOMAIN,
            "share_calendar",
            {"entity_id": "calendar.personal", "user": "ann"},
            blocking=True,
        )

    assert refusal.value.translation_key == "shared_calendar"
    assert refusal.value.translation_placeholders == {"name": "Personal"}
    calendar.client.request.assert_not_called()


def test_a_share_made_by_email_address_is_taken_back_by_it() -> None:
    calendar = SharedCalendar("oc")
    share_calendar(calendar, "ann@example.com", write=False)

    unshare_calendar(calendar, "ann@example.com")

    assert calendar.sharees == {}


def test_nextcloud_finds_a_share_again_by_a_user_given_as_a_mailto_address() -> None:
    calendar = SharedCalendar("oc")
    share_calendar(calendar, "ann", write=False)

    share_calendar(calendar, "mailto:ann@example.com", write=False)

    assert calendar.sharees == {"principal:principals/users/ann": "read"}


def test_nextcloud_is_sent_a_mailto_address_as_the_email_address_it_resolves() -> None:
    calendar = SharedCalendar("oc")
    share_calendar(calendar, "ann", write=False)

    share_calendar(calendar, "mailto:ann@example.com", write=True)
    assert calendar.sharees == {"principal:principals/users/ann": "read-write"}

    unshare_calendar(calendar, "mailto:ann@example.com")
    assert calendar.sharees == {}


SABRE = "{http://sabredav.org/ns}"


DUPLICATE = (
    "<s:message>SQLSTATE[23000]: Integrity constraint violation: 19 UNIQUE "
    "constraint failed: calendarinstances.calendarid, "
    "calendarinstances.principaluri</s:message>"
)


class Sabre(SharedCalendar):
    """sabre/dav with email addresses on its accounts: it keeps one share per
    account, answers 500 to another address of one, reads a sharee as a URI,
    finds a principal by SQL LIKE on its email address without showing the
    address, with a backslash as the escape character where it escapes as
    MySQL does, and finds none by the full path it lists a principal under."""

    def __init__(
        self, emails: dict[str, str] | None = None, escapes: bool = False, **kwargs
    ) -> None:
        super().__init__("dav", **kwargs)
        self.emails = {"ann@example.com": "ann"} if emails is None else emails
        self.escapes = escapes
        self.unresolved: dict[str, str] = {}

    def _account(self, href: str) -> str | None:
        href = re.split("[?#]", href)[0]
        if href.lower().startswith("mailto:"):
            address = href.split(":", 1)[1].lower()
            return next(
                (user for held, user in self.emails.items() if held.lower() == address),
                None,
            )
        name = href.rstrip("/").rsplit("/", 1)[-1]
        return name if name in self.known else None

    def _knows(self, href: str) -> bool:
        return self._account(href) is not None

    def _list(self, invite) -> None:
        for href, access in self.unresolved.items():
            sharee = etree.SubElement(invite, f"{D}sharee")
            etree.SubElement(sharee, f"{D}href").text = href
            etree.SubElement(
                etree.SubElement(sharee, f"{D}share-access"), f"{D}{access}"
            )
            etree.SubElement(sharee, f"{D}invite-invalid")
        super()._list(invite)

    def request(self, url, method, body, headers):
        sharee = etree.XML(body)[0]
        href = sharee.findtext(f"{D}href")
        granted = etree.QName(sharee.find(f"{D}share-access")[0]).localname
        if href.startswith("/"):
            self.posts.append((headers["Content-Type"], body))
            if granted == "no-access":
                self.unresolved.pop(href, None)
            else:
                self.unresolved[href] = granted
            return SimpleNamespace(status=200, reason="", raw="")
        href = f"/dav.php/{href}" if href.startswith("principals/") else href
        account = self._account(href)
        if (
            granted != "no-access"
            and href not in self.sharees
            and account is not None
            and any(self._account(held) == account for held in self.sharees)
        ):
            self.posts.append((headers["Content-Type"], body))
            return SimpleNamespace(
                status=500, reason="Internal Server Error", raw=DUPLICATE
            )
        return super().request(url, method, body, headers)

    def report(self, url, body, depth=0):
        query = etree.XML(body)
        root = etree.Element(f"{D}multistatus")
        if query.find(f"{D}property-search/{D}prop/{SABRE}email-address") is None:
            return SimpleNamespace(status=207, tree=root)
        searched = query.findtext(f"{D}property-search/{D}match")
        wildcards = {"_": ".", "%": ".*"}
        parts = re.findall(r"\\.|." if self.escapes else ".", searched)
        pattern = "".join(wildcards.get(part) or re.escape(part[-1]) for part in parts)
        like = re.compile(f".*{pattern}.*", re.I)
        for address, user in self.emails.items():
            if not like.fullmatch(address):
                continue
            response = etree.SubElement(root, f"{D}response")
            etree.SubElement(response, f"{D}href").text = f"/dav.php/principals/{user}/"
            propstat = etree.SubElement(response, f"{D}propstat")
            etree.SubElement(
                etree.SubElement(propstat, f"{D}prop"), f"{SABRE}email-address"
            )
            etree.SubElement(propstat, f"{D}status").text = "HTTP/1.1 403 Forbidden"
        return SimpleNamespace(status=207, tree=root)


def test_sabre_changes_the_access_of_a_share_by_the_accounts_email_address() -> None:
    calendar = Sabre()
    share_calendar(calendar, "ann", write=False)

    share_calendar(calendar, "ann@example.com", write=True)

    assert calendar.sharees == {"/dav.php/principals/ann": "read-write"}
    assert calendar.unresolved == {}


def test_sabre_shares_again_by_email_address_with_the_same_access() -> None:
    calendar = Sabre()
    share_calendar(calendar, "ann", write=False)

    share_calendar(calendar, "ann@example.com", write=False)

    assert calendar.sharees == {"/dav.php/principals/ann": "read"}
    assert calendar.unresolved == {}


def test_sabre_changes_a_share_by_an_email_address_with_a_like_wildcard_in_it() -> None:
    calendar = Sabre({"john_doe@example.com": "jd"}, known=("jd",))
    share_calendar(calendar, "jd", write=False)

    share_calendar(calendar, "john_doe@example.com", write=True)

    assert calendar.sharees == {"/dav.php/principals/jd": "read-write"}


def test_sabre_shares_again_by_name_an_account_shared_by_email_address() -> None:
    calendar = Sabre()
    share_calendar(calendar, "ann@example.com", write=True)

    share_calendar(calendar, "ann", write=False)

    assert calendar.sharees == {"mailto:ann@example.com": "read"}


def test_sabre_changes_a_share_by_its_email_address_in_another_case() -> None:
    calendar = Sabre({"Ann@Example.com": "ann"})
    share_calendar(calendar, "Ann@Example.com", write=False)

    share_calendar(calendar, "ann@example.com", write=True)

    assert calendar.sharees == {"mailto:Ann@Example.com": "read-write"}


@pytest.mark.parametrize(
    "user", ["ann?x", "ann#x", "ann@example.com?x", "mailto:ann@example.com#x"]
)
def test_sabre_does_not_share_with_the_account_a_part_of_the_name_names(
    user: str,
) -> None:
    calendar = Sabre()

    with pytest.raises(Refused, match="sharee_not_found"):
        share_calendar(calendar, user, write=False)

    assert calendar.sharees == {}
    assert calendar.unresolved == {}


@pytest.mark.parametrize(
    ("shared", "named"),
    [
        ("ann", "ann@example.com"),
        ("ann", "mailto:ann@example.com"),
        ("ann@example.com", "ann"),
    ],
)
def test_sabre_stops_sharing_by_the_other_name_of_the_account(
    shared: str, named: str
) -> None:
    calendar = Sabre()
    share_calendar(calendar, shared, write=False)

    unshare_calendar(calendar, named)

    assert calendar.sharees == {}


def test_sabre_tells_an_address_from_a_longer_one_that_contains_it() -> None:
    calendar = Sabre(
        {"ann@example.com": "ann", "joann@example.com": "joann"}, known=("ann", "joann")
    )
    share_calendar(calendar, "ann", write=False)

    share_calendar(calendar, "ann@example.com", write=True)
    unshare_calendar(calendar, "ann@example.com")

    assert calendar.sharees == {}


@pytest.mark.parametrize(
    ("held", "named"),
    [("joann@example.com", "ann@example.com"), ("ann@example.com", "ann@example.co")],
    ids=["a_longer_one_ends_with_it", "a_longer_one_starts_with_it"],
)
def test_sabre_does_not_stop_sharing_by_an_address_no_account_holds(
    held: str, named: str
) -> None:
    calendar = Sabre({held: "other"}, known=("other",))
    share_calendar(calendar, "other", write=False)

    with pytest.raises(Refused, match="not_shared_with"):
        unshare_calendar(calendar, named)

    assert calendar.sharees == {"/dav.php/principals/other": "read"}


@pytest.mark.parametrize("named", ["john_doe@example.com", "john%doe@example.com"])
def test_sabre_does_not_stop_sharing_by_an_address_that_matches_only_as_a_pattern(
    named: str,
) -> None:
    calendar = Sabre({"john.doe@example.com": "jd"}, known=("jd",))
    share_calendar(calendar, "jd", write=False)

    with pytest.raises(Refused, match="sharee_unclear"):
        unshare_calendar(calendar, named)

    assert calendar.sharees == {"/dav.php/principals/jd": "read"}


@pytest.mark.parametrize("shared", ["ann", "ann@example.com"])
def test_sabre_refuses_an_address_that_more_than_one_account_holds(
    shared: str,
) -> None:
    calendar = Sabre(
        {"ann@example.com": "ann", "ANN@example.com": "ann2"}, known=("ann", "ann2")
    )
    share_calendar(calendar, shared, write=False)
    other = "ann" if "@" in shared else "ann@example.com"

    with pytest.raises(Refused, match="sharee_unclear"):
        share_calendar(calendar, other, write=True)
    with pytest.raises(Refused, match="sharee_unclear"):
        unshare_calendar(calendar, other)

    assert list(calendar.sharees.values()) == ["read"]


def test_sabre_takes_no_address_for_the_account_whose_address_contains_it() -> None:
    calendar = Sabre({"joann@example.com": "joann"}, known=("joann",))
    share_calendar(calendar, "joann", write=False)

    with pytest.raises(Refused, match="sharee_not_found"):
        share_calendar(calendar, "ann@example.com", write=True)

    assert calendar.sharees == {"/dav.php/principals/joann": "read"}


def test_sabre_still_reports_a_failure_no_other_address_explains() -> None:
    calendar = Sabre()
    calendar.status = 403

    with pytest.raises(PutError):
        share_calendar(calendar, "ann@example.com", write=False)


@pytest.mark.parametrize(
    ("status", "raw"),
    [(500, "SQLSTATE[HY000]: General error: 5 database is locked"), (409, DUPLICATE)],
)
def test_sabre_takes_only_its_500_for_a_second_share_as_proof(
    status: int, raw: str
) -> None:
    calendar = Sabre({"john_doe@example.com": "jd"}, known=("jd",))
    share_calendar(calendar, "jd", write=False)
    answers = [SimpleNamespace(status=status, reason="", raw=raw)]
    sent = calendar.request

    def request(*args):
        return answers.pop() if answers else sent(*args)

    with (
        patch.object(calendar, "request", side_effect=request),
        pytest.raises(PutError),
    ):
        share_calendar(calendar, "john_doe@example.co_", write=True)

    assert calendar.sharees == {"/dav.php/principals/jd": "read"}


@pytest.mark.parametrize(
    ("address", "other"),
    [
        ("%b@example.com", "b@example.com"),
        ("_%b@example.com", "ab@example.com"),
        ("b@example.com%", "b@example.com"),
    ],
)
def test_sabre_changes_the_share_of_an_address_with_a_percent_sign_not_its_look_alike(
    address: str, other: str
) -> None:
    calendar = Sabre({address: "own", other: "other"}, known=("own", "other"))
    share_calendar(calendar, "own", write=False)
    share_calendar(calendar, "other", write=False)

    share_calendar(calendar, address, write=True)

    assert calendar.sharees == {
        "/dav.php/principals/own": "read-write",
        "/dav.php/principals/other": "read",
    }


def test_sabre_on_mysql_takes_no_other_account_for_an_address_with_a_backslash() -> (
    None
):
    calendar = Sabre(
        {"a\\_b@example.com": "own", "a_b@example.com": "other"},
        escapes=True,
        known=("own", "other"),
    )
    share_calendar(calendar, "own", write=False)
    share_calendar(calendar, "other", write=False)

    with pytest.raises(PutError):
        share_calendar(calendar, "a\\_b@example.com", write=True)

    assert calendar.sharees == {
        "/dav.php/principals/own": "read",
        "/dav.php/principals/other": "read",
    }


def test_nextcloud_finds_a_share_again_by_an_upper_case_mailto_address() -> None:
    calendar = SharedCalendar("oc")
    share_calendar(calendar, "ann", write=False)

    share_calendar(calendar, "MAILTO:ann@example.com", write=False)

    assert calendar.sharees == {"principal:principals/users/ann": "read"}


def test_sabre_is_sent_an_upper_case_mailto_scheme_in_lower_case() -> None:
    calendar = Sabre()

    share_calendar(calendar, "MAILTO:ann@example.com", write=False)

    assert calendar.sharees == {"mailto:ann@example.com": "read"}


def test_a_group_share_on_nextcloud_is_taken_back_by_the_name_the_list_shows() -> None:
    calendar = SharedCalendar("oc")
    calendar.sharees["principal:principals/groups/family"] = "read"
    [share] = read_shares(calendar)

    unshare_calendar(calendar, share["user"])

    assert read_shares(calendar) == []


def test_a_group_share_on_nextcloud_is_taken_back_by_its_name_in_any_case() -> None:
    calendar = SharedCalendar("oc")
    calendar.sharees["principal:principals/groups/family"] = "read"

    unshare_calendar(calendar, " Family ")

    assert read_shares(calendar) == []


def test_a_group_share_on_nextcloud_listed_in_capitals_is_taken_back() -> None:
    calendar = SharedCalendar("oc")
    calendar.sharees["principal:principals/groups/Family"] = "read"

    unshare_calendar(calendar, "family")

    assert read_shares(calendar) == []


def test_a_name_two_nextcloud_shares_carry_is_refused_on_unshare() -> None:
    calendar = SharedCalendar("oc")
    calendar.sharees["principal:principals/groups/family"] = "read"
    calendar.sharees["principal:principals/circles/family"] = "read"

    with pytest.raises(Refused, match="sharee_unclear"):
        unshare_calendar(calendar, "family")

    assert len(read_shares(calendar)) == 2


def test_a_name_a_nextcloud_user_and_group_share_is_refused_on_unshare() -> None:
    calendar = SharedCalendar("oc")
    calendar.sharees["principal:principals/users/family"] = "read"
    calendar.sharees["principal:principals/groups/family"] = "read"

    with pytest.raises(Refused, match="sharee_unclear"):
        unshare_calendar(calendar, "family")
    unshare_calendar(calendar, "principal:principals/groups/family")

    assert calendar.sharees == {"principal:principals/users/family": "read"}


@pytest.mark.parametrize("user", ["Family Members", "family%20members"])
def test_a_nextcloud_group_with_a_space_is_listed_and_taken_back_by_its_name(
    user: str,
) -> None:
    calendar = SharedCalendar("oc")
    calendar.sharees["principal:principals/groups/Family%20Members"] = "read"

    [share] = read_shares(calendar)
    unshare_calendar(calendar, user)

    assert share["user"] == "Family Members"
    assert read_shares(calendar) == []
