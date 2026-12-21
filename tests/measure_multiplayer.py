"""What a hosted match costs over real connections: ``python -m applications.chronos.tests.measure_multiplayer`` (from the SLAI folder, about half a minute).

A server process hosts one match; two players, the host's screen and four spectators each hold a real HTTP connection and wait for news the way the pages do. Measured: how
soon everybody learns of a commitment, how long a turn takes from the last commitment to the last device, bytes per turn and device, and the server's memory and processor time while
playing and while everybody only waits. psutil is needed for the last two; it is a tool of this script, not of Chronos.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from applications.chronos import rules as R
from applications.chronos.tests.test_lan import TOKEN, Device


def serve(folder: str) -> None:
    from applications.chronos.app import build_server
    from applications.chronos.bridge import SlaiBridge
    from applications.chronos.tests.test_lan import HERE
    from applications.chronos.tests.test_multiplayer import settings
    client = Path(folder) / "client"
    client.mkdir()
    for name in ("index.html", "join.html", "build.json"):
        (client / name).write_text("{}", encoding="utf-8")
    server, app = build_server(settings(Path(folder) / "data", port=0), TOKEN, root=None, client_dir=client, bridge=SlaiBridge(enabled=()), start_agents=False, addresses=lambda: HERE)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(json.dumps({"port": server.port}), flush=True)
    for line in sys.stdin:
        if line.strip() == "lan":
            print(json.dumps({"port": app.hub.network.server.port}), flush=True)
        else:
            break
    server.shutdown()
    server.server_close()
    app.close()


class Listener(threading.Thread):
    """A page that waits for news on one kept connection, and notes when each stage reached it and how much was sent."""

    def __init__(self, port: int, cookie: str, path: str) -> None:
        super().__init__(daemon=True)
        self.port, self.cookie, self.path = port, cookie, path
        self.bytes = self.requests = self.turns = 0
        self.match = ""
        self.seen: dict[tuple[str, int, int], float] = {}
        self.running = True

    def run(self) -> None:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        cursor = 0
        while self.running:
            conn.request("GET", f"{self.path}?after={cursor}&turns={self.turns}&wait=10&match={self.match}", headers={"Cookie": self.cookie})
            raw = conn.getresponse().read()
            now = time.perf_counter()
            self.bytes += len(raw)
            self.requests += 1
            answer = json.loads(raw)
            if not answer["ok"]:
                return                                              # the room was closed
            data = answer["data"]
            cursor = data["cursor"]
            if data.get("closed"):
                return
            if data.get("unchanged"):
                continue
            view, room = data.get("match"), data["room"]
            if view:
                self.match = view["id"]
                self.turns = max(self.turns, max((t["turn"] for t in view["history"]), default=0))
            committed = sum(s["committed"] for s in room["seats"])
            self.seen.setdefault((room["stage"], view["board"]["turn"] if view else 0, committed), now)

    def wait_for(self, stage: str, turn: int, committed: int, timeout: float = 15.0) -> float:
        end = time.time() + timeout
        while time.time() < end:
            if (stage, turn, committed) in self.seen:
                return self.seen[(stage, turn, committed)]
            time.sleep(0.0005)
        raise TimeoutError(f"{self.path}: {stage} {turn} {committed}; seen {list(self.seen)[-4:]}")


def script_of(rules: R.Rules, turns: int) -> list[list[list[R.Move]]]:
    """Orders that fill every slot and never end the match: each side's front pieces step out and back again. (What a turn costs depends on its orders, not on their quality.)"""
    state = R.State.initial(rules)
    out: list[list[R.Move]] = []
    for side in (0, 1):
        step = rules.size if side == 0 else -rules.size
        army = range(side * rules.capacity, (side + 1) * rules.capacity)
        occupied = {state.pos[p] for p in army}
        front = [p for p in army if state.pos[p] + step not in occupied][:rules.moves_per_turn]
        out.append([(p, state.pos[p] + step) for p in front])
    home = [[(p, state.pos[p]) for p, _ in plan] for plan in out]
    return [out if turn % 2 == 0 else home for turn in range(turns)]


def ms(values: list[float]) -> dict[str, float]:
    ordered = sorted(v * 1000 for v in values)
    return {"median_ms": round(statistics.median(ordered), 1), "p95_ms": round(ordered[max(0, int(len(ordered) * 0.95) - 1)], 1), "max_ms": round(ordered[-1], 1)}


def measure(size: int, slots: int, turns: int, spectators: int, idle: float) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as folder:
        process = subprocess.Popen([sys.executable, "-m", "applications.chronos.tests.measure_multiplayer", "--serve", folder], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, cwd=os.getcwd())
        try:
            host = Device(json.loads(process.stdout.readline())["port"])
            host.ask("GET", f"/?token={TOKEN}")
            config = {"rules": {"size": size, "movesPerTurn": slots, "tacticalDelays": False, "cavalry": size >= 13, "winPoints": 40, "maxTurns": 400}}
            _, opened, _ = host.ask("POST", "/api/rooms", config)
            room = opened["data"]
            rid, pin = room["admin"]["id"], room["room"]["pin"]
            process.stdin.write("lan\n")
            process.stdin.flush()
            port = json.loads(process.stdout.readline())["port"]
            try:
                import psutil
                proc = psutil.Process(process.pid)
            except ImportError:
                proc = None

            def admit(name: str, action: dict[str, Any], role: str) -> Device:
                d = Device(port)
                assert d.ask("POST", "/api/table/join", {"pin": pin, "name": name, "role": role})[0] == 200
                assert host.ask("POST", f"/api/rooms/{rid}/people/{d.sync()['you']['id']}", action)[0] == 200
                return d
            players = [admit(n, {"action": "seat", "seat": s}, "player") for s, n in enumerate(("Ada", "Bo"))]
            watchers = [admit(f"Watcher {k}", {"action": "spectate"}, "spectator") for k in range(spectators)]
            for d in players:
                assert d.cmd("ready", ready=True)[0] == 200
            assert host.ask("POST", f"/api/rooms/{rid}/action", {"action": "start"})[0] == 200
            screens = [Listener(port, d.cookie, "/api/table/sync") for d in (*players, *watchers)] + [Listener(host.port, host.cookie, f"/api/rooms/{rid}")]
            for s in screens:
                s.start()
            rules = R.Rules(size=size, moves_per_turn=slots, cavalry=size >= 13, win_points=40, max_turns=400)
            for side, d in enumerate(players):
                view = d.sync()["match"]
                pieces = [{"piece": p["id"], "to": [p["tile"] // size, p["tile"] % size]} for p in view["board"]["pieces"] if p["side"] == side]
                status, data = d.cmd("deployment", match=view["id"], formation="custom", pieces=pieces, scouts=sum(p["kind"] == "scout" for p in view["board"]["pieces"] if p["side"] == side), cavalry=0, confirmed=True)
                assert status == 200, data
            told, resolved = [], []
            script = script_of(rules, turns)
            for s in screens:
                s.wait_for("planning", 1, 0)
            sent0, cpu0, began = sum(s.bytes for s in screens), proc and sum(proc.cpu_times()[:2]), time.perf_counter()
            played = 0
            for turn, plans in enumerate(script, 1):
                body = {"match": screens[0].match, "turn": turn}
                wire = [[{"piece": R.piece_id(i, rules.capacity), "to": list(divmod(to, size))} for i, to in p] for p in plans]
                at = time.perf_counter()
                status, data = players[0].cmd("plan", plan=wire[0], **body)
                assert status == 200, data
                told += [s.wait_for("planning", turn, 1) - at for s in screens[1:]]
                at = time.perf_counter()
                status, data = players[1].cmd("plan", plan=wire[1], **body)
                assert status == 200, data
                resolved += [s.wait_for("playback", turn + 1, 0) - at for s in screens]
                played += 1
                for d in players:
                    d.cmd("played", match=body["match"], turns=turn)
                for s in screens:
                    s.wait_for("planning", turn + 1, 0)
            busy = time.perf_counter() - began
            sent = sum(s.bytes for s in screens) - sent0
            out: dict[str, Any] = {"board": size, "slots": slots, "devices": len(screens), "turns": played, "commitment_shown_elsewhere": ms(told), "turn_result_shown": ms(resolved),
                                   "kilobytes_per_turn_and_device": round(sent / played / len(screens) / 1024, 1)}
            if proc:
                out["server_cpu_ms_per_turn"] = round((sum(proc.cpu_times()[:2]) - cpu0) / played * 1000, 1)
                requests0, cpu1 = sum(s.requests for s in screens), sum(proc.cpu_times()[:2])
                time.sleep(idle)
                out["idle_cpu_percent_of_one_core"] = round((sum(proc.cpu_times()[:2]) - cpu1) / idle * 100, 2)
                out["idle_requests_per_minute_and_device"] = round((sum(s.requests for s in screens) - requests0) / len(screens) / idle * 60, 1)
                out["server_memory_mb"] = round(proc.memory_info().rss / 2 ** 20, 1)
            out["seconds"] = round(busy, 1)
            for s in screens:
                s.running = False
            host.ask("DELETE", f"/api/rooms/{rid}")
            return out
        finally:
            process.stdin.close()
            process.wait(timeout=20)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", metavar="FOLDER", help=argparse.SUPPRESS)
    parser.add_argument("--turns", type=int, default=8)
    parser.add_argument("--spectators", type=int, default=4)
    parser.add_argument("--idle", type=float, default=12.0, help="seconds of waiting to measure")
    args = parser.parse_args()
    if args.serve:
        serve(args.serve)
    else:
        for board, movement in ((9, 5), (15, 6)):
            print(json.dumps(measure(board, movement, args.turns, args.spectators, args.idle), indent=2), flush=True)
