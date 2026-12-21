"""The network side of multiplayer: which address other devices can use, and the separate server they talk to.

The administrative server (``app.py``, ``routes.py``) stays on the loopback interface and is never offered to the network. Hosting a match opens a *second* listener, with
its own router, on one chosen address of this computer; it closes with the last room. Its boundary:

* **Reach.** It binds that one address, never "all interfaces", and drops connections from outside private networks. Serving the public internet needs an explicit setting
  *and* a TLS certificate: without TLS, what players send can be read by others on the same network.
* **What exists there.** The joining page, its scripts, the shared stylesheet and artwork, the board models and the table API below. No other route, file or setting.
* **Who is asking.** An HttpOnly, SameSite=Strict cookie set when somebody asks to join; seat and rights are looked up from it on every request (``multiplayer.py``).
* **Which page is asking.** The ``Host`` header must be this address; changes also need the marker header and a matching ``Origin`` (cross-site requests and DNS rebinding).
* **How much.** Limits per address on requests and connections, small bodies, idle connections closed, error details kept on the host.
"""
from __future__ import annotations

import http.client
import http.cookies
import ipaddress
import os
import re
import secrets
import socket
import ssl
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable
from urllib.parse import urlsplit

from ..tools.errors import AppError, BadRequest, Conflict, NotFound, StartupError
from ..tools.server import Identity, LocalServer, Request, Response, Router, ServerOptions, ok
from ..tools.server.http import Handler
from . import __version__
from .multiplayer import CONTRACT, Hub, NotJoined, TooManyAttempts

if TYPE_CHECKING:                                                    # pragma: no cover
    from .app import ChronosApp

COOKIE = "chronos_seat"
PRIVATE = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "100.64.0.0/10"))
VIRTUAL = re.compile(r"vethernet|virtual|vmware|vbox|hyper-v|wsl|docker|^br-|^veth|virbr|loopback|tap|tun|bluetooth", re.IGNORECASE)
WIRELESS = re.compile(r"wi-?fi|wlan|wireless|^wl", re.IGNORECASE)
CLIENT_FILE = re.compile(r"^(?:js/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.js|[a-z0-9_-]+\.css)$")
JOIN_PAGE = "join.html"
MAX_BODY = 16 * 1024
REQUESTS_PER_S, REQUEST_BURST = 60.0, 300.0
CONNECTIONS_PER_ADDRESS = 24


# ---------------------------------------------------------------------------------------------------------------------- this computer's addresses
def on_private_network(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(ip in net for net in PRIVATE)


def _interfaces() -> list[tuple[str, str]]:
    """``(interface name, IPv4 address)`` of every interface that is up."""
    try:
        import psutil
    except ImportError:                                              # the names are a comfort, not a need
        try:
            return [("", a) for a in socket.gethostbyname_ex(socket.gethostname())[2]]
        except OSError:
            return []
    up = {name for name, stat in psutil.net_if_stats().items() if stat.isup}
    return [(name, a.address) for name, rows in psutil.net_if_addrs().items() if name in up for a in rows if a.family == socket.AF_INET]


def _default_address() -> str | None:
    """The address this computer uses to reach other networks. Connecting a UDP socket only asks the routing table; nothing is sent."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))
            return str(probe.getsockname()[0])
        except OSError:
            return None


def lan_addresses(*, public: bool = False) -> list[dict[str, Any]]:
    """The addresses other devices could use, the likeliest first. Loopback is never one of them."""
    default = _default_address()
    out = []
    seen: set[str] = set()
    for name, address in _interfaces():
        ip = ipaddress.ip_address(address)
        if ip.is_loopback or ip.is_unspecified or address in seen or not (public or on_private_network(address)):
            continue
        seen.add(address)
        kind = "virtual" if VIRTUAL.search(name) else "wireless" if WIRELESS.search(name) else "wired"
        out.append({"address": address, "interface": name, "kind": kind, "default": address == default, "linkLocal": ip.is_link_local})
    return sorted(out, key=lambda a: (a["linkLocal"], not a["default"], a["kind"] == "virtual", a["address"]))


# ---------------------------------------------------------------------------------------------------------------------- the server
class TableHandler(Handler):
    server: "TableServer"
    timeout = 30                                                     # seconds a connection may stay silent (waiting for news does not count: the server is the one writing)

    def _handle(self) -> None:
        peer = str(self.client_address[0])
        del self.headers["X-Chronos-Peer"]                           # whatever a client claims; handlers read the real address from here
        self.headers["X-Chronos-Peer"] = peer
        if not self.server.allow(peer):
            self.close_connection = True
            self._body_started, self._body_pending = False, False
            return self._send(self._error(TooManyAttempts("Too many requests. Wait a moment.")))
        parts = urlsplit(self.path)
        if parts.path == "/":
            self.path = "/"                                          # this server has no token exchange: a query on the page address means nothing
        super()._handle()

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = _handle

    def _authorised(self) -> bool:
        return True                                                  # the page itself is public; every table route looks up the session cookie

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        return origin is None or origin.lower() in {f"{self.server.scheme}://{host}" for host in self.server.allowed_hosts}

    @staticmethod
    def _error(exc: AppError) -> Response:
        if exc.status >= 500 and not isinstance(exc, StartupError) and exc.code != "dependency_missing":
            exc = AppError("The host's computer had a problem with that. Try again; if it stays, tell the host.")
        return Handler._error(exc)

    def _static(self, path: str) -> Response:
        rel = JOIN_PAGE if path == "/" else path.lstrip("/")
        if rel != JOIN_PAGE and not CLIENT_FILE.match(rel):
            raise NotFound("Not found")
        return self._file(self.server.client_dir, rel, "no-cache")


class TableServer(LocalServer):
    allow_reuse_address = os.name == "posix"                         # on Windows it would let another program take the port
    request_queue_size = 64

    def __init__(self, hub: Hub, options: ServerOptions, *, names: tuple[str, ...] = (), tls: ssl.SSLContext | None = None, public: bool = False, max_connections: int = 96) -> None:
        super().__init__(hub, Identity("chronos", "Chronos"), table, options)
        self.RequestHandlerClass = TableHandler
        self.tls, self.public, self.max_connections = tls, public and tls is not None, max_connections
        self.scheme = "https" if tls else "http"
        self.allowed_hosts = {f"{name.lower()}:{self.port}" for name in (options.host, *names) if name}
        if self.port == (443 if tls else 80):
            self.allowed_hosts |= {name.lower() for name in (options.host, *names) if name}
        self.guard = threading.Lock()
        self.connections: dict[str, int] = {}
        self.buckets: dict[str, tuple[float, float]] = {}
        self.visitors: set[str] = set()                              # other devices that have reached this server (shown to the host as proof that the network works)

    def add_name(self, name: str) -> None:
        self.allowed_hosts = {*self.allowed_hosts, f"{name.lower()}:{self.port}"}

    def allow(self, peer: str) -> bool:
        """A token bucket per address."""
        now = time.monotonic()
        with self.guard:
            if len(self.buckets) > 1024:
                self.buckets = {a: b for a, b in self.buckets.items() if now - b[1] < 60}
            left, at = self.buckets.get(peer, (REQUEST_BURST, now))
            left = min(REQUEST_BURST, left + (now - at) * REQUESTS_PER_S)
            self.buckets[peer] = (max(0.0, left - 1.0), now)
            return left >= 1.0

    def verify_request(self, request: Any, client_address: Any) -> bool:
        peer = str(client_address[0])
        if not (self.public or on_private_network(peer) or peer == self.options.host):
            return False
        with self.guard:
            if sum(self.connections.values()) >= self.max_connections or self.connections.get(peer, 0) >= CONNECTIONS_PER_ADDRESS:
                return False
            self.connections[peer] = self.connections.get(peer, 0) + 1
            first = peer != self.options.host and peer not in self.visitors and len(self.visitors) < 256
            if first:
                self.visitors.add(peer)
        if first:
            self.app.network_changed()
        return True

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            peer = str(client_address[0])
            with self.guard:
                left = self.connections.get(peer, 1) - 1
                if left > 0:
                    self.connections[peer] = left
                else:
                    self.connections.pop(peer, None)

    def get_request(self) -> Any:
        sock, address = super().get_request()
        if self.tls is not None:                                     # the handshake happens on the connection's own thread, under its time limit
            sock.settimeout(TableHandler.timeout)
            sock = self.tls.wrap_socket(sock, server_side=True, do_handshake_on_connect=False)
        return sock, address

    def handle_error(self, request: Any, client_address: Any) -> None:
        if isinstance(sys.exc_info()[1], (ssl.SSLError, TimeoutError, OSError)):
            return                                                   # a device that went away, or did not speak TLS
        super().handle_error(request, client_address)


@dataclass(frozen=True)
class NetworkSettings:
    """The network part of the ``multiplayer`` section of ``config.yaml``."""

    port: int = 8790
    hostname: str = ""
    tls_certificate: str = ""
    tls_key: str = ""
    allow_public: bool = False
    max_connections: int = 96


class Network:
    """Opens the table server when the host starts a room and closes it after the last one."""

    def __init__(self, app: "ChronosApp", client_dir: Path, tools_web_dir: Path, asset_dirs: tuple[Path, ...], settings: NetworkSettings | None = None, *,
                 addresses: Callable[[], list[dict[str, Any]]] | None = None) -> None:
        self.app, self.client_dir, self.tools_web_dir, self.asset_dirs = app, client_dir, tools_web_dir, asset_dirs
        self.settings = settings or NetworkSettings()
        self.addresses = addresses or (lambda: lan_addresses(public=self.settings.allow_public and bool(self.settings.tls_certificate)))
        self.server: TableServer | None = None
        self.lock = threading.RLock()
        self.closing: threading.Timer | None = None
        self.local_name: str | None = None
        self.answers: bool | None = None

    def open(self, address: str | None = None, port: int | None = None, *, keep: bool = False) -> None:
        with self.lock:
            if self.closing is not None:
                self.closing.cancel()
                self.closing = None
            if self.server is not None:
                if address is None or address == self.server.options.host:
                    return
                if keep:
                    raise Conflict("Other rooms are open on the current address. Close them before changing it.")
                self.close()
            found = self.addresses()
            chosen = next((a for a in found if address is None or a["address"] == address), None)
            if chosen is None:
                raise BadRequest("That is not one of this computer's network addresses." if found else "This computer has no local network connection other devices could use.",
                                 hint="Connect to the same Wi-Fi or cable network as the players, then try again.", details={"addresses": [a["address"] for a in found]})
            wanted = self.settings.port if port is None else port
            try:
                self.server = self._listen(chosen["address"], wanted)
            except OSError:
                try:
                    self.server = self._listen(chosen["address"], 0)
                except OSError as exc:
                    raise StartupError(f"Chronos could not listen on {chosen['address']}.", hint="Another program or the firewall refused it. Choose another network address.") from exc
            server = self.server
            self.local_name, self.answers = None, None
            threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, name="chronos-table", daemon=True).start()
            threading.Thread(target=self._look_around, args=(server,), name="chronos-table-check", daemon=True).start()

    def _listen(self, address: str, port: int) -> TableServer:
        s = self.settings
        tls = None
        if s.tls_certificate or s.tls_key:
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.minimum_version = ssl.TLSVersion.TLSv1_2
            try:
                tls.load_cert_chain(s.tls_certificate, s.tls_key or None)
            except (OSError, ssl.SSLError) as exc:
                raise StartupError("The TLS certificate or key set for multiplayer cannot be read.", hint="Check tls_certificate and tls_key in configs/config.yaml.") from exc
        options = ServerOptions(token=secrets.token_urlsafe(32), client_dir=self.client_dir, host=address, port=port, tools_web_dir=self.tools_web_dir, asset_dirs=self.asset_dirs,
                                max_body_bytes=MAX_BODY)
        return TableServer(self.app.hub, options, names=(s.hostname,), tls=tls, public=s.allow_public, max_connections=s.max_connections)

    def _look_around(self, server: TableServer) -> None:
        """After opening: does the address answer, and does this computer's name lead to it?"""
        address = server.options.host
        answers = False
        try:
            if server.tls is None:
                conn: http.client.HTTPConnection = http.client.HTTPConnection(address, server.port, timeout=4)
            else:
                conn = http.client.HTTPSConnection(address, server.port, timeout=4, context=ssl._create_unverified_context())      # its own certificate, on its own address
            conn.request("GET", "/api/table/hello")
            answers = conn.getresponse().status == 200
            conn.close()
        except (OSError, http.client.HTTPException):
            pass
        name = re.sub(r"[^A-Za-z0-9-]", "", socket.gethostname().split(".")[0])
        local = None
        if name:
            try:
                if address in {row[4][0] for row in socket.getaddrinfo(f"{name}.local", server.port, socket.AF_INET)}:
                    local = f"{name.lower()}.local"
            except OSError:
                pass
        with self.lock:
            if self.server is server:
                self.answers = answers
                if local:
                    server.add_name(local)
                    self.local_name = local
        self.app.hub.network_changed()

    def view(self) -> dict[str, Any]:
        """What the host is shown about the network. ``url`` is ``None`` while nothing is hosted."""
        with self.lock:
            server, found = self.server, self.addresses()
            base: dict[str, Any] = {"addresses": found, "open": server is not None, "url": None}
            if server is None:
                return base
            host = self.settings.hostname if server.tls is not None and self.settings.hostname else server.options.host
            return {**base, "url": f"{server.scheme}://{host}:{server.port}/", "address": server.options.host, "port": server.port, "encrypted": server.tls is not None,
                    "localUrl": f"{server.scheme}://{self.local_name}:{server.port}/" if self.local_name else None, "answers": self.answers, "visitors": len(server.visitors),
                    "stillThere": any(a["address"] == server.options.host for a in found)}

    def close_soon(self) -> None:
        """Close after a moment, so everybody still waiting for news hears that the room has ended."""
        with self.lock:
            if self.server is not None and self.closing is None:
                self.closing = threading.Timer(2.0, self._close_if_idle)
                self.closing.daemon = True
                self.closing.start()

    def _close_if_idle(self) -> None:
        with self.app.hub.cond, self.lock:
            self.closing = None
            idle = not self.app.hub.rooms
        if idle:
            self.close()

    def close(self) -> None:
        with self.lock:
            server, self.server = self.server, None
            if self.closing is not None:
                self.closing.cancel()
                self.closing = None
        if server is not None:
            server.shutdown()
            server.server_close()


# ---------------------------------------------------------------------------------------------------------------------- the table API (all a remote device can call)
table = Router()


def _key(req: Request) -> str | None:
    jar = http.cookies.SimpleCookie()
    try:
        jar.load(req.headers.get("cookie", ""))
    except http.cookies.CookieError:
        return None
    morsel = jar.get(COOKIE)
    return morsel.value if morsel is not None else None


def _cookie(hub: Hub, value: str, seconds: int) -> str:
    server = hub.network.server if hub.network is not None else None
    secure = "; Secure" if server is not None and server.tls is not None else ""
    return f"{COOKIE}={value}; Path=/; HttpOnly; SameSite=Strict; Max-Age={seconds}{secure}"


@table.route("GET", "/api/table/hello")
def hello(hub: Hub, req: Request) -> Any:
    """What the joining page needs before anybody has joined, and whether this browser already has a place."""
    joined = False
    try:
        hub.session(_key(req))
        joined = True
    except NotJoined:
        pass
    return {"contract": CONTRACT, "app": {"name": "Chronos", "version": __version__}, "joined": joined, "boot": hub.app.public_boot() if joined else None}


@table.route("POST", "/api/table/join")
def join(hub: Hub, req: Request) -> Response:
    person, key = hub.join(req.headers["x-chronos-peer"], req.json(), _key(req))
    response = ok({"status": person.status, "name": person.name, "boot": hub.app.public_boot()})
    response.cookies.append(_cookie(hub, key, hub.limits.session_hours * 3600))
    return response


@table.route("GET", "/api/table/sync")
def sync(hub: Hub, req: Request) -> Any:
    return hub.sync(_key(req), req.int_query("after", 0, 0, 2**53), req.int_query("turns", 0, 0, 100000), req.int_query("wait", 0, 0, 10), req.str_query("match", max_len=32))


@table.route("GET", "/api/table/formations")
def formations(hub: Hub, req: Request) -> Any:
    with hub.cond:
        room, person = hub.session(_key(req))
        if room.match is None or person.seat is None:
            raise Conflict("You have no army to arrange right now.")
        rules, seat = room.match.rules, person.seat
    return {**hub.app.formation_options(rules, seat), "saved": []}   # custom formations stay on the player's own device


@table.route("POST", "/api/table/ready")
def ready(hub: Hub, req: Request) -> Any:
    return hub.ready(_key(req), req.json())


@table.route("POST", "/api/table/deployment")
def deployment(hub: Hub, req: Request) -> Any:
    return hub.deploy(_key(req), req.json())


@table.route("POST", "/api/table/plan")
def plan(hub: Hub, req: Request) -> Any:
    return hub.plan(_key(req), req.json())


@table.route("POST", "/api/table/choice")
def choice(hub: Hub, req: Request) -> Any:
    return hub.choose(_key(req), req.json())


@table.route("POST", "/api/table/resign")
def resign(hub: Hub, req: Request) -> Any:
    return hub.resign(_key(req), req.json())


@table.route("POST", "/api/table/played")
def played(hub: Hub, req: Request) -> Any:
    return hub.played(_key(req), req.json())


@table.route("POST", "/api/table/advice")
def advice(hub: Hub, req: Request) -> Any:
    return hub.advice(_key(req), req.json())


@table.route("POST", "/api/table/leave")
def leave(hub: Hub, req: Request) -> Response:
    hub.leave(_key(req))
    response = ok({"left": True})
    response.cookies.append(_cookie(hub, "", 0))
    return response


def _models() -> None:
    """The board and piece models of the 3D view: the same handlers the local server has, and nothing else of it."""
    from .routes import model_board, model_pieces
    table.add("GET", "/api/models/{style}/board/{size}", lambda hub, req: model_board(hub.app, req))
    table.add("GET", "/api/models/{style}/pieces", lambda hub, req: model_pieces(hub.app, req))


_models()
