"""What was measured and how it takes effect: the evaluation weights and deployments in ``data/``, the players that are compared, and a policy's way to a say."""
from __future__ import annotations

import json
import random
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from applications.chronos import rules as R
from applications.chronos import training
from applications.chronos import trials as TR
from applications.chronos import tuning as TU
from applications.chronos.app import SLAI_FIELDS, brain_config
from applications.chronos.brain import BrainConfig
from applications.chronos.heur import Ctx, EVAL_FEATURES, HAND_WEIGHTS, STYLES, build_plan, evaluate, eval_features, random_plan
from applications.chronos.learner import ChronosLearner
from applications.chronos.match import Match, seats_for
from applications.chronos.rules import Rules, State
from applications.chronos.search import Candidate, SearchResult, choose
from applications.chronos.tests.support import ROOT, make_brain
from applications.tools.errors import StartupError


def positions(count: int = 40):
    """Positions from random play on every board."""
    rng, out = random.Random(11), []
    for g in range(count):
        size = R.SIZES[g % 4]
        st = State.initial(Rules(size=size))
        for _ in range(rng.randint(1, 5)):
            res = R.resolve_turn(st, [random_plan(st, s, rng, 4) for s in (0, 1)], log=False)
            if res.outcome is not None:
                break
            st.turn += 1
        out.append(st)
    return out


class Evaluation(unittest.TestCase):
    def test_the_hand_set_evaluation_is_what_it_was(self) -> None:
        for st in positions():
            f = eval_features(st, 0)
            v = 0.34 * f[0] + 0.10 * f[1] + 0.22 * f[2] + 0.07 * f[3] + 0.08 * f[4] + 0.18 * f[5] + 0.14 * f[6]
            self.assertEqual(evaluate(st, 0), max(-0.95, min(0.95, v)))
        self.assertEqual(len(HAND_WEIGHTS), len(EVAL_FEATURES))

    def test_the_learned_evaluation_is_bounded_and_fair_to_both_sides(self) -> None:
        weights, how = TU.load_evaluation()
        self.assertEqual(how, "learned")
        for st in positions():
            a, b = evaluate(st, 0, weights=weights), evaluate(st, 1, weights=weights)
            self.assertAlmostEqual(a, -b, places=8)
            self.assertLess(abs(a), 1.0)
            self.assertEqual(a, round(a, 9))                                              # rounded: the same number on every computer
        self.assertEqual(evaluate(st, 0, R.Outcome("win", 0, "core"), weights), 1.0)

    def test_an_unusable_file_is_reported_and_ignored(self) -> None:
        good = json.loads((TU.DATA / TU.EVALUATION_FILE).read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "x.json"
            for change in ({"rules": "chronos.rules.v4"}, {"schema": "?"}, {"features": ["core"]}, {"weights": [1.0]}, {"weights": [float("inf")] * 7}, {"weights": [True] * 7}, {"weights": None}):
                path.write_text(json.dumps({**good, **change}), encoding="utf-8")
                weights, how = TU.load_evaluation(path)
                self.assertIsNone(weights, change)
                self.assertIn("ignored", how)
            path.write_text("{", encoding="utf-8")
            self.assertIsNone(TU.load_evaluation(path)[0])
            self.assertIsNone(TU.load_evaluation(Path(d) / "none.json")[0])
            self.assertEqual(TU.load_deployments(path)[0], {})


class Fairness(unittest.TestCase):
    def test_both_seats_plan_the_same_way(self) -> None:
        """A position and its half-turn, with the sides exchanged, are the same position: the noise-free plans must be each other's mirror image."""
        for st in positions(60):
            last, cap = st.rules.size ** 2 - 1, st.cap
            turned = lambda t: -1 if t < 0 else last - t                                       # noqa: E731
            twin = State(st.rules, [turned(t) for t in st.pos[cap:]] + [turned(t) for t in st.pos[:cap]], st.turn, st.strategoi_gone, st.sudden_death)
            for style in STYLES:
                mine = build_plan(Ctx(st, 0), style, random.Random(0), noise=0.0)
                theirs = build_plan(Ctx(twin, 1), style, random.Random(0), noise=0.0)
                self.assertEqual([(p + cap, last - d) for p, d in mine], theirs, style)


class Deployments(unittest.TestCase):
    def test_every_board_has_legal_measured_deployments(self) -> None:
        table, how = TU.load_deployments()
        self.assertEqual(how, "measured")
        self.assertEqual(set(table), {"9", "11", "13", "15", "13+cavalry", "15+cavalry"})
        for size in R.SIZES:
            for cavalry in (False, True) if size in R.CAVALRY_SIZES else (False,):
                rules = Rules(size=size, cavalry=cavalry)
                for army, formation in table[TU.board_key(rules)]:
                    self.assertEqual(len(R.formation_tiles(rules, 0, formation, army)), rules.capacity)

    def test_illegal_documents_are_refused(self) -> None:
        good = json.loads((TU.DATA / TU.DEPLOYMENT_FILE).read_text(encoding="utf-8"))
        row = {"scouts": 6, "cavalry": 0, "formation": "classic", "score": 0.5}
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "x.json"
            for boards in ({"9": [{**row, "scouts": 9}]}, {"9": [{**row, "cavalry": 1}]}, {"9": [{**row, "formation": "custom"}]}, {"9": [{**row, "score": 1.5}]}, {"9": []}, {"10": [row]}, {"9+cavalry": [row]}, []):
                path.write_text(json.dumps({**good, "boards": boards}), encoding="utf-8")
                self.assertEqual(TU.load_deployments(path)[0], {}, boards)

    def test_slai_starts_with_a_measured_deployment_and_learns_from_a_clear_run_of_losses(self) -> None:
        arms = {((7, 0), "flank_reinforcement"): 0.62, ((6, 0), "classic"): 0.60}
        with tempfile.TemporaryDirectory() as d:
            brain, _ = make_brain(Path(d), deployments={"9": arms})
            rules = Rules()
            picks = {brain.select_deployment(rules, 0, "player", seed) for seed in range(40)}
            self.assertEqual(picks, set(arms))
            model = brain.book.get(f"player:{rules.fingerprint()}")
            for _ in range(60):
                model.record_result((7, 0), "flank_reinforcement", 0.0)
            self.assertGreater([brain.select_deployment(rules, 0, "player", s) for s in range(40)].count(((6, 0), "classic")), 35)
            self.assertIn(brain.select_deployment(Rules(size=11), 0, "player", 1)[0], R.army_options(Rules(size=11)))      # a board the table does not name


class Settings(unittest.TestCase):
    def test_the_defaults_are_the_measured_player_and_each_choice_can_be_undone(self) -> None:
        c = brain_config({}, think_ms=100)
        self.assertEqual((c.balance, c.lookahead_turns, c.policy_say), (1.0, 1, False))
        self.assertTrue(c.weights and c.deployments)
        old = brain_config({"balance": -1.0, "lookahead_turns": 2, "evaluation": "hand", "deployment": "estimated", "promotion_required": False}, think_ms=100)
        self.assertEqual((old.balance, old.lookahead_turns, old.weights, old.deployments, old.policy_say), (None, 2, None, {}, True))
        for bad in ({"evaluation": "best"}, {"deployment": ""}):
            with self.assertRaises(StartupError):
                brain_config(bad, think_ms=100)
        self.assertEqual(set(SLAI_FIELDS) - {"learning_min_episodes", "learning_max_episodes"},
                         {"samples", "per_style", "lookahead_turns", "balance", "evaluation", "deployment", "promotion_required", "style_bonus", "override_margin", "governor", "council"})

    def test_a_balance_of_one_draws_from_the_mix_alone(self) -> None:
        cands = [Candidate([(0, 1)], "hunt", ((0, 1),), [0.9], 0.9, 0.9), Candidate([(0, 2)], "guard", ((0, 2),), [0.1], 0.1, 0.1)]
        result = SearchResult(cands, 1, 2, 0.0, [0.0, 1.0], 0.1)
        for seed in range(20):
            self.assertIs(choose(result, random.Random(seed), confidence=1.0, chosen_style="hunt", style_bonus=1.0, balance=1.0)[0], cands[1])
        self.assertIs(choose(result, random.Random(1), confidence=0.0, chosen_style=None, style_bonus=0.0, balance=0.0)[0], cands[0])
        for bad in (-0.1, 1.1, float("nan")):
            with self.assertRaises(ValueError):
                choose(result, random.Random(1), confidence=0.0, chosen_style=None, style_bonus=0.0, balance=bad)


class Opponents(unittest.TestCase):
    def test_the_switcher_plays_legal_plans_everywhere_and_changes_its_aim(self) -> None:
        rng = random.Random(3)
        for g in range(24):
            size = R.SIZES[g % 4]
            rules = Rules(size=size, moves_per_turn=(3, 4, 5, 6)[g // 4 % 4], cavalry=size >= 13 and g % 3 == 0)
            armies = [rng.choice(R.army_options(rules)) for _ in (0, 1)]
            st = State.initial(rules, [R.formation_tiles(rules, s, rng.choice(R.FORMATION_NAMES[:-1]), armies[s]) for s in (0, 1)], armies)
            who = [TR.Switcher(g), TR.Switcher(g + 50)]
            for _ in range(12):
                plans = [who[s].plan(st, s) for s in (0, 1)]
                for s in (0, 1):
                    R.validate_plan(st, s, plans[s])
                res = R.resolve_turn(st, plans, log=False)
                if R.finish_turn_outcome(st, res.outcome, was_sudden_death=st.sudden_death) is not None:
                    break
                st.turn += 1
        s = TR.Switcher(1)
        self.assertEqual({s.aim(t) for t in range(1, 10)}, set(TR.Switcher.AIMS))
        self.assertEqual(s.aim(1), s.aim(3))
        self.assertNotEqual(s.aim(3), s.aim(4))


@unittest.skipIf(ROOT is None, "needs the SLAI checkout")
class Trials(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.dir = Path(self.tmp.name)
        self.tactics = make_brain(self.dir)[0].tactics
        self.config = BrainConfig(samples=4, per_style=1, weights=TU.load_evaluation()[0])

    def tearDown(self) -> None:
        if self.tactics.repo is not None:
            self.tactics.repo.close()
        self.tmp.cleanup()

    def test_a_pair_is_fair_and_repeatable(self) -> None:
        same = TR.pairs(lambda: TR.Player(self.config, self.tactics), lambda s: TR.Player(self.config, self.tactics), Rules(), 3, 50)
        self.assertEqual(same, TR.pairs(lambda: TR.Player(self.config, self.tactics), lambda s: TR.Player(self.config, self.tactics), Rules(), 3, 50))
        self.assertEqual(same, [0.5] * 3)                                                  # equal players split every pair: the seed belongs to the seat, not to the player
        self.assertEqual(TR.verdict({"interval95": [0.51, 0.6]}), "stronger")
        self.assertEqual(TR.verdict({"interval95": [0.4, 0.6]}), "inconclusive")
        self.assertEqual(TR.verdict({"interval95": None}), "inconclusive")

    def test_ablation_reports_every_change_on_every_board(self) -> None:
        rows = TR.ablate(self.config, self.tactics, names=["hand-set evaluation", "no opponent model"], sizes=[9], count=2, seed=70, log=lambda line: None)
        self.assertEqual([(r["change"], r["size"], r["pairs"]) for r in rows], [("hand-set evaluation", 9, 2), ("no opponent model", 9, 2)])

    def trained(self) -> Path:
        folder = self.dir / "learning"
        learner = ChronosLearner("train", folder, min_episodes=1, max_episodes=2)
        for g in range(2):
            player = TR.Player(replace(self.config, policy_say=True, balance=0.6), self.tactics, learner=learner)
            TR.play(player, TR.Scripted("rookie", g), g % 2, Rules(), g, f"train-{g}")
            player.close()
        learner.flush()
        learner.close()
        return folder

    def test_only_a_tested_policy_gets_a_say(self) -> None:
        folder = self.trained()
        before = {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file() and "sqlite" not in p.name}
        with self.assertRaises(RuntimeError):                                              # an untrained policy is not worth testing
            TR.promote(self.config, self.tactics, self.untrained(), balance=0.6, style_bonus=0.07, sizes=[9], count=2, seed=1, log=lambda line: None)
        for scores, confirmed, promoted in (([1.0, 1.0, 0.5], True, True), ([1.0, 1.0, 0.5], False, False), ([0.5, 0.0, 0.5], True, False)):
            with mock.patch.object(TR, "pairs", return_value=scores):
                record = TR.promote(self.config, self.tactics, folder, balance=0.6, style_bonus=0.07, sizes=[9, 13], count=3, seed=1, check=lambda s: {"confirms": confirmed}, log=lambda line: None)
            self.assertEqual(record["promoted"], promoted and TR.verdict(TR.summary(scores)) == "stronger")
        after = {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file() and "sqlite" not in p.name and p.name != TU.PROMOTION_FILE}
        self.assertEqual(before, after)                                                    # tested on a copy
        self.assertEqual(TU.load_promotion(folder)["parameterHash"], record["parameterHash"])

    def untrained(self) -> Path:
        folder = self.dir / "fresh"
        folder.mkdir(exist_ok=True)
        return folder

    def test_a_promotion_holds_for_exactly_the_policy_that_was_tested(self) -> None:
        folder = self.trained()
        brain, _ = make_brain(self.dir / "app", samples=4, per_style=1, council=False)
        learner = brain.learner = ChronosLearner("evaluate", folder)
        record = {"promoted": True, "parameterHash": learner.parameter_hash(), "balance": 0.6, "styleBonus": 0.07}
        m = Match("say", "player-slai", Rules(), seats_for("player-slai"))
        for given, say in ((None, False), ({**record, "parameterHash": "other"}, False), ({**record, "promoted": False}, False), (record, True)):
            brain.set_promotion(given)
            _, why = brain.decide_plan(m, 1)
            self.assertEqual((why["learner"]["used"], why["learner"]["say"], why["search"]["lambda"]), (True, say, 0.6 if say else 1.0), given)
        brain.config = replace(brain.config, council=True)                                 # in the council it always has a voice, and a promoted policy a louder one
        voices = []
        for given in (None, record):
            brain.set_promotion(given)
            brain.rng.seed(1)
            advisers = {a["key"]: a["share"] for a in brain.decide_plan(m, 1)[1]["council"]["advisers"]}
            voices.append(advisers["learning"])
        self.assertGreater(voices[1], 1.5 * voices[0])
        learner.close()

    def test_a_batch_with_a_learner_gives_the_policy_a_say(self) -> None:
        self.assertEqual(training.BatchConfig(mode="off").share(), 1.0)
        self.assertEqual(training.BatchConfig(mode="train").share(), training.POLICY_BALANCE)
        with self.assertRaises(ValueError):
            training.BatchConfig(balance=2.0).validate()
        report = training.run_batch(training.BatchConfig(games=2, sizes=(9,), opponents=("rookie",), mode="train", samples=4, per_style=1, max_turns=4), self.dir / "batch")
        self.assertEqual((report["brainConfig"]["balance"], report["brainConfig"]["policy_say"]), (training.POLICY_BALANCE, True))
        self.assertEqual(report["brainConfig"]["weights"], list(TU.load_evaluation()[0]))


if __name__ == "__main__":
    unittest.main()
