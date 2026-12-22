"""Players from afar: the tunnel program, the listener behind it, the invitation key, and SLAI's watch over the door (``tunnel.py``, ``lan.RelayServer``, ``sentinel.py``)."""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from typing import Any, Callable
from unittest import mock

from applications.chronos.lan import peer_key
from applications.chronos.sentinel import SHUT_OUT_S, SPECS, Sentinel
from applications.chronos.tests.test_lan import Device, Lan
from applications.chronos.tunnel import NAME, Tunnel, TunnelProblem, find_program
from applications.tools.agents import AgentHub

NAME_THERE = "calm-river-chronos-test.trycloudflare.com"
FAKE = [sys.executable, "-u", str(Path(__file__).with_name("fake_cloudflared.py"))]


def until(what: Callable[[], Any], seconds: float = 10.0) -> Any:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        found = what()
        if found:
            return found
        time.sleep(0.02)
    raise AssertionError("it did not happen in time")


class Memory:
    def __init__(self, namespace: str) -> None:
        self.memory_config: dict[str, Any] = {}


class Cyber:
    """Judges like SLAI's module, by a table, so the consequences can be tested exactly. The real module is tested in ``RealSlai``."""

    broken = False
    seen: list[str] = []

    def __init__(self, memory: Any) -> None:
        self.memory = memory

    def analyze_input(self, text: str, context: str) -> dict[str, Any]:
        if self.broken:
            raise RuntimeError("no")
        Cyber.seen.append(text)
        for part, risk, decision, names in (("jndi", 0.85, "block", ["Log4Shell"]), ("<script", 0.74, "review", ["Injection", "XSS"]), ("'", 0.74, "review", ["Injection"]), ("..", 0.64, "review", ["Path Traversal"])):
            if part in text:
                return {"risk_score": risk, "decision": decision, "findings": [{"name": n} for n in names]}
        return {"risk_score": 0.02, "decision": "allow", "findings": []}


class Adaptive:
    def __init__(self, memory: Any) -> None:
        pass

    def monitor_traffic(self, packet: dict[str, Any]) -> dict[str, Any]:
        return {"anomalous": "\x01" in packet["payload"]}


def stand_in(clock: Callable[[], float] = time.monotonic, missing: bool = False) -> Sentinel:
    def importer(name: str) -> Any:
        if missing:
            raise ModuleNotFoundError(name)
        return types.SimpleNamespace(SecureMemory=Memory, CyberSafetyModule=Cyber, AdaptiveSecurity=Adaptive)
    return Sentinel(AgentHub(SPECS, importer=importer), clock=clock, rest=0.0)


class Far(Device):
    """A browser on the internet, as the relay hands it over."""

    def __init__(self, port: int, address: str = "203.0.113.7", host: str = NAME_THERE) -> None:
        super().__init__(port)
        self.address, self.name = address, host

    def ask(self, method: str, path: str, body: Any = None, headers: dict[str, str | None] | None = None, raw: bytes | None = None) -> tuple[int, Any, dict[str, str]]:
        return super().ask(method, path, body, {"Host": self.name, "CF-Connecting-IP": self.address, **({"Origin": f"https://{self.name}"} if method != "GET" else {}), **(headers or {})}, raw)


class Internet(Lan):
    def setUp(self) -> None:
        super().setUp()
        self.net = self.app.hub.network
        self.net.command = FAKE
        self.net._look_from_outside = lambda tunnel: None            # the name in these tests leads nowhere
        Cyber.seen, Cyber.broken = [], False

    def watch(self) -> Sentinel:
        self.app.hub.sentinel = watch = stand_in()
        watch.changed = self.app.hub.network_changed
        return watch

    def sync_host(self, room: dict[str, Any]) -> dict[str, Any]:
        return self.host.ask("GET", f"/api/rooms/{room['admin']['id']}")[1]["data"]

    def go_online(self, room: dict[str, Any]) -> dict[str, Any]:
        status, data, _ = self.host.ask("POST", f"/api/rooms/{room['admin']['id']}/internet", {"open": True})
        self.assertEqual(status, 200, data)
        until(lambda: self.net.internet()["state"] == "open")
        return self.sync_host(room)["admin"]["network"]["internet"]

    def far(self, address: str = "203.0.113.7") -> Far:
        return Far(self.net.relay.port, address)

    def ask_in(self, room: dict[str, Any], d: Far, name: str, **changes: Any) -> tuple[int, Any]:
        now = self.sync_host(room)
        body = {"pin": now["room"]["pin"], "name": name, "role": "player", "invite": now["admin"]["network"]["internet"]["url"].split("#i=")[1], **changes}
        status, data, self.headers = d.ask("POST", "/api/table/join", {k: v for k, v in body.items() if v is not None})
        return status, data


class Relay(Internet):
    def test_nothing_is_online_until_the_host_asks_and_nothing_after(self) -> None:
        room = self.open()
        self.assertEqual(self.sync_host(room)["admin"]["network"]["internet"]["state"], "off")
        self.assertIsNone(self.net.relay)
        far = self.go_online(room)
        self.assertRegex(far["url"], rf"^https://{NAME_THERE}/#i=[A-Za-z0-9_-]{{22}}$")
        self.assertTrue(far["qr"])
        process, relay = self.net.tunnel.process, self.net.relay
        self.assertEqual(relay.server_address[0], "127.0.0.1", "only the tunnel's program on this computer can reach the listener")
        self.host.ask("POST", f"/api/rooms/{room['admin']['id']}/internet", {"open": False})
        self.assertIsNotNone(until(lambda: process.poll() is not None))
        self.assertEqual(self.sync_host(room)["admin"]["network"]["internet"]["state"], "off")
        self.assertEqual(self.device().ask("GET", "/api/table/hello")[0], 200, "the local network is not affected")

    def test_the_program_ends_with_the_last_room(self) -> None:
        room = self.open()
        self.go_online(room)
        process = self.net.tunnel.process
        self.host.ask("DELETE", f"/api/rooms/{room['admin']['id']}")
        until(lambda: process.poll() is not None)

    def test_only_the_tunnels_name_and_one_reported_address_are_accepted(self) -> None:
        room = self.open()
        self.go_online(room)
        d = self.far()
        status, data, _ = d.ask("GET", "/api/table/hello")
        self.assertEqual((status, data["data"]["remote"], data["data"]["boot"]), (200, True, None))
        self.assertEqual(d.ask("GET", "/api/table/hello", headers={"Host": f"127.0.0.1:{self.net.relay.port}"})[0], 401)
        self.assertEqual(d.ask("GET", "/api/table/hello", headers={"Host": "other-name.trycloudflare.com"})[0], 401)
        self.assertEqual(d.ask("GET", "/api/table/hello", headers={"CF-Connecting-IP": None})[0], 401)
        self.assertEqual(d.ask("GET", "/api/table/hello", headers={"CF-Connecting-IP": "somebody"})[0], 401)
        self.assertEqual(d.ask("POST", "/api/table/join", {}, headers={"Origin": "https://evil.example"})[0], 401)
        self.assertEqual(d.ask("OPTIONS", "/api/table/join")[0], 405)

    def test_the_administration_does_not_exist_there(self) -> None:
        room = self.open()
        self.go_online(room)
        d = self.far()
        for method, path in (("GET", "/api/rooms"), ("GET", "/api/bootstrap"), ("GET", f"/api/rooms/{room['admin']['id']}"), ("POST", f"/api/rooms/{room['admin']['id']}/internet"), ("GET", "/api/prefs"),
                             ("GET", "/api/slai"), ("POST", "/api/shutdown"), ("GET", "/index.html"), ("GET", "/build.json"), ("GET", "/js/chronos/x.map")):
            self.assertEqual(d.ask(method, path, {} if method == "POST" else None)[0], 404, path)
        self.assertIn(b"JOIN PAGE", d.ask("GET", "/")[1])

    def test_a_client_cannot_claim_the_servers_own_facts(self) -> None:
        room = self.open()
        self.go_online(room)
        d = self.far()
        status, data, _ = d.ask("GET", "/api/table/hello", headers={"X-Chronos-Remote": "0", "X-Chronos-Peer": "127.0.0.1"})
        self.assertTrue(data["data"]["remote"])
        self.assertEqual(self.ask_in(room, d, "Mallory", invite=None)[0], 403)
        near = self.device()
        self.assertFalse(near.ask("GET", "/api/table/hello", headers={"X-Chronos-Remote": "1", "CF-Connecting-IP": "203.0.113.9"})[1]["data"]["remote"])

    def test_the_pin_alone_opens_nothing_from_afar(self) -> None:
        room = self.open()
        self.go_online(room)
        for i, invite in enumerate((None, "", "x" * 22, "é" * 22, 7, "y" * 5000)):
            status, data = self.ask_in(room, self.far(f"198.51.100.{i}"), "Eve", invite=invite)
            self.assertEqual((status, data["error"]["code"]), (403, "invite_invalid"), invite)
        self.assertEqual(self.app.hub.all_failures.__len__(), 0, "strangers cannot use up the attempts of invited players")
        status, data = self.ask_in(room, self.far(), "Ada", pin="ZZZZ")
        self.assertEqual(data["error"]["code"], "pin_invalid")
        d = self.far()
        status, data = self.ask_in(room, d, "Ada")
        self.assertEqual(status, 200, data)
        for word in ("HttpOnly", "SameSite=Strict", "Secure"):
            self.assertIn(word, self.headers["set-cookie"])
        self.assertEqual(self.sync_host(room)["admin"]["people"][0]["remote"], True)

    def test_a_new_pin_makes_a_new_link(self) -> None:
        room = self.open()
        old = self.go_online(room)["url"].split("#i=")[1]
        self.host.ask("POST", f"/api/rooms/{room['admin']['id']}/pin", {})
        self.assertEqual(self.ask_in(room, self.far(), "Ada", invite=old)[1]["error"]["code"], "invite_invalid")
        self.assertEqual(self.ask_in(room, self.far(), "Ada")[0], 200)

    def test_the_invitation_is_shown_to_the_host_only(self) -> None:
        room = self.open()
        key = self.go_online(room)["url"].split("#i=")[1]
        near = self.admit(room, "Bo", 1)
        d = self.far()
        self.ask_in(room, d, "Ada")
        for answer in (near.sync(), d.sync(), d.ask("GET", "/api/table/hello")[1]):
            self.assertNotIn(key, json.dumps(answer))
            self.assertNotIn("trycloudflare", json.dumps(answer))

    def test_a_match_between_somebody_far_and_somebody_near(self) -> None:
        room = self.open()
        self.go_online(room)
        d, near = self.far("2001:db8:1:2::5"), self.admit(room, "Bo", 1)
        self.assertEqual(self.ask_in(room, d, "Ada")[0], 200)
        base = f"/api/rooms/{room['admin']['id']}"
        self.assertEqual(self.host.ask("POST", f"{base}/people/{d.sync()['you']['id']}", {"action": "seat", "seat": 0})[0], 200)
        for player in (d, near):
            self.assertEqual(player.cmd("ready", ready=True)[0], 200)
        self.assertEqual(self.host.ask("POST", f"{base}/action", {"action": "start"})[0], 200)
        match = d.sync()["match"]["id"]
        for player in (d, near):
            catalog = player.ask("GET", "/api/table/formations")[1]["data"]
            self.assertTrue(catalog)
        self.assertEqual(d.cmd("resign", match=match)[0], 200)
        self.assertEqual(self.sync_host(room)["room"]["stage"], "complete")

    def test_visitors_are_limited_one_by_one(self) -> None:
        room = self.open()
        self.go_online(room)
        relay = self.net.relay
        with mock.patch("applications.chronos.lan.REQUEST_BURST", 5.0), mock.patch("applications.chronos.lan.REQUESTS_PER_S", 0.0):
            greedy = [self.far("203.0.113.50").ask("GET", "/api/table/hello")[0] for _ in range(8)]
            self.assertEqual(greedy.count(429), 3)
            self.assertEqual(self.far("203.0.113.51").ask("GET", "/api/table/hello")[0], 200)
        relay.active["internet 203.0.113.60"] = 24
        self.assertEqual(self.far("203.0.113.60").ask("GET", "/api/table/hello")[0], 429)
        self.assertEqual({k: v for k, v in relay.active.items() if not k.endswith(".60")}, {}, "every request gives its place back")

    def test_addresses_are_counted_by_what_one_connection_owns(self) -> None:
        self.assertEqual(peer_key("2001:db8:1:2::5"), peer_key("2001:db8:1:2:ffff::1"))
        self.assertNotEqual(peer_key("2001:db8:1:2::5"), peer_key("2001:db8:1:3::5"))
        self.assertEqual(peer_key("::ffff:203.0.113.7"), "203.0.113.7")
        self.assertIsNone(peer_key("203.0.113.7, 10.0.0.1"))


class Program(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def run_tunnel(self, mode: str, **more: Any) -> tuple[Tunnel, list[str]]:
        seen: list[str] = []
        with mock.patch.dict(os.environ, {"FAKE_TUNNEL": mode, "TUNNEL_TOKEN": "somebody's own tunnel"}):
            t = Tunnel(FAKE, self.folder, 12345, lambda tunnel: seen.append(tunnel.state), **more)
        self.addCleanup(t.close)
        return t, seen

    def test_the_address_is_read_from_the_program(self) -> None:
        t, seen = self.run_tunnel("ok")
        until(lambda: t.state == "open")
        self.assertEqual((t.hostname, seen), (NAME_THERE, ["open"]))
        t.close()
        self.assertIsNotNone(t.process.poll())
        self.assertEqual(seen, ["open"], "closing on purpose is not a failure")

    def test_a_program_that_stops_is_reported_with_its_reason(self) -> None:
        t, _ = self.run_tunnel("dies")
        until(lambda: t.state == "failed")
        self.assertIn("failed to request quick Tunnel", t.reason)

    def test_no_answer_is_a_failure_and_the_program_is_ended(self) -> None:
        t, _ = self.run_tunnel("silent", start_s=1.0)
        until(lambda: t.state == "failed")
        self.assertIn("did not answer in time", t.reason)
        until(lambda: t.process.poll() is not None)

    def test_a_file_that_is_not_the_known_version_never_runs(self) -> None:
        program = self.folder / "tools" / NAME
        program.parent.mkdir()
        program.write_bytes(b"something else")
        digest = hashlib.sha256(b"something else").hexdigest()
        with self.assertRaisesRegex(TunnelProblem, digest):
            find_program("", self.folder, ("0" * 64,))
        self.assertEqual(find_program("", self.folder, (digest.upper(),)), program)

    def test_a_missing_program_is_explained(self) -> None:
        with mock.patch("shutil.which", return_value=None), self.assertRaisesRegex(TunnelProblem, "not on this computer"):
            find_program("", self.folder, ())
        with self.assertRaisesRegex(TunnelProblem, "does not exist"):
            find_program(str(self.folder / "nothing"), self.folder, ())


class Missing(Internet):
    def test_the_host_is_told_why_there_is_no_way_in(self) -> None:
        room = self.open()
        self.net.command = None
        with mock.patch("shutil.which", return_value=None):
            status, data, _ = self.host.ask("POST", f"/api/rooms/{room['admin']['id']}/internet", {"open": True})
        self.assertEqual((status, data["error"]["code"]), (500, "startup_error"), data)
        self.assertIn("cloudflared", data["error"]["hint"])
        self.assertIsNone(self.net.relay)
        self.assertIn("cloudflared", self.sync_host(room)["admin"]["network"]["internet"]["reason"])


class Watch(Internet):
    def test_a_device_that_probes_the_server_is_shut_out_and_players_are_not(self) -> None:
        watch = self.watch()
        room = self.open()
        self.go_online(room)
        until(lambda: watch.state == "ready")
        player = self.far("203.0.113.7")                              # the same address as the attacker: a shared connection
        self.assertEqual(self.ask_in(room, player, "Ada")[0], 200)
        self.host.ask("POST", f"/api/rooms/{room['admin']['id']}/people/{player.sync()['you']['id']}", {"action": "seat", "seat": 0})
        attacker = self.far("203.0.113.7")
        for path in ("/../../etc/passwd", "/../../../etc/passwd", "/../secret"):
            self.assertEqual(attacker.ask("GET", path)[0], 404)
        until(lambda: watch.barred("internet 203.0.113.7"))
        self.assertEqual(attacker.ask("GET", "/")[0], 401)
        self.assertEqual(attacker.ask("GET", "/", headers={"Cookie": "chronos_seat=guess"})[0], 401)
        self.assertEqual(player.sync()["you"]["seat"], 0)
        self.assertEqual(self.far("203.0.113.8").ask("GET", "/")[0], 200)
        view = self.sync_host(room)["admin"]["sentinel"]
        self.assertEqual((view["state"], view["shutOut"], view["outside"]), ("ready", 1, 1))

    def test_ordinary_mistakes_shut_nobody_out(self) -> None:
        watch = self.watch()
        room = self.open()
        self.go_online(room)
        until(lambda: watch.state == "ready")
        d = self.far()
        for i in range(12):
            d.ask("GET", f"/page-{i}")
        d.ask("GET", "/favicon.ico")
        until(lambda: watch.checked == 12)
        self.assertFalse(watch.barred("internet 203.0.113.7"))

    def test_a_strange_name_is_marked_for_the_host_and_an_apostrophe_is_not(self) -> None:
        watch = self.watch()
        room = self.open()
        self.go_online(room)
        until(lambda: watch.state == "ready")
        self.assertEqual(self.ask_in(room, self.far("203.0.113.1"), "<script>x</script>")[0], 200)
        self.assertEqual(self.ask_in(room, self.far("203.0.113.2"), "O'Brien")[0], 200)
        until(lambda: watch.checked == 2)
        people = until(lambda: {p["name"]: p["warning"] for p in self.sync_host(room)["admin"]["people"]})
        self.assertEqual(people, {"<script>x</script>": ["Injection", "XSS"], "O'Brien": None})

    def test_slai_never_sees_what_players_plan(self) -> None:
        watch = self.watch()
        room, a, b = self.started()
        until(lambda: watch.state == "ready")
        a.cmd("deployment", match="m", secret="../../ my secret formation")
        self.go_online(room)
        d = self.far()
        d.ask("POST", "/api/table/plan", raw=b'{"secret": "../../ my plan')
        until(lambda: watch.checked >= 2)
        self.assertNotIn("secret", " ".join(Cyber.seen))

    def test_without_slai_the_match_goes_on_and_the_host_knows(self) -> None:
        self.app.hub.sentinel = watch = stand_in(missing=True)
        room = self.open()
        until(lambda: watch.state == "unavailable")
        self.assertIn("ModuleNotFoundError", self.sync_host(room)["admin"]["sentinel"]["reason"])
        self.go_online(room)
        self.assertEqual(self.ask_in(room, self.far(), "Ada")[0], 200)


class Judgement(unittest.TestCase):
    def setUp(self) -> None:
        Cyber.seen, Cyber.broken = [], False
        self.now = 1000.0
        self.watch = stand_in(clock=lambda: self.now)
        self.addCleanup(self.watch.close)
        self.watch.start()
        until(lambda: self.watch.state == "ready")

    def refuse(self, peer: str, target: str) -> None:
        before = self.watch.checked
        self.watch.refused(peer, "GET", target)
        until(lambda: self.watch.checked > before)

    def test_risk_fades_and_a_shut_out_ends(self) -> None:
        for _ in range(6):
            self.refuse("a", "/../x")
            self.now += 900
        self.assertFalse(self.watch.barred("a"))
        for _ in range(3):
            self.refuse("a", "/../x")
        self.assertTrue(self.watch.barred("a"))
        self.now += SHUT_OUT_S + 1
        self.assertFalse(self.watch.barred("a"))

    def test_a_clear_attack_or_binary_data_counts_at_once(self) -> None:
        self.refuse("a", "/${jndi:ldap://x}")
        self.assertTrue(self.watch.barred("a"))
        self.refuse("b", "/\x01")
        self.refuse("b", "/\x01")
        self.assertTrue(self.watch.barred("b"))

    def test_repeats_cost_nothing_but_count(self) -> None:
        for _ in range(3):
            self.refuse("a", "/../x")
        self.assertEqual(len(Cyber.seen), 1)
        self.assertTrue(self.watch.barred("a"))

    def test_the_queue_is_bounded(self) -> None:
        gate = threading.Event()
        with mock.patch.object(Cyber, "analyze_input", lambda s, t, c: gate.wait(5) and {"risk_score": 0.0, "decision": "allow", "findings": []}):
            for i in range(100):
                self.watch.refused("a", "GET", f"/{i}")
            self.assertGreaterEqual(self.watch.view()["dropped"], 35)
            gate.set()
            until(lambda: not self.watch.queue)

    def test_a_failing_slai_is_given_up_and_said_so(self) -> None:
        Cyber.broken = True
        for i in range(3):
            self.watch.refused("a", "GET", f"/{i}")
        until(lambda: self.watch.state == "unavailable")
        self.assertIn("RuntimeError", self.watch.reason)
        Cyber.broken = False
        self.watch.start()
        until(lambda: self.watch.state == "ready")


class RealSlai(unittest.TestCase):
    """The real SLAI modules, as Chronos uses them."""

    def test_attacks_and_ordinary_names_are_told_apart(self) -> None:
        from applications.tools import slai
        root = slai.find_slai_root()
        if root is None:
            self.skipTest("Chronos is not inside a SLAI checkout")
        slai.activate(root)
        watch = Sentinel(rest=0.0)
        self.addCleanup(watch.close)
        watch.start()
        until(lambda: watch.state != "loading", 90)
        self.assertEqual(watch.state, "ready", watch.reason)
        marked: list[str] = []
        names = ["Jojo", "Zoë", "O'Brien", "Union", "李雷", "<script>alert(1)</script>", "' OR 1=1 --"]
        for n in names:
            watch.name(n, lambda verdict, n=n: marked.append(n))
        until(lambda: watch.checked == len(names), 60)
        self.assertEqual(marked, names[-2:])
        for path in ("/../../etc/passwd", "/.env", "/../../windows/win.ini"):
            watch.refused("prober", "GET", path)
        watch.refused("guest", "GET", "/chronos")
        until(lambda: watch.checked == len(names) + 4, 60)
        self.assertTrue(watch.barred("prober"))
        self.assertFalse(watch.barred("guest"))


del Lan, Internet
if __name__ == "__main__":
    unittest.main()
