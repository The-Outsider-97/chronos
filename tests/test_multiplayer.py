"""Multiplayer rooms: admission, seats, secrecy, the order of a match, time, recovery (``multiplayer.py``), without a network."""
from __future__ import annotations

import json
import random
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import applications.chronos.multiplayer as MP
from applications.chronos import rules as R
from applications.chronos.app import ChronosApp, Settings
from applications.chronos.match import Match
from applications.chronos.npc import Npc
from applications.tools.errors import AppError, BadRequest, Conflict, Forbidden, NotFound


def settings(folder: Path, **multiplayer: Any) -> Settings:
    return Settings(port=0, max_request_bytes=1024 * 1024, games_kept=40, max_auto_turns=60, max_turns=40, moves_per_turn=5, win_points=5, backups_kept=3, seed=7,
                    slai={"samples": 8, "per_style": 2, "style_bonus": 0.07, "override_margin": 0.12, "learning_min_episodes": 1, "learning_max_episodes": 2},
                    data_dir=folder, config_path=folder / "none.yaml", multiplayer=multiplayer)


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


class Table(unittest.TestCase):
    """A hub with a hand-driven clock and no ticker thread: ``tick`` is called where the test wants time to pass."""

    limits: dict[str, Any] = {}

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = Clock()
        self.app = self.start()
        self.hub = self.app.hub
        self.count = 0

    def start(self) -> ChronosApp:
        app = ChronosApp(settings(Path(self.tmp.name), **self.limits), None)
        self.addCleanup(app.close)
        app.hub.clock = self.clock
        app.hub._start_ticker = lambda: None                                # type: ignore[method-assign]
        return app

    # ------------------------------------------------------------------------------------------------ helpers
    def cmd(self, **body: Any) -> dict[str, Any]:
        self.count += 1
        return {"command": f"command-{self.count:04d}", **body}

    def room(self, **config: Any) -> MP.Room:
        return self.hub.create(config)

    def join(self, room: MP.Room, name: str, role: str = "player", address: str = "192.168.1.20") -> str:
        return self.hub.join(address, {"pin": room.pin, "name": name, "role": role})[1]

    def seat(self, room: MP.Room, key: str, seat: int) -> None:
        self.hub.manage(room.id, self.hub.session(key)[1].id, {"action": "seat", "seat": seat})

    def table(self, **config: Any) -> tuple[MP.Room, str, str]:
        room = self.room(**config)
        a, b = self.join(room, "Ada"), self.join(room, "Bo")
        self.seat(room, a, 0)
        self.seat(room, b, 1)
        for key in (a, b):
            self.hub.ready(key, self.cmd(ready=True))
        self.hub.act(room.id, {"action": "start"})
        return room, a, b

    def deploy(self, room: MP.Room, key: str, formation: str = "classic", **extra: Any) -> dict[str, Any]:
        assert room.match
        return self.hub.deploy(key, self.cmd(match=room.match.id, formation=formation, confirmed=True, **extra))

    def a_plan(self, room: MP.Room, side: int, level: str = "veteran") -> list[dict[str, Any]]:
        assert room.match
        return R.plan_view(room.match.rules, Npc(level, 3).plan(room.match.state, side))

    def plan(self, room: MP.Room, key: str, side: int, raw: Any = None, **over: Any) -> dict[str, Any]:
        assert room.match
        return self.hub.plan(key, self.cmd(**{"match": room.match.id, "turn": room.match.turn, "plan": raw or self.a_plan(room, side), **over}))

    def shown(self, room: MP.Room, *keys: str) -> None:
        assert room.match
        for key in keys:
            self.hub.played(key, {"match": room.match.id, "turns": len(room.match.history)})

    def tick(self, seconds: float, room: MP.Room, *present: str) -> None:
        """Let time pass in steps, with the holders of ``present`` keys staying in touch."""
        end = self.clock.now + seconds
        while self.clock.now < end:
            self.clock.now = min(end, self.clock.now + 2)
            for key in present:
                self.hub.sync(key)
            with self.hub.cond:
                if room.id in self.hub.rooms:
                    self.hub.tick(room)

    def refused(self, kind: type[AppError], code: str | None, fn: Any, *args: Any, **kw: Any) -> AppError:
        with self.assertRaises(kind) as caught:
            fn(*args, **kw)
        if code is not None:
            self.assertEqual(caught.exception.code, code)
        return caught.exception


class Pins(Table):
    limits = {"join_attempts": 3, "room_attempts": 8, "pin_minutes": 5}

    def test_a_pin_has_four_unambiguous_characters_with_a_letter_and_a_digit(self) -> None:
        seen = {MP.make_pin() for _ in range(3000)}
        for pin in seen:
            self.assertRegex(pin, r"\A[A-HJKMNP-Z2-9]{4}\Z")
            self.assertRegex(pin, r"[A-Z]")
            self.assertRegex(pin, r"[0-9]")
        self.assertGreater(len(seen), 2900)

    def test_a_pin_is_never_shared_by_two_rooms(self) -> None:
        values = iter("AB23" "AB23" "CD45")
        with mock.patch.object(MP.secrets, "choice", lambda _: next(values)):
            self.assertEqual(MP.make_pin({"AB23"}), "CD45")

    def test_the_pin_is_normalised(self) -> None:
        room = self.room()
        typed = f" {room.pin[:2].lower()}-{room.pin[2:].lower()} "
        self.assertEqual(self.hub.join("10.0.0.5", {"pin": typed, "name": "Ada"})[0].status, "waiting")
        for bad in ("", "ABC", "ABCDE", "A!C2", "É2AB", None, 1234, "A" * 100):
            self.refused(BadRequest, None, self.hub.join, "10.0.0.5", {"pin": bad, "name": "X"})

    def test_expired_and_replaced_pins_admit_nobody(self) -> None:
        room = self.room()
        old = room.pin
        self.clock.now += 5 * 60
        self.refused(Forbidden, "pin_expired", self.join, room, "Ada")
        self.hub.new_pin(room.id)
        self.assertNotEqual(room.pin, old)
        self.refused(Forbidden, "pin_invalid", self.hub.join, "10.0.0.5", {"pin": old, "name": "Ada"})
        self.join(room, "Ada")

    def test_a_closed_room_takes_its_pin_with_it(self) -> None:
        room = self.room()
        self.hub.close_room(room.id)
        self.refused(Forbidden, "pin_invalid", self.hub.join, "10.0.0.5", {"pin": room.pin, "name": "Ada"})

    def test_wrong_pins_are_throttled_per_address_and_then_close_the_room(self) -> None:
        room = self.room()
        wrong = "AA22" if room.pin != "AA22" else "BB33"
        for _ in range(3):
            self.refused(Forbidden, "pin_invalid", self.hub.join, "10.0.0.5", {"pin": wrong, "name": "Eve"})
        self.refused(AppError, "too_many_attempts", self.join, room, "Eve", address="10.0.0.5")      # even the right one now
        self.join(room, "Ada", address="10.0.0.6")
        self.clock.now += 61
        self.join(room, "Late", address="10.0.0.5")
        for i in range(5):
            self.refused(Forbidden, "pin_invalid", self.hub.join, f"10.0.1.{i}", {"pin": wrong, "name": "Eve"})
        self.refused(Forbidden, "admission_closed", self.join, room, "Bo", address="10.0.2.1")
        self.assertTrue(self.hub.host_sync(room.id)["admin"]["admissionClosed"])
        self.hub.new_pin(room.id)
        self.join(room, "Bo", address="10.0.2.1")


class Admission(Table):
    def test_the_pin_alone_gives_no_seat_and_no_information(self) -> None:
        room = self.room()
        key = self.join(room, "Ada")
        snap = self.hub.sync(key)
        self.assertEqual(snap["you"]["status"], "waiting")
        self.assertEqual(set(snap), {"schema", "serverTime", "cursor", "you"})
        self.refused(Forbidden, None, self.hub.ready, key, self.cmd(ready=True))
        self.assertNotIn("Ada", json.dumps(room.saved()["config"]))
        self.assertNotIn(key, json.dumps(room.saved()))                      # only its hash is kept

    def test_host_approval_binds_the_session_to_a_seat(self) -> None:
        room = self.room()
        a, b = self.join(room, "Ada"), self.join(room, "Bo")
        self.seat(room, a, 1)
        you = self.hub.sync(a)
        self.assertEqual((you["you"]["seat"], you["room"]["pin"], you["room"]["seats"][1]["name"]), (1, room.pin, "Ada"))
        self.seat(room, b, 1)                                                # in the lobby the host can move people around
        self.assertIsNone(self.hub.sync(a)["you"]["seat"])
        self.hub.manage(room.id, self.hub.session(b)[1].id, {"action": "remove"})
        self.refused(AppError, "not_joined", self.hub.sync, b)

    def test_rejected_people_may_ask_again(self) -> None:
        room = self.room()
        key = self.join(room, "Ada")
        self.hub.manage(room.id, self.hub.session(key)[1].id, {"action": "reject"})
        self.assertEqual(self.hub.sync(key)["you"]["status"], "rejected")
        self.assertEqual(self.hub.join("10.0.0.1", {"pin": room.pin, "name": "Ada"}, key)[0].status, "waiting")

    def test_a_refresh_or_second_join_never_makes_a_second_person(self) -> None:
        room = self.room()
        key = self.join(room, "Ada")
        self.refused(Conflict, None, self.hub.join, "10.0.0.1", {"pin": room.pin, "name": "Ada2"}, key)
        self.assertEqual(len(room.people), 1)

    def test_names_are_cleaned_and_unique(self) -> None:
        room = self.room()
        p, _ = self.hub.join("10.0.0.1", {"pin": room.pin, "name": "  <b>A\u202eda\x00\n</b>  \u200b "})
        self.assertEqual(p.name, "<b>Ada</b>")                               # text, drawn as text
        self.refused(Conflict, None, self.join, room, "<B>ADA</B>")
        for bad in ("", "   ", "\u200b", "x" * 25, None, 7, ["a"]):
            self.refused(BadRequest, None, self.join, room, bad)

    def test_spectators_need_permission_and_see_only_public_state(self) -> None:
        room = self.room(spectators=False)
        self.refused(Forbidden, "admission_closed", self.join, room, "Eve", "spectator")
        self.hub.configure(room.id, {"spectators": True})
        key = self.join(room, "Eve", "spectator")
        self.hub.manage(room.id, self.hub.session(key)[1].id, {"action": "spectate"})
        self.assertEqual((self.hub.sync(key)["you"]["role"], self.hub.sync(key)["you"]["seat"]), ("spectator", None))
        self.refused(Forbidden, None, self.hub.ready, key, self.cmd(ready=True))

    def test_waiting_requests_are_bounded(self) -> None:
        room = self.room()
        for i in range(MP.WAITING_MAX):
            self.join(room, f"P{i}", address=f"10.0.0.{i}")
        self.refused(Forbidden, "admission_closed", self.join, room, "More")

    def test_rooms_do_not_reach_into_each_other(self) -> None:
        one, a, _ = self.table()
        two, c, _ = self.table()
        assert one.match and two.match
        self.refused(Conflict, "stale", self.hub.deploy, a, self.cmd(match=two.match.id, formation="classic", confirmed=True))
        self.assertEqual(self.hub.sync(a)["match"]["id"], one.match.id)
        self.assertEqual(self.hub.sync(c)["match"]["id"], two.match.id)
        self.refused(NotFound, None, self.hub.manage, two.id, self.hub.session(a)[1].id, {"action": "remove"})


class Configuration(Table):
    def test_every_supported_combination_is_accepted_and_the_others_refused(self) -> None:
        for size in R.SIZES:
            for slots in R.MATCH_MOVE_LIMITS:
                for delays in (False, True):
                    for cavalry in (False, True):
                        body = {"rules": {"size": size, "movesPerTurn": slots, "tacticalDelays": delays, "cavalry": cavalry}}
                        if cavalry and size not in R.CAVALRY_SIZES:
                            self.refused(BadRequest, None, MP.room_config, self.app, body)
                        else:
                            self.assertEqual(MP.room_config(self.app, body)["rules"]["size"], size)
        for bad in ({"rules": {"size": 10}}, {"rules": {"movesPerTurn": 7}}, {"rules": {"winPoints": 0}}, {"rules": []}, {"seats": [{"kind": "npc"}, {"kind": "npc"}]},
                    {"seats": [{"kind": "player"}]}, {"seats": [{"kind": "player"}, {"kind": "god"}]}, {"timers": {"planning": 5}}, {"timers": {"planning": True}},
                    {"onTimeout": "x"}, {"graceSeconds": 1}, {"spectators": 1}, {"seats": [{"kind": "player"}, {"kind": "npc", "level": "x"}]}):
            self.refused(BadRequest, None, MP.room_config, self.app, bad)

    def test_a_change_needs_a_new_ready_and_is_impossible_after_the_start(self) -> None:
        room = self.room()
        a, b = self.join(room, "Ada"), self.join(room, "Bo")
        self.seat(room, a, 0)
        self.refused(Conflict, None, self.hub.act, room.id, {"action": "start"})             # an empty seat
        self.seat(room, b, 1)
        self.hub.ready(a, self.cmd(ready=True))
        self.refused(Conflict, None, self.hub.act, room.id, {"action": "start"})             # somebody is not ready
        self.hub.ready(b, self.cmd(ready=True))
        self.hub.configure(room.id, {"rules": {"size": 13, "cavalry": True}})
        self.assertFalse(any(p.ready for p in room.people.values()))
        for key in (a, b):
            self.hub.ready(key, self.cmd(ready=True))
        self.hub.act(room.id, {"action": "start"})
        assert room.match
        self.assertEqual((room.match.rules.size, room.match.rules.cavalry, room.match.mode), (13, True, "player-player"))
        self.refused(Conflict, None, self.hub.configure, room.id, {"rules": {"size": 9}})
        self.refused(Conflict, None, self.hub.act, room.id, {"action": "start"})


class Secrecy(Table):
    def everything_sent_to(self, room: MP.Room, key: str | None) -> dict[str, Any]:
        return self.hub.sync(key) if key else self.hub.host_sync(room.id)

    def test_deployments_stay_hidden_until_the_first_turn_is_revealed(self) -> None:
        for size, cavalry in ((9, False), (15, True)):
            room, a, b = self.table(rules={"size": size, "cavalry": cavalry})
            eve = self.join(room, "Eve", "spectator")
            self.hub.manage(room.id, self.hub.session(eve)[1].id, {"action": "spectate"})
            army = {"scouts": 4, "cavalry": 2 if cavalry else 0}
            hidden = [self.everything_sent_to(room, k) for k in (b, eve, None)]
            before = [json.dumps({**s["match"], "deployment": 0}) for s in hidden]
            self.deploy(room, a, "flank_reinforcement", **army)
            after = [self.everything_sent_to(room, k) for k in (b, eve, None)]
            for old, new in zip(before, after):                               # nothing but the "confirmed" flag changes for the others
                self.assertEqual(old, json.dumps({**new["match"], "deployment": 0}))
                self.assertEqual(new["match"]["deployment"], {"confirmed": [True, False], "formations": None, "armies": None})
            own = self.hub.sync(a)["match"]
            self.assertEqual(sum(p["kind"] == "scout" for p in own["board"]["pieces"] if p["side"] == 0), 4)
            self.deploy(room, b, "strategos_protection")
            assert room.match
            self.assertEqual(room.stage, "planning")
            for key, side in ((a, 0), (b, 1), (eve, None), (None, None)):
                view = self.everything_sent_to(room, key)["match"]
                foes = [p for p in view["board"]["pieces"] if p["side"] != side]
                self.assertTrue(all(p["tile"] == -1 for p in foes))
                self.assertEqual(sum(p["kind"] == "scout" for p in foes), (6 if side is not None else 12))      # the placeholder army, not the real one
                self.assertEqual((view["initialPosition"], view["deployment"]["formations"], view["deployment"]["armies"]), (None, None, None))
                self.assertIsNone(view["board"]["scoringPotential"])
                text = json.dumps(view)
                self.assertNotIn("flank", text)
                self.assertNotIn("strategos_protection", text)
            self.hub.close_room(room.id)

    def test_a_plan_reaches_nobody_before_both_are_committed(self) -> None:
        room, a, b = self.table()
        self.deploy(room, a)
        self.deploy(room, b)
        assert room.match
        for _ in range(3):
            others = [self.everything_sent_to(room, k)["match"] for k in (b, None)]
            self.plan(room, a, 0)
            for old, new in zip(others, [self.everything_sent_to(room, k)["match"] for k in (b, None)]):
                self.assertEqual({**old, "planned": 0}, {**new, "planned": 0})
                self.assertEqual(new["planned"], [True, False])
                self.assertIsNone(new["ownPlan"])
            self.assertTrue(self.hub.sync(a)["match"]["ownPlan"])             # its owner can still read it after a reload
            self.refused(BadRequest, None, self.plan, room, a, 0)            # and cannot replace it
            self.plan(room, b, 1)
            for key in (a, b, None):
                view = self.everything_sent_to(room, key)["match"]
                self.assertEqual(len(view["history"][-1]["plans"]), 2)
                self.assertEqual(view["concealed"], [])
                self.assertTrue(all(p["tile"] >= 0 for p in view["board"]["pieces"] if not view["history"][-1]["slots"]))
            self.shown(room, a, b)
            if room.stage != "planning":
                break

    def test_the_host_api_of_the_games_on_this_computer_refuses_the_match(self) -> None:
        room, a, _ = self.table()
        self.deploy(room, a, "flank_reinforcement")
        assert room.match
        mid = room.match.id
        self.app.store.save_match(room.match)
        for call in (lambda: self.app.get(mid), lambda: self.app.remove(mid)):
            self.refused(Forbidden, None, call)
        self.assertNotIn(mid, [m["id"] for m in self.app.store.recent()])
        self.assertIsNone(self.app.store.latest_unfinished())

    def test_blind_feedback_does_not_depend_on_the_hidden_army(self) -> None:
        """The same first-turn plan gets the same answer whatever the opponent deployed."""
        answers = []
        for formation, scouts in (("classic", 6), ("central_concentration", 2), ("flank_reinforcement", 7)):
            room, a, b = self.table()
            self.deploy(room, a)
            self.deploy(room, b, formation, scouts=scouts)
            assert room.match
            tries = []
            rng = random.Random(5)
            for _ in range(400):
                raw = [{"piece": f"A{rng.randint(1, 9)}", "to": [rng.randrange(3), rng.randrange(9)]} for _ in range(rng.randint(1, 5))]
                try:
                    with self.hub.cond:
                        R.validate_plan(room.match.state, 0, R.parse_plan(room.match.state, 0, raw))
                    tries.append("ok")
                except R.RuleError as exc:
                    tries.append(exc.message)
            answers.append(tries)
            self.hub.close_room(room.id)
        self.assertGreater(len(set(answers[0])), 2)
        self.assertEqual(answers[0], answers[1])
        self.assertEqual(answers[0], answers[2])

    def test_a_computer_seat_plans_from_what_it_may_know(self) -> None:
        room, a, b = self.table()
        self.deploy(room, a, "flank_reinforcement", scouts=2)
        self.deploy(room, b)
        self.plan(room, a, 0)
        assert room.match
        seen = room.match.observation(1)
        cap = room.match.rules.capacity
        self.assertEqual(seen.state.pos[:cap], R.formation_tiles(room.match.rules, 0, "classic", R.CLASSIC_ARMY))
        self.assertNotEqual(seen.state.pos[:cap], room.match.state.pos[:cap])
        self.assertEqual(seen.state.pos[cap:], room.match.state.pos[cap:])
        self.assertEqual((seen.plans, seen.deployments, seen.army_choices), ([None, None], [None, None], [None, None]))
        seen.state.pos[0] = 40
        self.assertNotEqual(room.match.state.pos[0], 40)

    def test_a_turn_paused_for_the_secret_choice_keeps_the_later_orders_secret(self) -> None:
        room, a, b = self.table(rules={"movesPerTurn": 5})
        self.deploy(room, a)
        self.deploy(room, b)
        m = room.match
        assert m
        # The two Strategoi step onto one tile in the first slot; every other order comes after that.
        size, cap = 9, 9
        s0, s1 = R.strategos_of(0, cap), R.strategos_of(1, cap)
        for p in range(2 * cap):
            m.state.pos[p] = -1
        start = {s0: 3 * size + 4, s1: 5 * size + 4, 0: 0, 1: 2, 9: 80, 10: 78}
        m.state = R.State(m.rules, [start.get(p, -1) for p in range(18)])
        m.initial_pos = list(m.state.pos)
        meet = 4 * size + 4
        ids = lambda *moves: [{"piece": R.piece_id(p, cap), "to": list(divmod(t, size))} for p, t in moves]                   # noqa: E731
        self.plan(room, a, 0, ids((s0, meet), (0, 9), (1, 11)))
        self.plan(room, b, 1, ids((s1, meet), (9, 71), (10, 69)))
        self.assertEqual(m.phase, "choice")
        for key in (a, b, None):
            view = self.everything_sent_to(room, key)["match"]
            self.assertEqual([len(p) for p in view["history"][-1]["plans"]], [1, 1])
        self.shown(room, a, b)
        self.assertEqual(room.stage, "choice")
        choose = lambda key, what: self.hub.choose(key, self.cmd(match=m.id, turn=m.turn, choice=what))    # noqa: E731
        choose(a, "continue")
        seen = self.everything_sent_to(room, b)
        self.assertNotIn('"continue"', json.dumps(seen))
        self.assertEqual(seen["match"]["needsChoice"], [False, True])
        choose(b, "continue")
        late = self.hub.sync(b, after=1, turns=1, match=m.id)["match"]                                      # a client that has the unfinished turn gets it again, complete
        self.assertEqual([len(p) for p in late["history"][0]["plans"]], [3, 3])
        self.assertEqual(late["history"][0]["choices"], ["continue", "continue"])


class Commands(Table):
    def test_a_repeated_command_runs_once(self) -> None:
        room, a, b = self.table()
        assert room.match
        body = self.cmd(match=room.match.id, formation="classic", confirmed=True)
        first = self.hub.deploy(a, body)
        again = self.hub.deploy(a, body)
        self.assertEqual((first["duplicate"], again["duplicate"], again["cursor"]), (False, True, first["cursor"]))
        self.refused(Conflict, None, self.hub.ready, a, {**body, "ready": True})             # the id belongs to another command
        self.deploy(room, b)
        plan = self.cmd(match=room.match.id, turn=1, plan=self.a_plan(room, 0))
        self.hub.plan(a, plan)
        self.plan(room, b, 1)
        self.assertEqual(len(room.match.history), 1)
        self.assertTrue(self.hub.plan(a, plan)["duplicate"])                                 # repeated after the turn: no second turn
        self.assertEqual((len(room.match.history), room.match.plans), (1, [None, None]))
        for bad in (None, "", "short", "x" * 65, "has space", 12345678):
            self.refused(BadRequest, None, self.hub.ready, a, {"command": bad, "ready": True})

    def test_stale_and_misdirected_commands_are_refused(self) -> None:
        room, a, b = self.table()
        assert room.match
        self.refused(Conflict, "stale", self.plan, room, a, 0, [])                           # still deploying
        self.deploy(room, a)
        self.deploy(room, b)
        self.refused(Conflict, "stale", self.deploy, room, a)
        self.refused(Conflict, "stale", self.plan, room, a, 0, turn=2)
        self.refused(Conflict, "stale", self.plan, room, a, 0, match="another")
        self.refused(BadRequest, None, self.plan, room, a, 0, self.a_plan(room, 1))          # somebody else's pieces
        self.assertEqual(room.match.plans, [None, None])

    def test_the_seat_comes_from_the_session_not_from_the_request(self) -> None:
        room, a, b = self.table()
        self.deploy(room, a, side=1, seat=1)
        assert room.match
        self.assertEqual([d is not None for d in room.match.deployments], [True, False])

    def test_two_plans_at_once_resolve_one_turn(self) -> None:
        room, a, b = self.table()
        self.deploy(room, a)
        self.deploy(room, b)
        assert room.match
        plans = [self.cmd(match=room.match.id, turn=1, plan=self.a_plan(room, s)) for s in (0, 1)]
        gate = threading.Barrier(8)

        def send(i: int) -> None:
            gate.wait()
            self.hub.plan((a, b)[i % 2], plans[i % 2])
        threads = [threading.Thread(target=send, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(room.match.history), 1)

    def test_illegal_transitions_are_impossible(self) -> None:
        for stage, allowed in MP.TRANSITIONS.items():
            for target in MP.TRANSITIONS:
                room = MP.Room("r", {}, 0)
                room.stage = stage
                if target in allowed:
                    room.to(target)
                else:
                    self.refused(Conflict, None, room.to, target)

    def test_a_whole_match_gives_the_same_result_as_the_rules_alone(self) -> None:
        for size, slots, delays, cavalry in ((9, 5, False, False), (9, 3, True, False), (11, 6, True, False), (13, 4, True, True), (15, 6, False, True)):
            room, a, b = self.table(rules={"size": size, "movesPerTurn": slots, "tacticalDelays": delays, "cavalry": cavalry, "maxTurns": 12})
            army = {"scouts": 5, "cavalry": 1} if cavalry else {"scouts": 6}
            self.deploy(room, a, "central_concentration", **army)
            self.deploy(room, b, "classic", **army)
            m = room.match
            assert m
            alone = Match("alone", "player-player", m.rules, [{"kind": "player"}, {"kind": "player"}], m.seed)
            alone.state = m.state.copy()
            for _ in range(20):
                if room.stage == "complete":
                    break
                if room.stage == "choice":
                    for key in (a, b):
                        self.hub.choose(key, self.cmd(match=m.id, turn=m.turn, choice="continue"))
                    for s in (0, 1):
                        alone.submit_choice(s, "continue")
                else:
                    plans = [Npc("veteran", s).plan(m.state, s) for s in (0, 1)]
                    for s in (0, 1):
                        alone.submit_plan(s, plans[s])
                    alone.resolve()
                    self.plan(room, b, 1, R.plan_view(m.rules, plans[1]))
                    self.plan(room, a, 0, R.plan_view(m.rules, plans[0]))
                self.assertEqual(alone.state.pos, m.state.pos)
                self.shown(room, a, b)
            self.assertEqual(room.stage, "complete")
            assert alone.outcome and m.outcome
            self.assertEqual(alone.outcome.view(), m.outcome.view())
            self.assertEqual(self.app.get(m.id).outcome.view(), m.outcome.view())                 # type: ignore[union-attr]   # finished: now an ordinary replay
            self.hub.close_room(room.id)


class Time(Table):
    limits = {"session_hours": 1, "idle_hours": 2}

    def test_deadlines_come_from_the_server_and_apply_the_policy(self) -> None:
        room, a, b = self.table(timers={"deployment": 60, "planning": 30}, onTimeout="assist")
        self.assertEqual(self.hub.sync(a)["room"]["deadline"], round((self.clock.now + 60) * 1000))
        self.deploy(room, a, "flank_reinforcement")
        self.tick(61, room, a, b)
        assert room.match
        self.assertEqual((room.stage, list(room.match.state.formations)), ("planning", ["flank_reinforcement", "classic"]))
        self.plan(room, b, 1)
        self.tick(31, room, a, b)
        self.assertEqual(len(room.match.history), 1)
        self.assertIn("timeout", [e["type"] for e in room.events])

    def test_running_out_of_time_can_forfeit(self) -> None:
        room, a, b = self.table(timers={"planning": 30}, onTimeout="forfeit")
        self.deploy(room, a)
        self.deploy(room, b)
        self.plan(room, a, 0)
        self.tick(31, room, a, b)
        assert room.match and room.match.outcome
        self.assertEqual((room.stage, room.match.outcome.winner, room.match.outcome.reason), ("complete", 0, "timeout"))
        self.assertTrue(self.app.get(room.match.id).over)

    def test_without_a_policy_the_clock_only_reminds(self) -> None:
        room, a, b = self.table(timers={"deployment": 15}, onTimeout="wait")
        self.tick(60, room, a, b)
        self.assertEqual((room.stage, [e["type"] for e in room.events].count("timeout")), ("deployment", 1))
        self.deploy(room, a)

    def test_leaving_pauses_and_coming_back_resumes_with_the_time_that_was_left(self) -> None:
        room, a, b = self.table(timers={"planning": 300}, graceSeconds=20)
        self.deploy(room, a)
        self.deploy(room, b)
        self.plan(room, a, 0)
        self.tick(40, room, a)
        self.assertEqual(self.hub.sync(a)["room"]["paused"]["reason"], "disconnected")
        self.refused(Conflict, "paused", self.plan, room, b, 1)
        self.tick(600, room, a)
        self.assertIsNotNone(room.paused)
        assert room.match
        kept = list(room.match.plans[0] or [])
        self.tick(4, room, a, b)
        self.assertIsNone(room.paused)
        self.assertEqual(room.match.plans[0], kept)                           # a commitment survives, unchanged
        self.assertGreater(room.deadline, self.clock.now + 200)              # type: ignore[arg-type]
        self.refused(BadRequest, None, self.plan, room, a, 0)
        self.plan(room, b, 1)
        self.assertEqual(len(room.match.history), 1)

    def test_an_absent_player_can_forfeit_but_not_both(self) -> None:
        room, a, b = self.table(graceSeconds=10, onDisconnect="forfeit")
        self.tick(20, room, a)
        assert room.match and room.match.outcome
        self.assertEqual((room.match.outcome.winner, room.match.outcome.reason), (0, "abandoned"))
        self.assertFalse(room.match.deployed)
        self.assertEqual(self.hub.sync(b)["match"]["concealed"], [0])          # nothing was ever revealed
        room, a, b = self.table(graceSeconds=10, onDisconnect="forfeit")
        self.tick(20, room)
        self.assertEqual((room.stage, room.paused["reason"]), ("deployment", "disconnected"))      # type: ignore[index]

    def test_takeover_only_when_the_host_chose_it_and_the_player_gets_the_seat_back(self) -> None:
        room, a, b = self.table(graceSeconds=10, onDisconnect="takeover")
        self.deploy(room, a)
        self.tick(20, room, a)
        self.settle(room, lambda: room.stage == "planning")
        self.assertTrue(room.autopilot[1])
        self.assertTrue(self.hub.sync(a)["room"]["seats"][1]["autopilot"])
        assert room.match
        self.plan(room, a, 0)
        self.settle(room, lambda: len(room.match.history) == 1)              # type: ignore[union-attr]
        self.shown(room, a)
        self.tick(4, room, a, b)
        self.assertFalse(room.autopilot[1])

    def settle(self, room: MP.Room, done: Any, seconds: float = 20) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            with self.hub.cond:
                self.hub.tick(room)
                if done():
                    return
            time.sleep(0.01)
        self.fail(f"nothing happened (stage {room.stage}, jobs {room.jobs})")

    def test_playback_waits_for_the_players_but_not_for_ever(self) -> None:
        room, a, b = self.table()
        self.deploy(room, a)
        self.deploy(room, b)
        self.plan(room, a, 0)
        self.plan(room, b, 1)
        self.assertEqual(room.stage, "playback")
        self.refused(Conflict, "stale", self.plan, room, a, 0)
        self.shown(room, a)
        self.assertEqual(room.stage, "playback")
        self.tick(25, room, a, b)
        self.assertEqual(room.stage, "planning")

    def test_sessions_and_rooms_expire(self) -> None:
        room = self.room()
        key = self.join(room, "Ada")
        self.seat(room, key, 0)
        self.clock.now += 3600
        self.refused(AppError, "not_joined", self.hub.sync, key)
        self.assertEqual(room.people, {})
        self.tick(2 * 3600 + 10, room)
        self.assertNotIn(room.id, self.hub.rooms)

    def test_requests_of_people_who_left_disappear(self) -> None:
        room = self.room()
        self.join(room, "Ada")
        self.tick(200, room)
        self.assertEqual(room.people, {})


class HostControls(Table):
    def test_pause_resume_forfeit_and_reseat(self) -> None:
        room, a, b = self.table(graceSeconds=10)
        self.hub.act(room.id, {"action": "pause"})
        self.refused(Conflict, "paused", self.deploy, room, a)
        self.tick(4, room, a, b)
        self.assertEqual(room.paused["reason"], "host")                      # type: ignore[index]   # only the host lifts the host's pause
        self.hub.act(room.id, {"action": "resume"})
        self.deploy(room, a, "flank_reinforcement")
        self.refused(Conflict, None, self.hub.act, room.id, {"action": "forfeit", "seat": 1})        # a connected player cannot be declared gone
        thief = self.join(room, "Bo2", address="192.168.1.99")
        self.refused(Conflict, None, self.seat, room, thief, 1)
        self.tick(20, room, a, thief)
        self.seat(room, thief, 1)                                            # their phone died: the host gives the seat to their new one
        self.refused(AppError, "not_joined", self.hub.sync, b)              # and the lost session is worth nothing
        self.assertIsNone(room.paused)
        self.deploy(room, thief)
        self.assertEqual(room.stage, "planning")

    def test_removing_a_player_pauses_until_the_seat_is_filled(self) -> None:
        room, a, b = self.table()
        self.hub.manage(room.id, self.hub.session(b)[1].id, {"action": "remove"})
        self.assertEqual(room.paused["reason"], "vacant")                    # type: ignore[index]
        self.refused(Conflict, None, self.hub.act, room.id, {"action": "resume"})
        self.hub.act(room.id, {"action": "forfeit", "seat": 1})
        self.assertEqual(room.stage, "complete")

    def test_rematch_keeps_the_people_and_can_swap_sides(self) -> None:
        room, a, b = self.table()
        assert room.match
        first = room.match.id
        self.hub.resign(a, self.cmd(match=first))
        self.assertEqual(room.stage, "complete")
        self.hub.act(room.id, {"action": "rematch", "swap": True})
        self.assertEqual((room.stage, self.hub.sync(a)["you"]["seat"], self.hub.sync(b)["you"]["ready"]), ("lobby", 1, False))
        for key in (a, b):
            self.hub.ready(key, self.cmd(ready=True))
        self.hub.act(room.id, {"action": "start"})
        assert room.match
        self.assertNotEqual(room.match.id, first)
        self.refused(Conflict, "stale", self.hub.resign, a, self.cmd(match=first))
        self.assertEqual(room.number, 2)

    def test_ending_a_match_leaves_no_result(self) -> None:
        room, a, b = self.table()
        self.deploy(room, a)
        self.deploy(room, b)
        self.plan(room, a, 0)
        self.plan(room, b, 1)
        assert room.match
        self.hub.close_room(room.id)
        self.assertEqual(self.app.get(room.match.id).outcome.reason, "terminated")      # type: ignore[union-attr]
        self.assertEqual(self.app.store.scoreboard()["games"], 0)
        self.assertEqual(self.app.store.open_rooms(), [])

    def test_the_admin_view_shows_commitments_as_flags_only(self) -> None:
        room, a, _ = self.table()
        self.deploy(room, a, "flank_reinforcement")
        out = self.hub.host_sync(room.id)
        self.assertEqual([s["committed"] for s in out["room"]["seats"]], [True, False])
        self.assertNotIn("flank", json.dumps(out))
        self.assertEqual({k for p in out["admin"]["people"] for k in p}, {"id", "name", "role", "status", "seat", "ready", "connected", "joined", "remote", "warning"})


class Sync(Table):
    def test_events_arrive_in_order_and_once(self) -> None:
        room, a, b = self.table()
        first = self.hub.sync(b)
        self.deploy(room, a)
        self.deploy(room, b)
        second = self.hub.sync(b, after=first["cursor"], match=first["match"]["id"])
        ids = [e["id"] for e in second["events"]]
        self.assertEqual([e["type"] for e in second["events"]], ["committed", "committed", "deployed"])
        self.assertEqual(ids, sorted(ids))
        self.assertFalse(second["resync"])
        self.assertTrue(self.hub.sync(b, after=second["cursor"], match=first["match"]["id"])["unchanged"])
        self.assertTrue(self.hub.sync(b, after=second["cursor"] + 500)["resync"])               # a cursor from another time

    def test_a_waiting_client_is_woken_by_the_change(self) -> None:
        room, a, b = self.table()
        cursor = self.hub.sync(b)["cursor"]
        got: list[Any] = []
        t = threading.Thread(target=lambda: got.append((self.hub.sync(b, after=cursor, wait=10), time.monotonic())))
        t.start()
        time.sleep(0.15)
        sent = time.monotonic()
        self.deploy(room, a)
        t.join(5)
        self.assertLess(got[0][1] - sent, 1.0)
        self.assertEqual(got[0][0]["room"]["seats"][0]["committed"], True)

    def test_host_only_events_stay_with_the_host(self) -> None:
        room, a, _ = self.table()
        cursor = self.hub.sync(a)["cursor"]
        self.join(room, "Secret Name")
        self.assertNotIn("Secret Name", json.dumps(self.hub.sync(a, after=cursor)))
        self.assertIn("Secret Name", json.dumps(self.hub.host_sync(room.id, after=cursor)["events"]))


class Recovery(Table):
    def restart(self) -> None:
        """Chronos ends without a goodbye (what is on disk is what there is) and starts again."""
        self.app.store.db.conn.commit() if self.app.store.db.conn.in_transaction else None
        self.app.hub.rooms.clear()
        self.app.close()
        self.app = self.start()
        self.hub = self.app.hub

    def test_seats_commitments_and_turns_survive_a_restart(self) -> None:
        room, a, b = self.table()
        self.deploy(room, a, "flank_reinforcement")
        self.restart()
        self.assertEqual([r["id"] for r in self.hub.overview()["recoverable"]], [room.id])
        self.refused(AppError, "not_joined", self.hub.sync, a)              # nothing is hosted again by itself
        room = self.hub.recover(room.id)
        assert room.match
        self.assertEqual((room.stage, room.paused["reason"]), ("deployment", "recovered"))          # type: ignore[index]
        self.tick(4, room, a)
        self.assertIsNotNone(room.paused)
        self.tick(4, room, a, b)
        self.assertIsNone(room.paused)
        self.refused(BadRequest, None, self.deploy, room, a)                # still committed
        self.deploy(room, b)
        self.assertEqual(room.match.state.formations[0], "flank_reinforcement")
        self.plan(room, a, 0)
        mine = list(room.match.plans[0] or [])
        self.restart()
        room = self.hub.recover(room.id)
        assert room.match
        self.assertEqual(room.match.plans, [mine, None])
        self.tick(4, room, a, b)
        self.plan(room, b, 1)
        self.assertEqual(len(room.match.history), 1)

    def test_a_crash_between_commitment_and_result_resolves_the_turn_once(self) -> None:
        room, a, b = self.table()
        self.deploy(room, a)
        self.deploy(room, b)
        m = room.match
        assert m
        m.submit_plan(0, Npc("veteran", 1).plan(m.state, 0))
        m.submit_plan(1, Npc("veteran", 1).plan(m.state, 1))
        self.app.store.save_match(m)
        self.restart()
        room = self.hub.recover(room.id)
        self.tick(6, room, a, b)
        assert room.match
        self.assertEqual(len(room.match.history), 1)

    def test_expired_sessions_do_not_come_back(self) -> None:
        room, a, b = self.table()
        self.restart()
        self.clock.now += 13 * 3600
        room = self.hub.recover(room.id)
        self.refused(AppError, "not_joined", self.hub.sync, a)
        self.tick(4, room)
        self.assertIsNotNone(room.paused)

    def test_damaged_rooms_are_moved_aside_and_reported(self) -> None:
        for damage in ("{", '{"schema": "other"}', None, "seat", "match", "plans"):
            room, a, b = self.table()
            self.deploy(room, a)
            self.deploy(room, b)
            self.plan(room, a, 0)
            assert room.match
            db = self.app.store.db
            doc = json.loads(db.scalar("SELECT doc FROM rooms WHERE id = ?", (room.id,)))
            if damage == "seat":
                doc["people"][1]["seat"] = doc["people"][0]["seat"]
                damage = json.dumps(doc)
            if damage == "match":
                db.execute("DELETE FROM matches WHERE id = ?", (room.match.id,))
            elif damage == "plans":
                saved = room.match.to_json()
                saved["plans"][0] = [[0, 80]]
                db.execute("UPDATE matches SET doc = ? WHERE id = ?", (json.dumps(saved), room.match.id))
            else:
                db.execute("UPDATE rooms SET doc = ? WHERE id = ?", (damage or "null", room.id))
            self.restart()
            self.assertEqual(len(self.hub.recoverable()), 1)
            error = self.refused(BadRequest, None, self.hub.recover, room.id)
            self.assertIn("cannot be restored", error.message)
            self.assertEqual(self.hub.recoverable(), [])
            self.assertEqual(self.app.store.quarantined("room")[-1]["key"], room.id)

    def test_a_full_disk_does_not_stop_the_match_and_is_reported(self) -> None:
        room, a, b = self.table()
        with mock.patch.object(self.app.store, "save_match", side_effect=sqlite3.OperationalError("database or disk is full")):
            self.deploy(room, a)
            self.assertIn("space", self.hub.host_sync(room.id)["admin"]["unsaved"])
        self.tick(8, room, a, b)
        self.assertIsNone(self.hub.host_sync(room.id)["admin"]["unsaved"])
        saved = self.app.store.load_match(room.match.id)                     # type: ignore[union-attr]
        self.assertIsNotNone(saved.deployments[0])                           # type: ignore[union-attr]


class ComputerSeats(Table):
    limits = {"ai_timeout_s": 2}
    settle = Time.settle

    def solo(self, **config: Any) -> tuple[MP.Room, str]:
        room = self.room(seats=[{"kind": "player"}, {"kind": "npc", "level": "veteran"}], **config)
        a = self.join(room, "Ada")
        self.seat(room, a, 0)
        self.hub.ready(a, self.cmd(ready=True))
        self.hub.act(room.id, {"action": "start"})
        return room, a

    def test_a_scripted_opponent_plays_a_hosted_match(self) -> None:
        room, a = self.solo()
        self.deploy(room, a)
        self.settle(room, lambda: room.stage == "planning")
        self.plan(room, a, 0)
        self.settle(room, lambda: room.stage == "playback")
        assert room.match
        self.assertEqual(room.match.mode, "player-npc")

    def test_a_player_that_never_answers_is_replaced_for_the_turn_and_reported(self) -> None:
        room, a = self.solo()
        self.deploy(room, a)
        self.settle(room, lambda: room.stage == "planning" and room.committed(1))
        release = threading.Event()
        self.addCleanup(release.set)
        real, calls = self.app.hosted_decision, []

        def stuck(view: Match, side: int) -> Any:
            calls.append(1)
            if len(calls) == 1:
                release.wait(20)
            return real(view, side)
        with mock.patch.object(self.app, "hosted_decision", stuck):
            self.plan(room, a, 0)
            self.shown(room, a)                                              # the second turn starts; its thinking hangs
            self.settle(room, lambda: len(calls) == 1)
            started = time.monotonic()
            self.hub.sync(a)                                                 # and nobody has to wait for it
            self.assertLess(time.monotonic() - started, 0.5)
            self.clock.now += 3
            self.settle(room, lambda: room.committed(1))
            release.set()
        time.sleep(0.05)
        self.assertEqual([e["why"] for e in room.events if e["type"] == "fallback"], ["timeout"])
        self.plan(room, a, 0)
        assert room.match
        self.assertEqual(len(room.match.history), 2)
        self.assertEqual([d.get("fallback") for d in room.match.decisions if d["turn"] == 2], ["timeout"])

    def test_a_failing_or_illegal_decision_falls_back(self) -> None:
        room, a = self.solo()
        self.deploy(room, a)
        self.settle(room, lambda: room.stage == "planning" and room.committed(1))
        real, calls = self.app.hosted_decision, []

        def broken(view: Match, side: int) -> Any:
            calls.append(1)
            if len(calls) == 1:
                raise ZeroDivisionError
            return real(view, side) if len(calls) != 3 else ([(0, 0)], None)
        with mock.patch.object(self.app, "hosted_decision", broken):
            for _ in range(2):
                self.plan(room, a, 0)
                self.shown(room, a)
                self.settle(room, lambda: room.committed(1) or room.stage != "planning")
        self.assertEqual([e["why"] for e in room.events if e["type"] == "fallback"], ["ZeroDivisionError", "RuleError"])

    def test_advice_is_off_unless_the_host_allows_it(self) -> None:
        room, a, b = self.table()
        self.deploy(room, a)
        self.deploy(room, b)
        assert room.match
        self.refused(Forbidden, None, self.hub.advice, a, {"match": room.match.id, "turn": 1})


if __name__ == "__main__":
    unittest.main()
