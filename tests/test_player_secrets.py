"""What the SLAI player is thinking is nobody's business until it is history: ``/api/slai`` (which the host of a multiplayer room reads while playing against it) is polled in
every phase of a solo game and of a hosted match. And a plan that came too late is neither shown as SLAI's nor paid for."""
from __future__ import annotations

import json
import random
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from applications.chronos import rules as R
from applications.chronos.app import ChronosApp
from applications.chronos.bridge import SlaiBridge
from applications.chronos.heur import classify_plan, random_plan
from applications.chronos.match import Match, seats_for
from applications.chronos.npc import Npc
from applications.chronos.tests import test_multiplayer as MT
from applications.chronos.tests.support import ROOT, make_brain


@unittest.skipIf(ROOT is None, "needs the SLAI checkout")
class Solo(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.app = ChronosApp(MT.settings(Path(self.tmp.name)), ROOT, bridge=SlaiBridge(enabled=()), start_agents=False)

    def tearDown(self) -> None:
        self.app.close()
        self.tmp.cleanup()

    def test_nothing_is_shown_before_it_is_revealed(self) -> None:
        app = self.app
        m = app.new_match({"mode": "player-slai", "side": 0, "size": 9})
        status = app.brain.status()                                                    # SLAI has deployed, the person has not
        self.assertEqual((m.phase, status["deployment"], status["last"]), ("deployment", {}, {}))
        app.human_deployment(m, 0, {"formation": "classic", "confirmed": True})
        rng = random.Random(4)
        for turn in range(1, 5):
            if m.over:
                break
            advice = app.advice(m, 0)                                                   # advice is for the person who asked, not for the status
            self.assertEqual(advice["explanation"]["learner"]["used"], False)
            last = app.brain.status()["last"]
            self.assertEqual(last.get("turn", 0), turn - 1)
            self.assertNotEqual(last.get("side"), 0)
            app.human_plan(m, 0, R.plan_view(m.rules, random_plan(m.state, 0, rng, 4)))
            self.assertEqual(app.brain.status()["last"]["turn"], turn)
            self.assertEqual(app.brain.status()["deployment"][1]["formation"], m.state.formations[1])
        self.assertEqual(app.brain.sealed_deployment, {})

    def test_a_turn_paused_for_the_secret_choice_is_not_history_yet(self) -> None:
        """Both Strategoi fell in the middle of a turn: what is left of SLAI's plan is still secret, and SLAI learns only from what has been played of the other's."""
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            brain, _ = make_brain(Path(d), learning="evaluate", samples=4, per_style=1)
            cap, S = 9, 4
            m = Match("pause", "player-slai", R.Rules(), seats_for("player-slai"))
            own, foe = [-1] * 9, [-1] * 9
            own[S], own[0], own[8] = 4 * 9 + 2, 5 * 9 + 6, 8 * 9 + 0                    # each Strategos stands one step from an enemy Scout
            foe[S], foe[0], foe[8] = 4 * 9 + 6, 3 * 9 + 2, 0
            m.state = R.State(R.Rules(), own + foe, 1)
            plan, _ = brain.decide_plan(m, 1)
            mine = [(0, 4 * 9 + 6), (8, 7 * 9 + 0), (S, 4 * 9 + 1)]
            theirs = [(cap + 0, 4 * 9 + 2), (cap + 8, 1 * 9 + 0), (cap + S, 4 * 9 + 7)]
            brain.sealed[(m.id, 1)]["plan"] = theirs                                    # the test decides what SLAI plays
            m.submit_plan(0, mine)
            m.submit_plan(1, theirs)
            record = m.resolve()
            self.assertEqual(m.phase, "choice")
            with mock.patch("applications.chronos.opponent.OpponentModel.observe", return_value="hunt") as read:
                brain.observe(m, record)
            self.assertEqual(read.call_args.args[2], mine[:1])
            self.assertEqual(brain.status()["last"], {})
            m.submit_choice(0, R.STOP)
            m.submit_choice(1, R.CONTINUE)
            brain.finish(m)
            self.assertEqual(brain.status()["last"]["turn"], 1)


@unittest.skipIf(ROOT is None, "needs the SLAI checkout")
class Hosted(MT.Table):
    limits = {"ai_timeout_s": 2}
    settle = MT.Time.settle

    def start(self) -> ChronosApp:
        app = ChronosApp(MT.settings(Path(self.tmp.name), **self.limits), ROOT, bridge=SlaiBridge(enabled=()), start_agents=False)
        self.addCleanup(app.close)
        app.hub.clock = self.clock
        app.hub._start_ticker = lambda: None                                # type: ignore[method-assign]
        return app

    def begin(self) -> tuple[Any, str]:
        room = self.room(seats=[{"kind": "player"}, {"kind": "slai"}])
        key = self.join(room, "Ada")
        self.seat(room, key, 0)
        self.hub.ready(key, self.cmd(ready=True))
        self.hub.act(room.id, {"action": "start"})
        return room, key

    def quiet(self) -> dict[str, Any]:
        """The status once the thinking thread has nothing left to do."""
        self.hub.thinker.submit(lambda: None).result(30)
        return self.app.brain.status()

    def test_the_host_learns_nothing_early(self) -> None:
        room, key = self.begin()
        self.settle(room, lambda: room.committed(1))
        self.assertEqual((self.quiet()["deployment"], self.quiet()["last"]), ({}, {}))
        self.deploy(room, key)
        self.settle(room, lambda: room.stage == "planning" and room.committed(1))
        status = self.quiet()                                                # the first turn is blind: SLAI has planned it, and its army is still a secret
        self.assertEqual((status["deployment"], status["last"]), ({}, {}))
        self.plan(room, key, 0)
        assert room.match
        self.assertEqual(self.quiet()["last"]["turn"], 1)
        self.assertEqual(self.quiet()["deployment"][1]["formation"], room.match.state.formations[1])
        self.shown(room, key)
        self.settle(room, lambda: room.stage == "planning" and room.committed(1))
        self.assertEqual(self.quiet()["last"]["turn"], 1)                    # the second plan is locked in and not shown
        self.assertNotIn('"turn": 2', json.dumps(self.quiet()["last"]))

    def test_a_late_plan_is_not_paid_for_or_shown(self) -> None:
        self.app.learner.set_mode("train")
        room, key = self.begin()
        self.deploy(room, key)
        self.settle(room, lambda: room.stage == "planning" and room.committed(1))
        release, real, calls = threading.Event(), self.app.hosted_decision, []
        self.addCleanup(release.set)

        def slow(view: Match, side: int) -> Any:
            calls.append(1)
            out = real(view, side)                                           # SLAI has decided (and the learner has recorded it), but the answer does not arrive in time
            if len(calls) == 1:
                release.wait(30)
            return out
        with mock.patch.object(self.app, "hosted_decision", slow):
            self.plan(room, key, 0)
            self.shown(room, key)
            self.settle(room, lambda: len(calls) == 1)
            until = threading.Event()
            for _ in range(400):
                if (room.match.id, 1) in self.app.brain.sealed and self.app.brain.sealed[(room.match.id, 1)]["explanation"]["turn"] == 2:
                    break
                until.wait(0.05)
            self.clock.now += 3
            self.settle(room, lambda: room.committed(1))
        assert room.match
        other = next(s for s in ("guard", "hunt") if s != self.app.brain.sealed[(room.match.id, 1)]["explanation"]["learnerChose"])
        with mock.patch("applications.chronos.brain.classify_plan", return_value=other), \
                mock.patch.object(self.app.learner, "executed", wraps=self.app.learner.executed) as told:
            self.plan(room, key, 0)
            release.set()
            status = self.quiet()
        self.assertEqual((status["last"]["turn"], status["stats"]["late"]), (1, 1))
        self.assertEqual([(c.args[1]["id"], c.args[2]) for c in told.call_args_list][:1], [(f"{room.match.id}:1:2:style", other)])


@unittest.skipIf(ROOT is None, "needs the SLAI checkout")
class Late(unittest.TestCase):
    def test_the_style_really_played_is_what_the_learner_is_told(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            brain, _ = make_brain(Path(d), learning="train", samples=4, per_style=1)
            m = Match("late", "slai-slai", R.Rules(), seats_for("slai-slai"))
            brain.decide_plan(m, 0)
            played = [Npc("veteran", 5).plan(m.state, 0), Npc("veteran", 6).plan(m.state, 1)]      # another player's plans were used for both seats
            before = m.state.copy()
            m.submit_plan(0, played[0])
            m.submit_plan(1, played[1])
            with mock.patch.object(brain.learner, "replaced") as told:
                brain.observe(m, m.resolve())
            told.assert_called_once_with(("late", 0), 1, classify_plan(before, 0, played[0]))
            self.assertEqual((brain.stats["late"], brain.last), (1, {}))


if __name__ == "__main__":
    unittest.main()
