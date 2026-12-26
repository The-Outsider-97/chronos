"""The council with the *real* SLAI agents: each of them decides something, from public facts only, and leaves no trace of a decision that was not played.

The agents are loaded once for the module (about ten seconds). Where one cannot be built, for want of a package, its tests are skipped with the reason: no stand-in takes its place."""
from __future__ import annotations

import json
import random
import tempfile
import unittest
from pathlib import Path

from applications.chronos import campaign as C
from applications.chronos import foresight as F
from applications.chronos import rules as R
from applications.chronos.bridge import PLAYING, SlaiBridge
from applications.chronos.council import ADVISERS, PROMOTED_SHARE, SHARES, TUNING, Council, CouncilRecord, InvalidRecord, learn, shares
from applications.chronos.heur import Ctx, STYLES, compose_plan, random_plan, situation
from applications.chronos.match import Match, seats_for
from applications.chronos.npc import Npc
from applications.chronos.opponent import ARM_NAMES, InvalidModel, OpponentModel
from applications.chronos.rules import Rules, State
from applications.chronos.tests.support import ROOT, make_brain
from applications.chronos.tuning import load_deployments, load_matchups

BRIDGE: SlaiBridge | None = None
RUSH, HOLD, HUNT = (STYLES.index(s) for s in ("core_rush", "core_hold", "hunt"))


def setUpModule() -> None:
    global BRIDGE
    if ROOT is not None:
        BRIDGE = SlaiBridge(enabled=PLAYING).start()


def tearDownModule() -> None:
    if BRIDGE is not None:
        BRIDGE.close()


class RealAgents(unittest.TestCase):
    needs: tuple[str, ...] = PLAYING

    def setUp(self) -> None:
        if BRIDGE is None:
            self.skipTest("needs the SLAI checkout")
        for key in self.needs:
            if not BRIDGE.usable(key):
                self.skipTest(f"{key}: {BRIDGE.stages[key].error or BRIDGE.stages[key].last_error}")
        self.council = Council(BRIDGE, lambda: 20.0)


class Prediction(RealAgents):
    needs = ("prediction",)

    def ask(self, labels: list[int], codes: list[int] | None = None, situation: int = 2) -> dict:
        record = CouncilRecord(history=[(0, s, c) for s, c in zip(labels, codes or [2] * len(labels))])
        out, how = self.council.forecast(record, situation, [1 / 7] * 7)
        self.assertTrue(how.startswith("real"), how)
        self.assertAlmostEqual(sum(out["p"]), 1.0)
        self.assertGreater(min(out["p"]), 0.0)                                           # nothing is ever ruled out
        return out

    def test_a_pattern_is_seen(self) -> None:
        out = self.ask([RUSH, HUNT] * 6)                                                 # always one, then the other
        self.assertEqual(max(range(7), key=out["answers"]["sequence"].__getitem__), RUSH)
        out = self.ask([RUSH, HUNT] * 6 + [RUSH])
        self.assertEqual(max(range(7), key=out["answers"]["sequence"].__getitem__), HUNT)

    def test_the_situation_counts(self) -> None:
        labels, codes = [RUSH, RUSH, HOLD, RUSH, HOLD, RUSH, RUSH, HOLD], [2, 2, 5, 2, 5, 2, 2, 5]
        self.assertEqual(max(range(7), key=self.ask(labels, codes, 5)["answers"]["situation"].__getitem__), HOLD)
        self.assertEqual(max(range(7), key=self.ask(labels, codes, 2)["answers"]["situation"].__getitem__), RUSH)

    def test_the_long_habit_joins_when_the_agent_stops_abstaining(self) -> None:
        self.assertNotIn("habit", self.ask([RUSH] * (F.HABIT_FROM - 1))["answers"])
        self.assertIn("habit", self.ask([RUSH] * F.HABIT_FROM)["answers"])

    def test_the_model_that_does_better_weighs_more(self) -> None:
        losses: dict[str, float] = {}
        F.score({"tendency": [0.9] + [0.1 / 6] * 6, "sequence": [0.1 / 6] * 6 + [0.9]}, losses, 0)
        _, weights = F.blend({"tendency": [1 / 7] * 7, "sequence": [1 / 7] * 7}, losses)
        self.assertGreater(weights["tendency"], 0.9)

    def test_the_deployment_is_foreseen(self) -> None:
        a, b = "6/0:classic", "7/0:flank_reinforcement"
        p, how = self.council.foe_arms([a, b] * 6)
        self.assertTrue(how.startswith("real"), how)
        self.assertGreater(p[a], 0.6)                                                    # b was the last one, and a has always followed it
        self.assertEqual(self.council.foe_arms([])[0], {})


class Evaluation(RealAgents):
    needs = ("evaluation",)

    def test_trust_follows_the_verdict(self) -> None:
        sharp, even = [0.88] + [0.02] * 6, [1 / 7] * 7
        good = CouncilRecord(cases=[(f"0:{i // 4}", sharp, 0) for i in range(24)])
        bad = CouncilRecord(cases=[(f"0:{i // 4}", sharp, 1 + i % 6) for i in range(24)])
        self.assertGreater(self.council.trust(good)[0], 0.8)
        self.assertEqual(self.council.trust(bad)[0], 0.0)
        self.assertEqual(self.council.trust(CouncilRecord(cases=[("0:0", even, 0)]))[0], 0.0)      # one block is no evidence


class Planning(RealAgents):
    needs = ("planning",)
    FACTS = {"core_open": True, "at_gates": True, "on_core": False, "leading": False, "foe_on_core": True, "own_strategos_alive": True, "own_strategos_safe": True,
             "foe_strategos_alive": True, "foe_strategos_in_reach": False, "contact": True, "ahead_material": False}

    def test_success_decides_and_the_answer_does_not_wear_off(self) -> None:
        for best in list(C.BY_NAME) * 2:
            rates = {c: (8.0 if c == best else 2.0, 10.0) for c in C.BY_NAME}
            self.assertEqual(self.council.campaign(self.FACTS, rates, None), (best, "real"))

    def test_what_cannot_be_carried_through_is_passed_over(self) -> None:
        rates = {c: (9.0 if c == "hunt" else 5.0 if c == "break" else 1.0, 10.0) for c in C.BY_NAME}
        self.assertEqual(self.council.campaign({**self.FACTS, "foe_strategos_alive": False}, rates, None)[0], "break")
        self.assertEqual(self.council.campaign(self.FACTS, rates, "hunt")[0], "break")   # given up a moment ago
        gone = {k: False for k in self.FACTS}
        self.assertIsNone(self.council.campaign(gone, rates, None)[0])


class Collaboration(RealAgents):
    needs = ("collaborative",)

    def test_the_best_track_record_leads_every_time(self) -> None:
        for best in ("prediction", "planning", "search", "prediction"):
            record = CouncilRecord(track={a: [9.0, 10.0] if a == best else [3.0, 10.0] for a in ADVISERS})
            for _ in range(5):                                                           # the agent's own verdicts must not add up
                self.assertEqual(self.council.lead(record, ADVISERS), (best, "real"))

    def test_experience_sets_the_limit_of_risk(self) -> None:
        risks = [0.0, 0.3, 0.55, 0.95]
        calm, burnt = CouncilRecord(care=[40.0, 0.0]), CouncilRecord(care=[4.0, 30.0])
        a, b = self.council.too_risky(calm, risks), self.council.too_risky(burnt, risks)
        self.assertTrue(a[1].startswith("real") and b[1].startswith("real"), (a, b))
        self.assertIn(3, a[0])
        self.assertNotIn(1, a[0])
        self.assertLess(a[0], b[0])                                                      # losing the Strategos often makes it stricter
        self.assertEqual(self.council.too_risky(calm, risks), a)


class Adaptation(RealAgents):
    needs = ("adaptive",)

    def test_misplaced_weight_evens_the_voices_out(self) -> None:
        wrong, right = CouncilRecord(rewards=[-1.0] * 6), CouncilRecord(rewards=[0.5] * 6)
        for _ in range(4):
            self.assertEqual(self.council.adapt(wrong), "real")
            self.council.adapt(right)
        self.assertGreater(wrong.tuning["exploration_rate"], TUNING["exploration_rate"])
        self.assertLess(right.tuning["exploration_rate"], TUNING["exploration_rate"])
        worse = {"search": 3.0, "prediction": -3.0}
        wrong.weights, right.weights = dict(worse), dict(worse)
        self.assertGreater(shares(wrong, ADVISERS, False)["prediction"], shares(right, ADVISERS, False)["prediction"])


def play(brain, foe, seed: int, side: int = 0) -> Match:
    m = Match(f"c{seed}", "player-slai", Rules(), seats_for("player-slai", 1 - side), seed=seed)
    while not m.over:
        if m.phase == "choice":
            for s in (0, 1):
                if m.needs_choice(s):
                    m.submit_choice(s, R.CONTINUE)
            continue
        brain.rng.seed(1000 * seed + m.turn)
        m.submit_plan(side, brain.decide_plan(m, side)[0])
        m.submit_plan(1 - side, foe.plan(m.state, 1 - side))
        brain.observe(m, m.resolve())
    brain.finish(m)
    return m


class Together(RealAgents):
    def brain(self, folder: str, **config):
        return make_brain(Path(folder), bridge=BRIDGE, samples=12, per_style=3, governor=False, think_ms=10**7, **config)

    def test_every_agent_answers_in_a_game_and_the_game_is_repeatable(self) -> None:
        folders = [(ROOT / "src"), (ROOT / "data" / "agents")]
        before = {f: f.stat().st_mtime_ns for top in folders if top.exists() for f in top.rglob("*") if f.is_file() and "__pycache__" not in f.parts}
        games = []
        for _ in range(2):
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
                brain, store = self.brain(d, learning="evaluate")
                matches = [play(brain, Npc("veteran", 7 + g), 7 + g) for g in range(2)]
                games.append([[t["plans"] for t in m.history] for m in matches])
                last = brain.status()["last"]
        self.assertEqual(json.dumps(games[0]), json.dumps(games[1]))
        for key in ("prediction", "evaluation", "planning", "collaborative"):
            self.assertTrue(last["stages"][key].startswith("real"), last["stages"])
        council = last["council"]
        self.assertEqual(council["review"]["adaptive"], "real")
        self.assertAlmostEqual(sum(a["share"] for a in council["advisers"]), 1.0, places=2)
        self.assertEqual({a["key"] for a in council["advisers"]} - set(ADVISERS), set())
        saved = json.loads(json.dumps(next(doc for key, doc in store.items() if key.startswith("player"))))
        record = OpponentModel("player", saved).council
        self.assertTrue(record.history and record.cases and record.track and record.campaigns)
        after = {f: f.stat().st_mtime_ns for top in folders if top.exists() for f in top.rglob("*") if f.is_file() and "__pycache__" not in f.parts}
        self.assertEqual({str(f) for f in after if before.get(f) != after[f]}, set(), "an agent wrote into SLAI's own folders")

    def test_a_forecast_changes_what_is_played(self) -> None:
        """The same position and the same dice; only what the Prediction Agent has seen of the opponent differs."""
        changed = 0
        for seed in range(10):
            odds = []
            for style in (HUNT, HOLD):
                with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
                    brain, _ = self.brain(d)
                    m = Match("f", "player-slai", Rules(), seats_for("player-slai"))
                    both = [Npc("veteran", seed), Npc("veteran", 50 + seed)]
                    for _ in range(2):
                        for s in (0, 1):
                            m.submit_plan(s, both[s].plan(m.state, s))
                        m.resolve()
                    model = brain.book.get(f"player:{m.rules.fingerprint()}")
                    model.council.history = [(0, style, 2)] * 24
                    model.council.cases = [(f"0:{i // 4}", [0.94 if k == style else 0.01 for k in range(7)], style) for i in range(24)]
                    brain.rng.seed(seed)
                    brain.decide_plan(m, 1)
                    note = brain.notes[("f", 1)]
                    odds.append({tuple(map(tuple, p)): round(q, 6) for p, q in note.plans})
            changed += odds[0] != odds[1]
        self.assertGreaterEqual(changed, 4)

    def test_a_decision_that_is_not_played_leaves_no_trace_and_shows_nothing(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            brain, _ = self.brain(d)
            m = play(brain, Npc("regular", 3), 3)
            model = next(iter(brain.book.models.values()))
            m = Match("again", "player-slai", Rules(), seats_for("player-slai"))
            before, shown = json.dumps(model.to_json()), json.dumps(brain.status()["last"])
            for _ in range(3):
                brain.decide_plan(m, 1)
                brain.decide_plan(m, 0, advice=True)
            self.assertEqual(json.dumps(model.to_json()), before)
            self.assertEqual(json.dumps(brain.status()["last"]), shown)
            self.assertEqual(brain.running, {})
            brain.abandon(m)
            self.assertEqual(brain.notes, {})


class Arithmetic(unittest.TestCase):
    def test_better_advice_earns_a_larger_share_and_nobody_falls_silent(self) -> None:
        record = CouncilRecord()
        first = shares(record, ADVISERS, False)
        self.assertEqual({a: round(v, 6) for a, v in first.items()}, SHARES)
        for _ in range(30):
            learn(record, {"search": 0.0, "prediction": 0.3, "planning": -0.3, "learning": -0.3}, 0.1)
        now = shares(record, ADVISERS, False)
        self.assertGreater(now["prediction"], 2 * first["prediction"])
        self.assertGreater(min(now.values()), 0.02)
        self.assertAlmostEqual(sum(now.values()), 1.0)
        self.assertEqual(max(record.track, key=lambda a: record.track[a][0]), "prediction")

    def test_a_lead_and_a_promoted_policy_count_for_more(self) -> None:
        record = CouncilRecord()
        self.assertGreater(shares(record, ADVISERS, False, "planning")["planning"], SHARES["planning"])
        self.assertAlmostEqual(shares(record, ADVISERS, True)["learning"], PROMOTED_SHARE / (1.0 - SHARES["learning"] + PROMOTED_SHARE))

    def test_a_change_of_ways_shortens_the_memory(self) -> None:
        record = CouncilRecord(history=[(0, RUSH, 2)] * 40)
        record.see(0, HUNT, 2, changed=True)
        self.assertLess(len(record.history), 10)

    def test_the_record_survives_saving_and_older_models_start_with_an_empty_one(self) -> None:
        model = OpponentModel("player")
        rng = random.Random(1)
        state = State.initial(Rules())
        for _ in range(9):
            model.observe(state, 0, random_plan(state, 0, rng, 4))
        learn(model.council, {"search": 0.1, "prediction": 0.2}, 0.15)
        doc = json.loads(json.dumps(model.to_json()))
        self.assertEqual(json.loads(json.dumps(OpponentModel("player", doc).to_json())), doc)
        old = {k: v for k, v in doc.items() if k != "council"} | {"schema": "chronos.opponent.v5"}
        restored = OpponentModel("player", old)
        self.assertEqual(restored.turns, doc["turns"])                                  # version 5 is still read
        self.assertEqual(restored.council, CouncilRecord())

    def test_an_impossible_record_is_refused(self) -> None:
        good = CouncilRecord(history=[(0, 1, 2)], arms=[ARM_NAMES[0]]).to_json()
        for change in ({"history": [[0, 9, 2]]}, {"history": "x"}, {"arms": ["9/9:classic"]}, {"weights": {"search": float("nan")}}, {"weights": {"nobody": 1.0}}, {"track": {"search": [3.0, 1.0]}},
                       {"care": [-1.0, 0.0]}, {"care": 3}, {"tuning": {"temperature": True}}, {"trust": 2.0}, {"cases": [["a", [0.1] * 6, 0]]}, {"rewards": [0.0] * 99}, {"campaigns": {"x": [0.0, 1.0]}}):
            doc = {**OpponentModel("p").to_json(), "council": {**good, **change}}
            with self.assertRaises(InvalidModel, msg=str(change)):
                OpponentModel("p", doc)
        self.assertRaises(InvalidRecord, CouncilRecord.from_json, [], ARM_NAMES)

    def test_mixed_plans_are_legal_everywhere(self) -> None:
        rng = random.Random(5)
        for size in R.SIZES:
            state = State.initial(Rules(size=size))
            for _ in range(6):
                for side in (0, 1):
                    ctx = Ctx(state, side)
                    for c in C.CAMPAIGNS:
                        for step in c.steps:
                            R.validate_plan(state, side, compose_plan(ctx, step.roles, rng, noise=0.5))
                    self.assertEqual({s.needs for c in C.CAMPAIGNS for s in c.steps} - set(C.facts_of(situation(state, side), ctx)), set())
                res = R.resolve_turn(state, [random_plan(state, s, rng, 4) for s in (0, 1)], log=False)
                if res.outcome is not None:
                    break
                state.turn += 1

    def test_the_match_ups_belong_to_the_measured_deployments(self) -> None:
        deployments, matchups = load_deployments()[0], load_matchups()
        self.assertEqual(set(deployments), set(matchups))
        for board, arms in deployments.items():
            self.assertEqual({f"{R.army_key(a)}:{f}" for a, f in arms}, set(matchups[board]))


@unittest.skipIf(ROOT is None, "needs the SLAI checkout")
class WithoutAgents(unittest.TestCase):
    def test_play_goes_on_and_says_so(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            brain, _ = make_brain(Path(d), think_ms=10**6)
            m = play(brain, Npc("rookie", 2), 2)
            self.assertTrue(m.over)
            stages = brain.status()["last"]["stages"]
            for key in ("prediction", "evaluation", "planning", "collaborative"):
                self.assertTrue(stages[key].startswith("lite"), stages)

    def test_the_council_can_be_switched_off(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            brain, _ = make_brain(Path(d), think_ms=10**6, council=False)
            play(brain, Npc("rookie", 2), 2)
            last = brain.status()["last"]
            self.assertNotIn("council", last)
            self.assertNotIn("prediction", last["stages"])


if __name__ == "__main__":
    unittest.main()
