"""How the connection details in a config entry become client arguments."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from http import HTTPStatus
import inspect
import logging
from math import inf
import threading
import time
from typing import Any
from urllib.parse import unquote, urljoin, urlparse, urlunparse

import caldav
from caldav.davclient import requests
from caldav.elements import dav
from caldav.lib.error import AuthorizationError
from homeassistant.const import CONF_URL, CONF_VERIFY_SSL

from .const import (
    CONF_CA_BUNDLE,
    CONF_CLIENT_CERT,
    CONF_CLIENT_KEY,
    CONF_PRINCIPAL,
    DEFAULT_TIMEOUT,
)

_LOGGER = logging.getLogger(__name__)

WELL_KNOWN = "/.well-known/caldav"

UNREACHABLE = requests.exceptions.ConnectTimeout

_LOGIN_CLEARED_FOR = 10

# SOGo refuses every login for up to 8 minutes after its database restarted.
_REFUSED_AGAIN_AFTER = 600

# caldav 3 expands every series it found to recheck it.
UNFILTERED = (
    {"post_filter": False}
    if "post_filter" in inspect.signature(caldav.Calendar.search).parameters
    else {}
)


def calendar_key(url: object) -> str:
    """Return the comparable form of a calendar url.

    Hrefs come back unquoted and need not agree with the url on a trailing slash.
    """
    path = str(url)
    if "://" in path:
        path = urlparse(path).path
    return unquote(path).rstrip("/")


_DEFAULT_PORTS = {"http": 80, "https": 443}


def origin(url: str) -> tuple[str, str, int | None] | None:
    """Return the scheme, host and port of a url, however its host is spelled."""
    try:
        parsed = urlparse(url)
        scheme = parsed.scheme.lower()
        return (
            scheme,
            (parsed.hostname or "").lower(),
            parsed.port or _DEFAULT_PORTS.get(scheme),
        )
    except ValueError:
        return None


def _normalized(url: str) -> str:
    """Return a url in one spelling: lower-case scheme and host, no default port.

    The path loses a trailing slash, and the query and fragment go.
    """
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError:
        return url
    scheme = parsed.scheme.lower()
    if ":" in host:
        host = f"[{host}]"
    if port is not None and port != _DEFAULT_PORTS.get(scheme):
        host = f"{host}:{port}"
    return urlunparse((scheme, host, parsed.path.rstrip("/"), "", "", ""))


def account_key(url: str, username: str) -> str:
    """Return the identity of an account, shared by every spelling of its url.

    Config entries are keyed on this, so changing its shape needs a migration.
    """
    return f"{_normalized(url)}#{username}"


def principal_key(url: str) -> str:
    """Return the comparable form of a principal url.

    The server names one principal per account, whichever of its urls the
    account was entered as.
    """
    return _normalized(url)


def connection_kwargs(
    data: Mapping[str, Any], timeout: float = DEFAULT_TIMEOUT
) -> dict[str, Any]:
    """Return the DAVClient keyword arguments for these connection details.

    A CA bundle path replaces the verify flag, which is how requests reads it.
    """
    verify: bool | str = data.get(CONF_VERIFY_SSL, True)
    if bundle := data.get(CONF_CA_BUNDLE):
        verify = bundle
    cert: str | tuple[str, str] | None = None
    if certificate := data.get(CONF_CLIENT_CERT):
        key = data.get(CONF_CLIENT_KEY)
        cert = (certificate, key) if key else certificate
    return {
        "ssl_verify_cert": verify,
        "ssl_cert": cert,
        "timeout": timeout,
    }


def distinctive(key: str, keys: Iterable[str]) -> str:
    """Return the shortest tail of a calendar key that no other key ends in."""
    others = [other for other in keys if other != key]
    parts = key.split("/")
    for depth in range(1, len(parts) + 1):
        tail = "/".join(parts[-depth:])
        if not any(other == tail or other.endswith(f"/{tail}") for other in others):
            return tail
    return key


def on_sogo(resource: Any) -> bool:
    """Return whether SOGo holds a resource, which its fixed path tells."""
    return "/SOGo/dav/" in str(resource.url)


def display_name(calendar: object) -> str:
    """Return the name a calendar is selected and shown by."""
    # caldav 2 keeps the listed name in an attribute, caldav 3 in props behind
    # a deprecated name property that asks the server when the name is missing.
    attributes = vars(calendar)
    if "name" in attributes:
        return attributes["name"] or "CalDAV"
    return attributes.get("props", {}).get(dav.DisplayName.tag) or "CalDAV"


def without_userinfo(url: str) -> str:
    """Return the url with any user:password@ part removed.

    caldav logs the url it was handed before stripping those itself.
    """
    try:
        parsed = urlparse(url if "://" in url else f"https://{url}")
        if not parsed.username and not parsed.password:
            return url
        host = parsed.hostname or ""
        port = parsed.port
    except ValueError:
        # Too malformed for urlparse; an @ after the first slash is path.
        scheme, sep, rest = url.rpartition("://")
        authority, slash, path = rest.partition("/")
        _, at, host = authority.rpartition("@")
        if not at:
            return url
        return f"{scheme}{sep}{host}{slash}{path}"
    # hostname drops the brackets of an IPv6 literal.
    if ":" in host:
        host = f"[{host}]"
    return urlunparse(parsed._replace(netloc=f"{host}:{port}" if port else host))


def url_candidates(url: str, kwargs: Mapping[str, Any]) -> Iterator[str]:
    """Yield the urls to try, the entered one first. Blocking past the first.

    RFC 6764 puts a bootstrap redirect at /.well-known/caldav, which resolves a
    bare host name. It sits on the same origin, so after UNREACHABLE on the
    entered url it would only wait as long again.
    """
    # A scheme-less entry would reach requests as a relative url.
    entered = without_userinfo(url if "://" in url else f"https://{url}")
    yield entered
    try:
        parsed = urlparse(entered)
    except ValueError:
        return
    if parsed.netloc and parsed.path.rstrip("/") != WELL_KNOWN:
        probe = urlunparse((parsed.scheme, parsed.netloc, WELL_KNOWN, "", "", ""))
        resolved = _resolve_bootstrap(probe, kwargs)
        if resolved is not None and resolved.rstrip("/") != entered.rstrip("/"):
            yield resolved


def stored_principal(data: Mapping[str, Any]) -> list[str]:
    """Return the stored principal url, if it is on the server entered.

    The account may have been entered by a calendar that is gone since.
    """
    url, entered = data.get(CONF_PRINCIPAL), data[CONF_URL]
    return [url] if url and urlparse(url)[:2] == urlparse(entered)[:2] else []


def _resolve_bootstrap(probe: str, kwargs: Mapping[str, Any]) -> str | None:
    """Return where the bootstrap points, followed without credentials.

    Followed with credentials, a redirect answers a digest challenge from
    whoever replied, and that answer cracks offline.
    """
    try:
        response = _request(
            "GET",
            probe,
            allow_redirects=True,
            verify=kwargs.get("ssl_verify_cert", True),
            cert=kwargs.get("ssl_cert"),
            timeout=kwargs.get("timeout", DEFAULT_TIMEOUT),
        )
    except Exception:  # noqa: BLE001
        _LOGGER.debug("Could not reach %s", WELL_KNOWN)
        return None
    if urlparse(probe).scheme == "https" and any(
        urlparse(str(hop.url)).scheme != "https"
        for hop in (*response.history, response)
    ):
        # A proxy terminating TLS without X-Forwarded-Proto redirects to http.
        _LOGGER.debug("Ignoring a bootstrap that steps out of https")
        return None
    resolved = str(response.url)
    # Radicale sends a GET on the root it points to on to its web interface.
    for hop in response.history:
        location = hop.headers.get("Location")
        if location and urlparse(str(hop.url)).path.rstrip("/") == WELL_KNOWN:
            resolved = urljoin(str(hop.url), location)
    # caldav prefers userinfo in the url over the account handed to it.
    return without_userinfo(resolved)


_CHUNK = 10 * 1024

_NOT_SERVED = (
    HTTPStatus.NOT_FOUND,
    HTTPStatus.METHOD_NOT_ALLOWED,
    HTTPStatus.NOT_IMPLEMENTED,
)


class DeadlineAdapter(requests.adapters.HTTPAdapter):
    """An adapter that gives up on an answer that keeps coming in drips.

    requests applies the timeout to each read, so a server that keeps sending
    a few bytes holds a request open for good.
    """

    def send(
        self, request: Any, stream: bool = False, timeout: Any = None, **kwargs: Any
    ) -> Any:
        """Send a request and read its answer while it keeps coming."""
        if isinstance(login := request.headers.get("Authorization"), str):
            # As text a header goes out as latin-1, servers read UTF-8 (RFC 7616 4).
            request.headers["Authorization"] = login.encode()
        response = super().send(request, stream=True, timeout=timeout, **kwargs)
        if stream or response.raw is None or not isinstance(timeout, int | float):
            return response
        try:
            response._content = b"".join(_arriving(request, response, timeout))
        except (
            requests.exceptions.ChunkedEncodingError,
            requests.exceptions.ContentDecodingError,
        ):
            # requests reads past a broken body on a redirect.
            if not response.is_redirect:
                raise
            response._content = b""
        return response


def _arriving(request: Any, response: Any, timeout: float) -> Iterator[bytes]:
    """Yield the answer as it arrives, until a timeout brings less than a chunk.

    A read of a length would wait for all of it. The stretch that fell short
    gets one more read, which may find the end.
    """
    errors = requests.packages.urllib3.exceptions
    window, received, short = time.monotonic() + timeout, 0, False
    try:
        while part := response.raw.read1(_CHUNK, decode_content=True):
            if short:
                response.close()
                raise requests.exceptions.ReadTimeout(
                    f"The answer brought less than {_CHUNK} bytes in {timeout} s",
                    request=request,
                    response=response,
                )
            yield part
            received += len(part)
            if time.monotonic() > window:
                short = received < _CHUNK
                window, received = time.monotonic() + timeout, 0
    except errors.ProtocolError as err:
        raise requests.exceptions.ChunkedEncodingError(err) from err
    except errors.DecodeError as err:
        raise requests.exceptions.ContentDecodingError(err) from err
    except errors.ReadTimeoutError as err:
        raise requests.exceptions.ConnectionError(err) from err
    except errors.SSLError as err:
        raise requests.exceptions.SSLError(err) from err


def _request(method: str, url: str, **kwargs: Any) -> Any:
    """Send one request as requests.request does, through a session of ours."""
    with HostLockedSession() as session:
        return session.request(method, url, **kwargs)


class HostLockedSession(requests.Session):
    """A session that carries no credentials across a change of host or out of https.

    requests drops the Authorization header itself, but the digest response
    hook outlives the redirect and re-signs for the new host. caldav follows a
    calendar home set onto another host, scheme and all.

    It also holds back the account once the server refuses its login: servers
    block an address after a few refused logins, the right password included.
    A trusted login, one that worked before, is tried once more after a while.
    """

    moved_to: str | None = None
    https_only = False
    refused = False
    throttled = False
    trusted = False
    no_caldav = False

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the session, its login not yet confirmed."""
        super().__init__(*args, **kwargs)
        for prefix in ("https://", "http://"):
            self.mount(prefix, DeadlineAdapter())
        self._login = threading.Lock()
        self._cleared_at = -inf
        self._doubted_at = -inf

    def request(self, method: str, url: Any, *args: Any, **kwargs: Any) -> Any:
        """Send a request, following a redirect on the same host with its method.

        requests turns a DELETE redirected with 302 into a GET, and sends a
        PUT, PROPFIND or MKCALENDAR on without its body. caldav tells a bad
        password from a refusal by the reason phrase, which HTTP/2 leaves out.
        A proxy that compresses a GET gives its etag a suffix (RFC 9110 8.8.3.3).
        caldav hands requests a Basic login as str, which goes out as latin-1
        where servers read UTF-8 (RFC 7617 2.1). caldav 2 hands a digest login
        its password as bytes, which requests hashes in their repr.

        A login not cleared within the last few seconds goes out alone, so the
        polls of an account that start together send it once.
        """
        if self.https_only and urlparse(str(url)).scheme.lower() != "https":
            _LOGGER.warning(
                "Not sending the account to %s: the server moved it off https",
                without_userinfo(str(url)),
            )
            raise requests.exceptions.InvalidURL("refusing to leave https")
        auth = kwargs.get("auth")
        if isinstance(auth, requests.auth.HTTPBasicAuth):
            if isinstance(auth.username, str):
                auth.username = auth.username.encode()
            if isinstance(auth.password, str):
                auth.password = auth.password.encode()
        elif isinstance(auth, requests.auth.HTTPDigestAuth) and isinstance(
            auth.password, bytes
        ):
            auth.password = auth.password.decode()
        if auth is not None and not self._cleared():
            with self._login:
                if not self._cleared():
                    return self._send(method, url, *args, **kwargs)
        return self._send(method, url, *args, **kwargs)

    def _cleared(self) -> bool:
        return time.monotonic() - self._cleared_at < _LOGIN_CLEARED_FOR

    def _doubted(self) -> bool:
        return time.monotonic() - self._doubted_at < _REFUSED_AGAIN_AFTER

    def _send(self, method: str, url: Any, *args: Any, **kwargs: Any) -> Any:
        if self.refused:
            raise AuthorizationError(
                url=without_userinfo(str(url)), reason=HTTPStatus.UNAUTHORIZED.phrase
            )
        login = kwargs.get("auth") is not None
        if login and self._doubted():
            raise _doubt()
        try:
            if method.upper() in ("GET", "HEAD"):
                kwargs["headers"] = {
                    **(kwargs.get("headers") or {}),
                    "Accept-Encoding": "identity",
                }
                response = super().request(method, url, *args, **kwargs)
            else:
                response = self._follow(method, str(url), *args, **kwargs)
        except Exception:
            if login:
                self._cleared_at = time.monotonic()
            raise
        if response.status_code == HTTPStatus.TOO_MANY_REQUESTS:
            self.throttled = True
        if response.status_code in _NOT_SERVED or _is_a_page(response):
            self.no_caldav = True
        if method.upper() in ("PROPFIND", "REPORT") and _is_a_page(response):
            raise requests.exceptions.RequestException(
                "A web page came back instead of a CalDAV answer", response=response
            )
        if response.status_code in (401, 403):
            response.reason = HTTPStatus(response.status_code).phrase
        if login and response.status_code == HTTPStatus.UNAUTHORIZED:
            if self.trusted and self._doubted_at == -inf:
                self._doubted_at = time.monotonic()
            if self._doubted():
                raise _doubt()
            _LOGGER.debug("The server refused the login; holding the account back")
            self.refused = True
        elif login:
            self._cleared_at = time.monotonic()
            self._doubted_at = -inf
        return response

    def _follow(self, method: str, url: str, *args: Any, **kwargs: Any) -> Any:
        kwargs["allow_redirects"] = False
        response = super().request(method, url, *args, **kwargs)
        for _ in range(self.max_redirects):
            location = response.headers.get("Location")
            if response.status_code not in (301, 302, 307, 308) or not location:
                break
            # requests writes a host in punycode, as the server's answer does.
            asked = response.url or url
            target = urljoin(asked, location)
            if self.should_strip_auth(asked, target):
                break
            if response.status_code in (301, 308):
                self.moved_to = self.moved_to or target
            url = target
            response = super().request(method, url, *args, **kwargs)
        return response

    def rebuild_auth(self, prepared_request: Any, response: Any) -> None:
        """Strip what authenticates a request that has changed host."""
        super().rebuild_auth(prepared_request, response)
        if self.should_strip_auth(response.request.url, prepared_request.url):
            prepared_request.hooks["response"] = []


def _doubt() -> Exception:
    return requests.exceptions.RequestException(
        "The server refused a login that worked before; it is tried again later"
    )


def _is_a_page(response: Any) -> bool:
    """Return whether a proxy or login page answered in place of the server.

    RFC 4918 9.1 has a 207 as the answer, and caldav reads a page that parses
    as XML as a server without calendars.
    """
    return (
        response.status_code == HTTPStatus.OK
        and "html" in (response.headers.get("Content-Type") or "").lower()
        and b"multistatus" not in (response.content or b"")
    )


def build_client(
    url: str, username: str, password: str, kwargs: Mapping[str, Any]
) -> caldav.DAVClient:
    """Return a client for these details, locked to the host of its url."""
    client = caldav.DAVClient(url, username=username, password=password, **kwargs)
    client.session.close()
    # caldav never configures its session; multiplexing is optional to it too.
    try:
        session = HostLockedSession(multiplexed=True)
    except TypeError:
        session = HostLockedSession()
    session.https_only = urlparse(url).scheme.lower() == "https"
    client.session = session
    return client


def size_pool(client: caldav.DAVClient, calendars: int) -> None:
    """Keep a pooled connection for every calendar, its triggers and the color poll.

    They all read in the same second, and urllib3 warns about and drops each
    connection past the size of the pool.
    """
    adapter = DeadlineAdapter(pool_maxsize=max(calendars * 2 + 1, 32))
    for prefix in ("https://", "http://"):
        client.session.mount(prefix, adapter)
