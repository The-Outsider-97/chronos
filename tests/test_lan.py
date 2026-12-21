"""The network side of multiplayer over real connections: what another device can reach, and what it is refused (``lan.py`` and the host's routes)."""
from __future__ import annotations

import http.client
import json
import socket
import ssl
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from applications.chronos import lan
from applications.chronos.app import ChronosApp, build_server
from applications.chronos.bridge import SlaiBridge
from applications.chronos.tests.test_multiplayer import settings

TOKEN = "chronos-lan-test-token"
HERE = [{"address": "127.0.0.1", "interface": "test", "kind": "wired", "default": True, "linkLocal": False}]
MARK = {"X-SLAI-Chronos": "1", "Content-Type": "application/json"}


class Device:
    """One browser: its own cookie jar."""

    def __init__(self, port: int) -> None:
        self.port, self.cookie, self.count = port, "", 0

    def ask(self, method: str, path: str, body: Any = None, headers: dict[str, str | None] | None = None, raw: bytes | None = None) -> tuple[int, Any, dict[str, str]]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            send = {**(MARK if method != "GET" else {}), **({"Cookie": self.cookie} if self.cookie else {}), **(headers or {})}
            send = {k: v for k, v in send.items() if v is not None}
            conn.request(method, path, raw if raw is not None else None if body is None else json.dumps(body), send)
            answer = conn.getresponse()
            data = answer.read()
            found = {k.lower(): v for k, v in answer.getheaders()}
            if "set-cookie" in found:
                self.cookie = found["set-cookie"].split(";")[0]
            try:
                return answer.status, json.loads(data), found
            except ValueError:
                return answer.status, data, found
        finally:
            conn.close()

    def cmd(self, path: str, **body: Any) -> tuple[int, Any]:
        self.count += 1
        status, data, _ = self.ask("POST", f"/api/table/{path}", {"command": f"device-{id(self)}-{self.count:04d}", **body})
        return status, data

    def sync(self, **query: Any) -> dict[str, Any]:
        status, data, _ = self.ask("GET", "/api/table/sync?" + "&".join(f"{k}={v}" for k, v in query.items()))
        assert status == 200, data
        return data["data"]


class Lan(unittest.TestCase):
    multiplayer: dict[str, Any] = {}

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        folder = Path(self.tmp.name)
        self.client_dir = folder / "client"
        (self.client_dir / "js" / "chronos").mkdir(parents=True)
        for name, text in {"index.html": "ADMIN PAGE", "join.html": "<title>JOIN PAGE</title>", "chronos.css": "a{}", "build.json": "{}", "js/chronos/join.js": "1", "js/chronos/x.map": "{}"}.items():
            (self.client_dir / name).write_text(text, encoding="utf-8")
        self.server, self.app = build_server(settings(folder / "data", port=0, **self.multiplayer), TOKEN, root=None, client_dir=self.client_dir, bridge=SlaiBridge(enabled=()), start_agents=False, addresses=lambda: HERE)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(self.stop)
        self.host = Device(self.server.port)
        status, _, _ = self.host.ask("GET", f"/?token={TOKEN}")
        self.assertIn(status, (200, 302, 303))

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.app.close()

    def open(self, **config: Any) -> dict[str, Any]:
        status, data, _ = self.host.ask("POST", "/api/rooms", config)
        self.assertEqual(status, 200, data)
        return data["data"]

    def device(self) -> Device:
        return Device(self.app.hub.network.server.port)

    def admit(self, room: dict[str, Any], name: str, seat: int | None) -> Device:
        d = self.device()
        status, data, _ = d.ask("POST", "/api/table/join", {"pin": room["room"]["pin"], "name": name, "role": "player" if seat is not None else "spectator"})
        self.assertEqual(status, 200, data)
        who = d.sync()["you"]["id"]
        action = {"action": "spectate"} if seat is None else {"action": "seat", "seat": seat}
        status, data, _ = self.host.ask("POST", f"/api/rooms/{room['admin']['id']}/people/{who}", action)
        self.assertEqual(status, 200, data)
        return d

    def started(self, **config: Any) -> tuple[dict[str, Any], Device, Device]:
        room = self.open(**config)
        a, b = self.admit(room, "Ada", 0), self.admit(room, "Bo", 1)
        for d in (a, b):
            self.assertEqual(d.cmd("ready", ready=True)[0], 200)
        status, data, _ = self.host.ask("POST", f"/api/rooms/{room['admin']['id']}/action", {"action": "start"})
        self.assertEqual(status, 200, data)
        return room, a, b


class Boundary(Lan):
    def test_nothing_listens_until_a_room_is_open_and_nothing_after(self) -> None:
        self.assertIsNone(self.app.hub.network.server)
        room = self.open()
        port = self.app.hub.network.server.port
        self.assertEqual(self.device().ask("GET", "/api/table/hello")[0], 200)
        self.host.ask("DELETE", f"/api/rooms/{room['admin']['id']}")
        end = time.time() + 6
        refused = False
        while not refused and time.time() < end:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
                time.sleep(0.05)
            except OSError:
                refused = True
        self.assertTrue(refused, "the port is closed again after the last room")

    def test_the_administration_does_not_exist_on_the_network(self) -> None:
        room = self.open()
        d = self.device()
        for method, path in [("GET", "/api/bootstrap"), ("GET", "/api/rooms"), ("GET", f"/api/rooms/{room['admin']['id']}"), ("POST", f"/api/rooms/{room['admin']['id']}/action"), ("GET", "/api/matches"),
                             ("POST", "/api/matches"), ("GET", "/api/matches/current"), ("GET", "/api/slai"), ("GET", "/api/prefs"), ("PUT", "/api/prefs"), ("GET", "/api/backups"), ("GET", "/api/opponents"),
                             ("GET", "/api/models"), ("GET", "/api/health"), ("POST", "/api/shutdown"), ("PUT", "/api/learning")]:
            status, data, _ = d.ask(method, path, {} if method != "GET" else None)
            self.assertEqual(status, 404, f"{method} {path}: {data}")

    def test_the_administrators_token_and_cookie_open_nothing(self) -> None:
        self.open()
        d = self.device()
        status, body, headers = d.ask("GET", f"/?token={TOKEN}")
        self.assertEqual(status, 200)
        self.assertIn(b"JOIN PAGE", body)
        self.assertNotIn("set-cookie", headers)
        d.cookie = self.host.cookie
        self.assertEqual(d.ask("GET", "/api/table/sync")[0], 401)

    def test_only_the_client_is_served(self) -> None:
        self.open()
        d = self.device()
        for path in ("/", "/js/chronos/join.js", "/chronos.css", "/tools/slai-ui.css", "/assets/logo.svg"):
            self.assertEqual(d.ask("GET", path)[0], 200, path)
        for path in ("/index.html", "/build.json", "/js/chronos/x.map", "/js/../build.json", "/js/%2e%2e/build.json", "/..%2f..%2fconfigs/config.yaml", "/data/chronos.sqlite3", "/js/chronos",
                     "/assets/../app.py", "/assets/%2e%2e/app.py", "/tools/../server/http.py", "/js/chronos/join.js%00.map", "//etc/passwd"):
            status, body, _ = d.ask("GET", path)
            self.assertIn(status, (400, 403, 404), f"{path}: {body!r}")

    def test_the_page_forbids_framing_and_foreign_scripts(self) -> None:
        self.open()
        headers = self.device().ask("GET", "/")[2]
        self.assertIn("script-src 'self'", headers["content-security-policy"])
        self.assertIn("frame-ancestors 'none'", headers["content-security-policy"])
        self.assertEqual(headers["x-content-type-options"], "nosniff")

    def test_another_host_name_or_origin_is_refused(self) -> None:
        room = self.open()
        d = self.device()
        body = {"pin": room["room"]["pin"], "name": "Eve"}
        self.assertIn(d.ask("GET", "/api/table/hello", headers={"Host": "evil.example"})[0], (400, 401, 403, 421))
        self.assertIn(d.ask("POST", "/api/table/join", body, {"Origin": "http://evil.example"})[0], (401, 403))
        self.assertIn(d.ask("POST", "/api/table/join", body, {"Origin": "null"})[0], (401, 403))
        self.assertIn(d.ask("POST", "/api/table/join", raw=json.dumps(body).encode(), headers={"X-SLAI-Chronos": None})[0], (401, 403))
        self.assertEqual(d.ask("POST", "/api/table/join", body, {"Origin": f"http://127.0.0.1:{d.port}"})[0], 200)

    def test_large_and_malformed_bodies_are_refused(self) -> None:
        self.open()
        d = self.device()
        self.assertEqual(d.ask("POST", "/api/table/join", {"pin": "A" * 20000, "name": "x"})[0], 413)
        for raw in (b"{", b"[]", b"\xff\xfe", b"null"):
            self.assertEqual(d.ask("POST", "/api/table/join", raw=raw)[0], 400, raw)

    def test_a_room_needs_an_address_of_this_computer(self) -> None:
        status, data, _ = self.host.ask("POST", "/api/rooms", {"address": "10.9.8.7"})
        self.assertEqual(status, 400, data)
        self.assertIsNone(self.app.hub.network.server)
        self.assertEqual(self.app.hub.rooms, {})

    def test_loopback_is_never_offered(self) -> None:
        self.assertFalse(any(a["address"].startswith("127.") for a in lan.lan_addresses()))
        self.assertFalse(lan.on_private_network("127.0.0.1") or lan.on_private_network("8.8.8.8") or lan.on_private_network("x"))
        self.assertTrue(all(lan.on_private_network(a) for a in ("10.0.0.2", "172.16.4.4", "192.168.1.5", "169.254.1.1")))

    def test_connections_from_outside_private_networks_are_dropped(self) -> None:
        self.open()
        server = self.app.hub.network.server
        self.assertFalse(server.verify_request(None, ("8.8.8.8", 4000)))
        self.assertTrue(server.verify_request(None, ("192.168.1.9", 4000)))
        self.assertEqual(server.visitors, {"192.168.1.9"})

    def test_one_address_cannot_take_every_connection(self) -> None:
        self.open()
        server = self.app.hub.network.server
        held = [server.verify_request(None, ("192.168.1.9", n)) for n in range(lan.CONNECTIONS_PER_ADDRESS + 3)]
        self.assertEqual(sum(held), lan.CONNECTIONS_PER_ADDRESS)
        self.assertTrue(server.verify_request(None, ("192.168.1.10", 1)))

    def test_a_flood_is_slowed_down(self) -> None:
        self.open()
        server = self.app.hub.network.server
        server.buckets["127.0.0.1"] = (2.0, time.monotonic())
        seen = [self.device().ask("GET", "/api/table/hello")[0] for _ in range(4)]
        self.assertEqual(seen[0], 200)
        server.buckets["127.0.0.1"] = (0.0, time.monotonic() + 100)
        status, data, _ = self.device().ask("GET", "/api/table/hello")
        self.assertEqual((status, data["error"]["code"]), (429, "too_many_attempts"))

    def test_a_failure_inside_does_not_describe_the_host(self) -> None:
        room = self.open()
        d = self.admit(room, "Ada", 0)
        self.app.hub.sync = lambda *a, **k: (_ for _ in ()).throw(RuntimeError(r"C:\secret\path"))         # type: ignore[method-assign]
        import contextlib
        import io
        with contextlib.redirect_stderr(io.StringIO()):
            status, data, _ = d.ask("GET", "/api/table/sync")
        self.assertEqual(status, 500)
        self.assertNotIn("secret", json.dumps(data))


class Joining(Lan):
    multiplayer = {"join_attempts": 3}

    def test_the_session_cookie_is_out_of_reach_of_scripts_and_other_sites(self) -> None:
        room = self.open()
        _, _, headers = self.device().ask("POST", "/api/table/join", {"pin": room["room"]["pin"].lower(), "name": "Ada"})
        for part in ("HttpOnly", "SameSite=Strict", "Path=/", "Max-Age="):
            self.assertIn(part, headers["set-cookie"])

    def test_waiting_people_learn_nothing(self) -> None:
        room = self.open()
        d = self.device()
        d.ask("POST", "/api/table/join", {"pin": room["room"]["pin"], "name": "Ada"})
        self.assertEqual(set(d.sync()), {"schema", "serverTime", "cursor", "you"})
        self.assertEqual(d.ask("GET", "/api/table/formations")[0], 409)
        self.assertEqual(d.cmd("ready", ready=True)[0], 403)

    def test_wrong_pins_are_counted_by_the_real_address(self) -> None:
        room = self.open()
        for n in range(3):
            status, _, _ = self.device().ask("POST", "/api/table/join", {"pin": "ZZZZ", "name": "Eve"}, {"X-Chronos-Peer": f"10.0.0.{n}", "X-Forwarded-For": f"10.0.0.{n}"})
            self.assertEqual(status, 403)
        status, data, _ = self.device().ask("POST", "/api/table/join", {"pin": room["room"]["pin"], "name": "Eve"}, {"X-Chronos-Peer": "10.0.0.99"})
        self.assertEqual((status, data["error"]["code"]), (429, "too_many_attempts"))
        self.assertGreater(data["error"]["details"]["retryAfter"], 0)

    def test_leaving_ends_the_session(self) -> None:
        room = self.open()
        d = self.admit(room, "Ada", 0)
        old = d.cookie
        self.assertEqual(d.cmd("leave")[0], 200)
        d.cookie = old
        self.assertEqual(d.ask("GET", "/api/table/sync")[0], 401)


class Playing(Lan):
    def test_a_match_over_the_network(self) -> None:
        room, a, b = self.started()
        watcher = self.admit(room, "Cy", None)
        first = a.sync()
        m = first["match"]
        self.assertEqual((first["room"]["stage"], m["viewer"], m["concealed"]), ("deployment", 0, [1]))
        for d in (a, b):
            status, data, _ = d.ask("GET", "/api/table/formations")
            army = next(x for x in data["data"]["armies"] if (x["scouts"], x["cavalry"]) == (6, 0))
            pieces = next(p for p in army["predefined"] if p["key"] == "flank_reinforcement")["pieces"]
            status, data = d.cmd("deployment", match=m["id"], formation="custom", pieces=pieces, scouts=6, cavalry=0, confirmed=True)
            self.assertEqual(status, 200, data)
        s = b.sync()
        self.assertEqual(s["room"]["stage"], "planning")
        self.assertTrue(all(p["tile"] == -1 for p in s["match"]["board"]["pieces"] if p["side"] == 0))
        self.assertNotIn("flank", json.dumps([s, a.sync(), watcher.sync(), self.host.ask("GET", f"/api/rooms/{room['admin']['id']}")[1]]))
        secret = {"piece": "A1", "to": [1, 0]}
        status, data = a.cmd("plan", match=m["id"], turn=1, plan=[secret])
        self.assertEqual(status, 200, data)
        for other in (b.sync(), watcher.sync(), self.host.ask("GET", f"/api/rooms/{room['admin']['id']}")[1]["data"]):
            self.assertEqual(other["match"]["planned"], [True, False])
            self.assertIsNone(other["match"]["ownPlan"])
            self.assertNotIn('"to": [1, 0]', json.dumps(other))
        self.assertEqual(a.sync()["match"]["ownPlan"], [secret])
        self.assertEqual(a.cmd("plan", match=m["id"], turn=1, plan=[secret])[0], 400, "a committed plan cannot be replaced")

        waiting: list[dict[str, Any]] = []
        cursor = a.sync()["cursor"]
        listener = threading.Thread(target=lambda: waiting.append(a.sync(after=cursor, turns=0, wait=10, match=m["id"])))
        listener.start()
        time.sleep(0.2)
        began = time.monotonic()
        self.assertEqual(b.cmd("plan", match=m["id"], turn=1, plan=[{"piece": "B1", "to": [7, 8]}])[0], 200)
        listener.join(5)
        self.assertLess(time.monotonic() - began, 2, "the news arrives at once, not when the wait is over")
        self.assertEqual(waiting[0]["room"]["stage"], "playback")
        self.assertEqual(len(waiting[0]["match"]["history"]), 1)
        self.assertEqual(waiting[0]["match"]["history"][0]["plans"][1], [{"piece": "B1", "to": [7, 8]}])
        for d in (a, b):
            self.assertEqual(d.ask("POST", "/api/table/played", {"match": m["id"], "turns": 1})[0], 200)
        self.assertEqual(b.sync()["room"]["stage"], "planning")
        self.assertEqual(b.cmd("plan", match=m["id"], turn=1, plan=[])[1]["error"]["code"], "stale")
        self.assertEqual(watcher.cmd("plan", match=m["id"], turn=2, plan=[secret])[0], 403)

    def test_a_seat_named_in_the_request_is_ignored(self) -> None:
        _, a, b = self.started()
        m = a.sync()["match"]
        status, data = b.cmd("resign", match=m["id"], side=0, seat=0)
        self.assertEqual(status, 200, data)
        self.assertEqual(a.sync()["match"]["outcome"]["winner"], 0, "Player 2 resigned for themselves, whatever they claimed")

    def test_local_routes_cannot_touch_a_hosted_match(self) -> None:
        _, a, _ = self.started()
        m = a.sync()["match"]["id"]
        for path, body in (("plan", {"side": 0, "plan": []}), ("resign", {"side": 0}), ("advice", {"side": 0}), ("select", {})):
            self.assertEqual(self.host.ask("POST", f"/api/matches/{m}/{path}", body)[0], 403, path)
        self.assertEqual(self.host.ask("GET", f"/api/matches/{m}")[0], 403)

    def test_models_are_available_to_players_without_paths(self) -> None:
        self.open()
        status, data, _ = self.device().ask("GET", "/api/models/dark/board/9")
        self.assertIn(status, (200, 503), data)
        self.assertNotIn(":\\\\", json.dumps({k: v for k, v in data.items() if k == "error"}))
        self.assertEqual(self.device().ask("GET", "/api/models/..%2f..%2fx/board/9")[0] // 100, 4)


class Transport(unittest.TestCase):
    def test_public_hosting_needs_tls(self) -> None:
        class Hub:
            app = None
        options = lan.ServerOptions(token="x" * 32, client_dir=Path("."), host="127.0.0.1", port=0)
        server = lan.TableServer(Hub(), options, public=True)                       # type: ignore[arg-type]
        self.addCleanup(server.server_close)
        self.assertFalse(server.public)
        self.assertFalse(server.verify_request(None, ("8.8.8.8", 1)))

    def test_with_a_certificate_everything_is_encrypted(self) -> None:
        try:
            import datetime

            from cryptography import x509
            from cryptography.hazmat.primitives import hashes, serialization
            from cryptography.hazmat.primitives.asymmetric import ec
        except ImportError:
            self.skipTest("the cryptography package is needed to make a certificate for this test")
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            key = ec.generate_private_key(ec.SECP256R1())
            name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "chronos.test")])
            now = datetime.datetime.now(datetime.timezone.utc)
            cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1).not_valid_before(now - datetime.timedelta(days=1))
                    .not_valid_after(now + datetime.timedelta(days=2)).add_extension(x509.SubjectAlternativeName([x509.DNSName("chronos.test")]), False).sign(key, hashes.SHA256()))
            (folder / "c.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
            (folder / "k.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
            (folder / "join.html").write_text("JOIN", encoding="utf-8")
            app = ChronosApp(settings(folder / "data"), None)
            app.hub.network = net = lan.Network(app, folder, folder, (), lan.NetworkSettings(port=0, hostname="chronos.test", tls_certificate=str(folder / "c.pem"), tls_key=str(folder / "k.pem")),
                                                addresses=lambda: HERE)
            room = app.hub.create({})
            port = net.server.port                                                   # type: ignore[union-attr]
            self.assertEqual(net.view()["url"], f"https://chronos.test:{port}/")
            conn = http.client.HTTPSConnection("127.0.0.1", port, timeout=5, context=ssl._create_unverified_context())
            conn.request("POST", "/api/table/join", json.dumps({"pin": room.pin, "name": "Ada"}), MARK)
            answer = conn.getresponse()
            self.assertEqual(answer.status, 200, answer.read())
            self.assertIn("; Secure", answer.getheader("Set-Cookie") or "")
            conn.close()
            plain = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            with self.assertRaises((OSError, http.client.HTTPException)):
                plain.request("GET", "/api/table/hello")
                plain.getresponse()
            plain.close()
            app.close()


if __name__ == "__main__":
    unittest.main()
