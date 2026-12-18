"""Radicale behind a proxy that answers like servers Radicale can't imitate.

Run in a container in the test's network as `python3 -u proxies.py MODE...`:

- baikal: Baikal on port 80 sits behind it instead of Radicale.
- down: a path below one listed in /down gets 503, as from a server that is down.
- shard: the calendar home is named on shard.example.com, as on iCloud.
- refuse-uid: a search by uid gets 412, as on iCloud.
- trickle: the delegation lookup is answered a space at a time, for good.
- trickle-length: the same with a length that is never reached instead of chunks.
- unnamed: a calendar Radicale names after its path has no name.

Every request is logged as `REQ <host> <method> <path> <kind> <status>`.
"""

import http.client
import http.server
from pathlib import Path
import re
import sys
import time

MODES = set(sys.argv[1:])
SHARD = b"http://shard.example.com:5232"
HOME = re.compile(rb"(calendar-home-set[^>]*>\s*<[^>]*href[^>]*>)(/)")
UID_FILTER = re.compile(rb"prop-filter[^>]*name=[\"']UID[\"']")
PATH_NAME = re.compile(rb"<((?:[\w-]+:)?)displayname>[^<]*/[^<]*</\1displayname>")
UPSTREAM = 80 if "baikal" in MODES else 5232
DOWN = Path("/down")


class Proxy(http.server.BaseHTTPRequestHandler):
    """Forward each request to Radicale, changed as the modes say."""

    protocol_version = "HTTP/1.1"

    def reply(self, status: int, reason: str, data: bytes = b"", headers=()) -> None:
        """Send an answer with its length."""
        self.send_response(status, reason)
        for key, value in headers:
            if key.lower() not in ("content-length", "transfer-encoding", "connection"):
                self.send_header(key, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log(self, body: bytes, status: int, kind: str = "-") -> None:
        """Print one line for the request."""
        if self.command == "REPORT":
            if b"calendar-multiget" in body:
                kind = "multiget"
            elif b"sync-collection" in body:
                kind = "sync"
            elif UID_FILTER.search(body):
                kind = "uid"
            elif b"time-range" in body:
                kind = "range"
            else:
                kind = "everything"
        host = (self.headers.get("Host") or "").split(":")[0]
        print("REQ", host, self.command, self.path, kind, status, flush=True)

    def trickle(self, length: bool) -> None:
        """Answer with a space every two seconds until the client gives up."""
        self.wfile.write(
            b"HTTP/1.1 207 Multi-Status\r\nContent-Type: application/xml\r\n"
            + (b"Content-Length: 100000" if length else b"Transfer-Encoding: chunked")
            + b"\r\n\r\n"
        )
        try:
            while True:
                self.wfile.write(b" " if length else b"1\r\n \r\n")
                self.wfile.flush()
                time.sleep(2)
        except OSError:
            pass
        self.close_connection = True

    def forward(self) -> None:
        """Pass the request on, or answer it as the modes say."""
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if (
            "down" in MODES
            and DOWN.exists()
            and any(self.path.startswith(path) for path in DOWN.read_text().split())
        ):
            self.reply(503, "Service Unavailable")
            self.log(body, 503)
            return
        trickling = MODES & {"trickle", "trickle-length"}
        if trickling and b"calendar-proxy-read-for" in body:
            self.log(body, 207, "trickled")
            self.trickle("trickle-length" in trickling)
            return
        if (
            "refuse-uid" in MODES
            and self.command == "REPORT"
            and UID_FILTER.search(body)
        ):
            self.reply(412, "Precondition Failed")
            self.log(body, 412)
            return
        headers = {
            key: value
            for key, value in self.headers.items()
            if key.lower() not in ("host", "accept-encoding")
        }
        upstream = http.client.HTTPConnection("dav.example.com", UPSTREAM)
        upstream.request(self.command, self.path, body, headers)
        answer = upstream.getresponse()
        data = answer.read()
        if "shard" in MODES:
            data = HOME.sub(rb"\1" + SHARD + rb"\2", data)
        if "unnamed" in MODES:
            data = PATH_NAME.sub(rb"<\1displayname/>", data)
        self.reply(answer.status, answer.reason, data, answer.getheaders())
        self.log(body, answer.status)

    def log_message(self, *args) -> None:
        """Keep the default access log out."""

    do_GET = do_PUT = do_DELETE = do_OPTIONS = do_PROPFIND = do_REPORT = forward
    do_MKCALENDAR = do_PROPPATCH = do_POST = do_MKCOL = do_MOVE = forward


if __name__ == "__main__":
    http.server.ThreadingHTTPServer(("0.0.0.0", 5232), Proxy).serve_forever()
