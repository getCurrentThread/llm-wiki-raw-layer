# -*- coding: utf-8 -*-
"""The viewer's HTTP server on 127.0.0.1: who may ask (Handler), what the vaults hold right now (Site) and the routes
that read pages. The modules in FEATURES bring routes of their own.

The texts are private and the machine runs other programs and web pages, so an answer with data needs the token of this
start in a header (a page of another site can send no such header), a Host that is this server (a name rebound to
127.0.0.1 is not) and no foreign Origin. A request names no file: it names a vault, a page key or a source, each looked
up in what the server listed itself. Nothing is logged: a request line holds a page's name or a search.

The address of the app's window holds no token but a ticket: a browser's history and a command line keep addresses, and
/api/session gives the token for a ticket only once.

A route is `handler(site, query, body) -> (status, answer)`, query a dict of strings, body the JSON object of a PUT or
POST. It raises LookupError for a vault or page that is not there."""
import json
import os
import re
import secrets
import socket
import socketserver
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PureWindowsPath
from urllib.parse import parse_qsl

from lint_structural import CODE, FM

from rawlayer import collect
from rawlayer.capture.publicout import fault
from rawlayer.core.search import Fail

from . import edit, find, graph, ingest, messages, setup, sources, status, vault

FEATURES = (sources, edit, graph, status, ingest, messages, setup)
STATIC = Path(__file__).with_name("static")
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                               "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"}
MAX_BODY = 4 * 1024 * 1024
MAX_ROWS = 200          # of one search
SNIPPET = 160           # characters around a link to the page
TICKET = 120            # seconds a ticket is good for
LINK = re.compile(r"\[\[([^\[\]|#]+)(?:#[^\[\]|]*)?(?:\|((?:(?!\[\[)[^\]])*))?\]\]")       # lint's, with the alias


class Site:
    """The vaults below the folder `data`, each as its files are at the moment it is asked for."""

    def __init__(self, data):
        self.data = Path(data)
        self._vaults, self._indexes = {}, {}
        self._unread = set(self.names())    # those there at the start that warm() has yet to read
        self.asked = ""                 # the view the app's menu asked for; the next /api/vaults carries it, once
        self._loading = {name: threading.Lock() for name in vault.STATES}
        self._indexing = {name: threading.Lock() for name in vault.STATES}
        self.started, self.starting = {}, threading.Lock()      # vault -> the ingest.Started of this server

    def names(self):
        return [name for name in vault.STATES if collect.is_vault(self.data / name)]

    def warm(self):
        """Read the vaults, then index them. The first read after a start of the machine takes seconds."""
        for step in (self.vault, self.index):
            for name in self.names():
                try:
                    step(name)
                except Exception:  # noqa: BLE001 -- the request that needs it meets it again, and answers it
                    pass
                self._unread.discard(name)      # also in an error

    def state(self, name):
        """The row of /api/vaults. It waits for no read."""
        return {"name": name, "ready": name not in self._unread, "ingest": status.ingest(self.data, name)}

    def vault(self, name):
        """The Vault as its files are now, or LookupError."""
        if name not in vault.STATES:
            raise LookupError("no such vault")
        with self._loading[name]:
            got = self._vaults[name] = vault.load(name, self.data, self._vaults.get(name))
        return got

    def index(self, name):
        """The search Index of vault(name)."""
        now = self.vault(name)
        with self._indexing[name]:
            version, index, before = self._indexes.get(name, ("", None, None))
            if version != now.version:
                if before:
                    before.con.close()  # not `index`: a search in another thread may still be about to use it
                index, before = find.build(now), index
                self._indexes[name] = now.version, index, before
        return index

    def changed(self, name):
        """After a save: the next vault(name) reads every file again, whatever their sizes and times say."""
        with self._loading[name]:
            self._vaults.pop(name, None)

    def close(self):
        for _version, *indexes in self._indexes.values():
            for index in filter(None, indexes):
                index.con.close()


# ---------- the routes that read pages

def vaults(site, _query, _body):
    asked, site.asked = site.asked, ""
    return 200, {"vaults": [site.state(name) for name in site.names()], **({"open": asked} if asked else {})}


def tree(site, query, _body):
    v = site.vault(query.get("vault"))
    return 200, {"version": v.version, "pages": [
        {"key": p.key, "title": p.title, "type": p.type, "path": _path(v, p), "updated": p.updated, "locked": p.locked}
        for p in v.pages.values()]}


def page(site, query, _body):
    v = site.vault(query.get("vault"))
    p = v.pages.get(query.get("key"))
    if not p:
        raise LookupError("no such page")
    return 200, page_answer(site, v, p)


def page_answer(site, v, p):
    """What /api/page answers for the Page p of the Vault v."""
    related = [(name, vault.resolve(v, name)) for name in p.related]
    return {"key": p.key, "title": p.title, "type": p.type, "created": p.created, "updated": p.updated,
            "tags": p.tags, "path": _path(v, p), "text": p.text, "sha256": p.sha256, "locked": p.locked,
            "targets": p.targets, "broken": p.broken,
            "related": [_ref(v, key) if key else {"missing": name} for name, key in related],
            "sources": [_source(v, name) for name in p.sources],
            "inbound": [{**_ref(v, key), "snippet": _snippet(v, v.pages[key], p.key)} for key in v.inbound[p.key]],
            "outbound": [_ref(v, key) for key in p.links],
            "days": sources.days(v, p)}


def search(site, query, _body):
    limit = query.get("limit") or "20"
    if not re.fullmatch("[0-9]{1,4}", limit) or not 1 <= int(limit) <= MAX_ROWS:
        return 400, {"error": "query", "message": f"limit must be 1 to {MAX_ROWS}"}
    index = site.index(query.get("vault"))
    try:
        return 200, find.search(index, query.get("q", ""), query.get("type") or None, int(limit))
    except Fail as e:
        return 400, {"error": "query", "message": e.args[1]}


def _path(v, p):
    return p.path.relative_to(v.root / "wiki").as_posix()


def _ref(v, key):
    p = v.pages[key]
    return {"key": key, "title": p.title, "type": p.type}


def _source(v, name):
    """What a name in a page's `sources` is. It comes from the page's text, so one that leaves the source folder is not
    looked for: a \\\\server\\share in it would make Windows sign in there."""
    rel = PureWindowsPath(name)         # it knows either slash
    if not (rel.anchor or ".." in rel.parts):
        for root in vault.source_roots(v):
            if (root / rel).is_file():
                return {"name": name, "kind": "raw", "vault": root.parent.parent.name}
    key = vault.resolve(v, name)
    return {"name": name, "kind": "page", "key": key} if key else {"name": name, "kind": "missing"}


def _snippet(v, p, key):
    """The line of the Page p that links to `key`, cut around the link, as plain text."""
    body = CODE.sub("", FM.sub("", p.text))
    at = next(m for m in LINK.finditer(body) if p.targets.get(m[1]) == key)
    start, end = body.rfind("\n", 0, at.start()) + 1, body.find("\n", at.end())
    before, after = (_plain(v, p, s) for s in (body[start:at.start()], body[at.start():end if end >= 0 else None]))
    before = re.sub(r"^[\s>#*+-]*(\d+\. )?(\[[ xX]\] )?", "", before)
    room = SNIPPET // 3
    return ("…" + before[-room:] if len(before) > room else before) + \
        (after[:SNIPPET - room] + "…" if len(after) > SNIPPET - room else after).rstrip()


def _plain(v, p, text):
    """A piece of a body with its links as their aliases, or as the titles of their pages, and without ** and `."""
    def shown(m):
        return m[2] or (v.pages[p.targets[m[1]]].title if m[1] in p.targets else m[1])
    return re.sub(r"\*\*|`", "", LINK.sub(shown, text))


ROUTES = {("GET", "/api/vaults"): vaults, ("GET", "/api/tree"): tree, ("GET", "/api/page"): page,
          ("GET", "/api/search"): search}


# ---------- HTTP

class Refused(Exception):
    """A request that gets no answer from a route: (status, error)."""


class Handler(BaseHTTPRequestHandler):
    server_version, sys_version = "wikiview", ""
    default_request_version = "HTTP/1.0"    # a malformed request line is answered with headers on Python 3.12 too

    def do_GET(self):
        try:
            self._check_sender()
            path, _, query = self.path.partition("?")
            file = self.server.files.get(path)
            if self.command == "GET" and path == "/":
                self._send(200, TYPES[".html"], (STATIC / "index.html").read_bytes())
            elif self.command == "GET" and file:
                self._send(200, TYPES[file.suffix], file.read_bytes())
            else:
                self._json(*self._route(path, query))
        except Refused as e:
            self._json(e.args[0], {"error": e.args[1]})
            self._drain()

    do_PUT = do_POST = do_GET

    def _check_sender(self):
        hosts = self.server.hosts
        if self.headers.get_all("Host", []) not in [[host] for host in hosts]:
            raise Refused(403, "host")
        if any(origin not in [f"http://{host}" for host in hosts] for origin in self.headers.get_all("Origin", [])):
            raise Refused(403, "origin")

    def _route(self, path, query):
        """(status, answer) of an /api/ request."""
        if not path.startswith("/api/"):
            raise Refused(404, "not-found")
        if (self.command, path) == ("POST", "/api/session"):
            if not self.server.redeem(self._body().get("ticket")):
                raise Refused(403, "ticket")
            return 200, {"token": self.server.token}
        if not secrets.compare_digest(self.headers.get("X-Wiki-Token", "").encode(), self.server.token.encode()):
            raise Refused(403, "token")
        handler = self.server.routes.get((self.command, path))
        if not handler:
            raise Refused(404, "not-found")
        query = dict(parse_qsl(query, keep_blank_values=True))
        body = None if self.command == "GET" else self._body()
        try:
            return handler(self.server.site, query, body)
        except LookupError:
            return 404, {"error": "not-found"}
        except Exception as e:  # noqa: BLE001 -- its type and place; the message can hold a path or a text
            return 500, {"error": "internal", "message": fault(e)}

    def _body(self):
        if self.headers.get_content_type() != "application/json":
            raise Refused(415, "content-type")
        length = self.headers.get("Content-Length", "")
        if not re.fullmatch("[0-9]{1,18}", length):
            raise Refused(411, "length")
        if int(length) > MAX_BODY:
            raise Refused(413, "too-large")
        try:
            body = json.loads(self.rfile.read(int(length)))
        except (ValueError, RecursionError):
            body = None
        if not isinstance(body, dict):
            raise Refused(400, "json")
        return body

    def _json(self, status, answer):
        self._send(status, "application/json; charset=utf-8",
                   json.dumps(answer, ensure_ascii=False).encode("utf-8", "replace"))

    def _send(self, status, type, data):
        self.send_response(status)
        for name, value in {"Content-Type": type, "Content-Length": str(len(data)), **HEADERS}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def _drain(self):
        """Take in the rest of a refused request for a moment: closing on unread bytes resets the connection, and the
        browser then shows a network error in place of the answer."""
        self.connection.settimeout(1)
        try:
            self.connection.shutdown(socket.SHUT_WR)
            while self.connection.recv(1 << 20):
                pass
        except OSError:
            pass

    def send_error(self, code, message=None, explain=None):
        """The base class refuses here what is no HTTP request, or has another method."""
        self.close_connection = True
        self._json(int(code), {"error": "request"})

    def log_message(self, *_args):
        pass


class Server(ThreadingHTTPServer):
    """Bound to the port when made (OSError: it is taken); serve_forever() reads the vaults and answers meanwhile."""
    # on Windows it would share a port another viewer listens on; elsewhere it takes one whose viewer has just ended
    allow_reuse_address = os.name != "nt"
    request_queue_size = 128            # of 5, the sixth connection of a browser is refused while the vaults are read

    def __init__(self, data, port):
        self.site, self.token = Site(data), secrets.token_urlsafe(32)       # first: a refused port calls server_close
        self._tickets, self._ticketing = {}, threading.Lock()               # {ticket: when it ends}
        super().__init__(("127.0.0.1", port), Handler)
        self.hosts = [f"{name}:{self.server_port}" for name in ("127.0.0.1", "localhost")]
        self.url = f"http://{self.hosts[0]}/#t={self.token}"
        self.files = {"/static/" + f.relative_to(STATIC).as_posix(): f for f in STATIC.rglob("*") if f.suffix in TYPES}
        self.routes = dict(ROUTES)
        for feature in FEATURES:
            self.routes |= feature.ROUTES
        self.reader = threading.Thread(target=self.site.warm, daemon=True)

    def ticket(self):
        """A new ticket, for the address http://<host>/#k=<ticket>."""
        new = secrets.token_urlsafe(32)
        with self._ticketing:
            self._tickets[new] = time.monotonic() + TICKET
        return new

    def redeem(self, ticket):
        """Whether `ticket`, whatever a request sent, is one that was not used and is not too old. It is used now."""
        given, now = str(ticket).encode("utf-8", "replace"), time.monotonic()
        with self._ticketing:
            good = [t for t, end in self._tickets.items() if secrets.compare_digest(t.encode(), given) and now < end]
            self._tickets = {t: end for t, end in self._tickets.items() if t not in good and now < end}
        return bool(good)

    def server_bind(self):
        # HTTPServer's looks up the machine's name in DNS, which can take seconds, for a variable nothing here reads
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address

    def serve_forever(self, poll_interval=0.5):
        self.reader.start()
        super().serve_forever(poll_interval)

    def server_close(self):
        super().server_close()
        self.site.close()

    def handle_error(self, request, client_address):
        """A browser that hung up. What a route raises is answered; this would print the request's traceback."""
