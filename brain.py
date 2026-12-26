"""The SLAI player: one decision pipeline that says honestly which part of it ran and which part had a say.

For one turn (``SlaiBrain.decide_plan``), in order:

1. **Situation**    the public position, as facts and as tags (``heur.situation``, ``situation_tags``).
2. **Knowledge**    the tactics whose conditions hold, from the governed knowledge repository (``knowledge.TacticStore``); each biases some styles.
3. **Prediction**   the Prediction Agent forecasts the opponent's next style from its revealed plans, in this game and earlier ones (``foresight``); the Evaluation Agent
                    scores those forecasts, which sets how far they are relied on.
4. **Search**       candidate plans in every style and for every campaign, each resolved by the real rules against opponent plans drawn from the forecast
                    (``search.run_search``) and valued by the learned evaluation (``tuning.load_evaluation``).
5. **Planning**     the Planning Agent chooses the campaign the next turns serve (``campaign``).
6. **Learner**      SLAI's external learner says which style it would commit to, on top of the search's own value of each style and the tactics' bias (``learner``).
7. **Council**      search, prediction, planning and learning each propose a way to choose among the candidates; the Collaborative Agent stops what is too risky and
                    appoints the lead; the plan is drawn from the weighted sum (``council``, ``deliberation``).
8. **Adaptation**   once the turn is revealed, every proposal is judged against what the opponent really played, and the Adaptive Agent retunes the weighing.

``BrainConfig.council`` false plays as version 3.6 did: the search's equilibrium mix alone. A policy that ``training promote`` has shown to play better gets a larger
share (``set_promotion``).

What the player thinks stays hidden until it is history: ``status`` shows a deployment once both are revealed and a decision once its turn has been resolved. After the
turn is revealed (``observe``), the opponent's plan is read and counted; after the game (``finish``) the learner is paid the result.
"""
from __future__ import annotations

import math
import random
import threading
import time
from dataclasses import dataclass, field, replace
from typing import Any, Callable

from . import rules as R
from .bridge import SlaiBridge
from .campaign import Running
from .control import BudgetGovernor
from .council import Council
from .deliberation import GAIN, Note, close_campaign, decide, position_value, prepare, review
from .heur import Ctx, STYLES, STYLE_LABELS, build_plan, classify_plan, plan_stats, situation, situation_tags
from .knowledge import KnowledgeStoreError, TacticStore
from .learner import ChronosLearner, feature_vector
from .match import Match, tile_name
from .opponent import InvalidModel, OpponentModel
from .rules import Move, State
from .search import choose, run_search, simulate
from .tuning import board_key

PRIOR_SCALE = 4.0                  # value in [-1, 1] -> logit
TACTIC_SCALE = 1.5
FORESEEN_HALF = 4.0                # deployments seen at which the forecast of the next one counts for half


@dataclass
class BrainConfig:
    opponent_learning: str = "persist"       # "persist": models learn and are saved; "session": they learn in memory and are never saved; "off": frozen, never updated
    think_ms: int = 1200
    samples: int = 28
    per_style: int = 5
    style_bonus: float = 0.07               # how much a promoted policy's style is favoured (nothing else is)
    override_margin: float = 0.12
    temperature: float = 0.06
    balance: float | None = 1.0              # share of the equilibrium mix in the final choice; None: the share follows the opponent model's confidence (up to version 3.5)
    lookahead_turns: int = 1
    weights: tuple[float, ...] | None = None            # the learned evaluation (``tuning``); None: the hand-set one
    deployments: dict[str, dict[tuple[R.Army, str], float]] = field(default_factory=dict)      # board -> measured deployments (``tuning``); a board without them uses the bandit
    policy_say: bool = False                 # the learner's style counts without a promotion (training runs, and the behaviour up to version 3.5)
    governor: bool = True                    # regulate search effort to keep decisions inside the time box (see ``control``); off for repeatable (seeded) play


    council: bool = True                     # the SLAI agents take part in every decision (``council``); off: the search's mix alone, as in version 3.6
    counters: int = 60                       # changes tried to make counter-plans against the forecast (``search.improve``)
    replies: int = 40                        # changes tried to find what punishes our best plan
    silent: tuple[str, ...] = ()              # measurements only: agents left out of the council (``trials.ablate``)
    matchups: dict[str, dict[str, dict[str, float]]] = field(default_factory=dict)            # board -> our deployment -> theirs -> measured score (``tuning.load_matchups``)


OPPONENT_LEARNING = ("persist", "session", "off")


class ModelBook:
    """The opponent models, kept per kind of opponent and saved after every change through ``save``.

    A saved model that fails validation (``opponent.InvalidModel``) or whose document cannot be read is never used: ``quarantine`` (when given) moves the record
    aside, a fresh model starts, and the recovery is reported in ``recovered`` (key -> reason) so the application can say so."""

    def __init__(self, load: Callable[[str], dict[str, Any] | None], save: Callable[[str, dict[str, Any]], None],
                 quarantine: Callable[[str, str], Any] | None = None) -> None:
        self._load, self._save, self._quarantine = load, save, quarantine
        self.models: dict[str, OpponentModel] = {}
        self.recovered: dict[str, str] = {}
        self.lock = threading.RLock()

    def get(self, key: str) -> OpponentModel:
        with self.lock:
            m = self.models.get(key)
            if m is None:
                doc = self._load(key)
                try:
                    if doc is not None and "corrupt" in doc and "schema" not in doc:
                        raise InvalidModel(str(doc["corrupt"]))
                    m = OpponentModel(key, doc)
                except InvalidModel as exc:
                    self.recovered[key] = str(exc)
                    if self._quarantine is not None:
                        self._quarantine(key, str(exc))
                    m = OpponentModel(key)
                self.models[key] = m
            return m

    def save(self, key: str) -> None:
        with self.lock:
            if key in self.models:
                self._save(key, self.models[key].to_json())


def opponent_kind(match: Match, side: int) -> str:
    """The readable kind of the opponent ('player', 'npc:veteran', 'slai'), without the rule configuration it is stored under."""
    seat = match.seats[1 - side]
    return "player" if seat["kind"] == "player" else f"npc:{seat.get('level', 'veteran')}" if seat["kind"] == "npc" else "slai"


def opponent_key(match: Match, side: int) -> str:
    """The key an opponent model is stored under: the kind of opponent *and* the full rule configuration (moves per turn, delays ...), because habits learned under one
    configuration do not describe play under another."""
    return f"{opponent_kind(match, side)}:{match.rules.fingerprint()}"


# Deployment (army + formation) selection; see ``SlaiBrain.select_deployment``.
PRIOR_GAMES = 4.0                  # the one-turn prior counts as this many games of evidence
MEASURED_GAMES = 20.0              # a measured deployment's score counts as this many: about five losses in a row against one opponent move the choice to the next best
DEPLOYMENT_EXPLORATION = 0.12      # weight of the upper-confidence bonus
DEPLOYMENT_TEMPERATURE = 0.04      # softmax temperature over arm scores
UNTESTED_ARMY_DISCOUNT = 0.03      # prior discount per Scout away from Classic: the one-turn prior is nearly flat across armies (it says little either way), so an army must earn its place
PRIOR_CELLS = 300                 # most (arm, opponent deployment) simulations spent on the deployment prior
FOE_ARMIES = 2                     # opponent armies considered in the prior (the most often seen, Classic by default)


def state_of(record: dict[str, Any], rules: R.Rules, key: str = "before") -> State:
    return State(rules, record[key], record["turn"], bool(record.get("strategoiGoneBefore")), bool(record.get("suddenDeath")), record.get("formations"), record.get("armies"))


class SlaiBrain:
    def __init__(self, bridge: SlaiBridge, learner: ChronosLearner, tactics: TacticStore, book: ModelBook, config: BrainConfig | None = None, seed: int = 0) -> None:
        self.bridge, self.learner, self.tactics, self.book = bridge, learner, tactics, book
        self.config = config or BrainConfig()
        if self.config.opponent_learning not in OPPONENT_LEARNING:
            raise ValueError(f"opponent_learning is one of {OPPONENT_LEARNING}")
        self.rng = random.Random(seed)
        self.council = Council(bridge, self._agent_budget, lambda: self.config.silent)
        self.running: dict[tuple[str, int], Running] = {}                  # the campaign of every seat; it moves on only when a turn has been played
        self.notes: dict[tuple[str, int], Note] = {}                      # what a decision leaves to be settled when its turn is revealed; as secret as the plan
        self.lock = threading.RLock()
        self.stats = {"decisions": 0, "overrides": 0, "late": 0, "tactic_hits": 0, "lite_knowledge": 0, "timeouts": 0}
        self.last: dict[str, Any] = {}
        self.last_deployment: dict[int, dict[str, Any]] = {}
        self.sealed: dict[tuple[str, int], dict[str, Any]] = {}         # decisions whose turn has not been resolved yet: (match, seat) -> {"plan", "explanation"}
        self.sealed_deployment: dict[tuple[str, int], dict[str, Any]] = {}
        self.promotion: dict[str, Any] | None = None                    # the record that gives one exact policy a say (``set_promotion``)
        self.governors: dict[tuple[str, int], BudgetGovernor] = {}      # one per game and seat; each starts from the scale its predecessor ended at (``warm``)
        self.warm: dict[tuple[int, int], float] = {}                      # (board size, time box) -> last scale: what a position costs depends on the machine and the board

    def _agent_budget(self) -> float:
        """Seconds one agent may take. Repeatable play (no governor) waits: an answer must not depend on how busy the computer is."""
        return max(0.25, self.config.think_ms / 4000.0) if self.config.governor else 10.0

    # ------------------------------------------------------------------------------------------------------------------ the knowledge stage
    def _tactic_bias(self, tags: set[str], stages: dict[str, str]) -> tuple[dict[str, float], list[dict[str, Any]]]:
        by_id = self.tactics.by_id
        try:
            refused = self.bridge.allowed("knowledge")
            if refused:
                raise KnowledgeStoreError(refused)
            ids = self.tactics.search(tags)
            stages["knowledge"] = "real (governed repository)"
        except KnowledgeStoreError as exc:
            ids = self.tactics.lookup(tags)
            stages["knowledge"] = f"lite ({str(exc)[:80]})"
            self.stats["lite_knowledge"] += 1
        bias = {s: 0.0 for s in STYLES}
        used = []
        for i in ids:
            t = by_id.get(i)
            if t is None or not set(t["when"]) <= tags:
                continue
            for style, w in t["favors"].items():
                if style in bias:
                    bias[style] += float(w)
            used.append({"id": i, "note": t.get("note", ""), "favors": t["favors"]})
        if used:
            self.stats["tactic_hits"] += 1
        return bias, used

    # ------------------------------------------------------------------------------------------------------------------ the decision
    def select_deployment(self, rules: R.Rules, side: int, opponent: str = "player", seed: int = 0, match_id: str = "") -> tuple[R.Army, str]:
        """Blind deployment: which army (Scouts and, where the match allows it, Cavalry) and which predefined formation to start with. Returns ``((scouts, cavalry), formation)``.

        Two sources of evidence, combined as a bandit:

        * a *prior*. On a board with measured deployments (``BrainConfig.deployments``) that is their measured score, over those arms only, and it weighs as
          ``MEASURED_GAMES`` games. Elsewhere it is a bounded one-turn heuristic over every legal army x 5 formations against the opponent's likely deployments; it is
          almost flat across armies, so armies other than Classic are discounted until real results say otherwise, and it weighs as ``PRIOR_GAMES`` games.
        * the *results* of our own games with each arm against this opponent under this rule configuration (``OpponentModel.record_result``).

        The pick is a softmax over the scores, so it stays unpredictable to an opponent that studies it. It is only *shown* once both deployments are revealed.
        """
        rng = random.Random(f"{seed}:{rules.fingerprint()}:{side}:deployment")
        model = self.book.get(f"{opponent}:{rules.fingerprint()}")
        measured = self.config.deployments.get(board_key(rules))
        foreseen: dict[str, float] = {}
        if measured and self.config.council:                                         # measured match-ups against the deployment the Prediction Agent expects
            foreseen, how = self.council.foe_arms(model.council.arms)
            measured = self._against(measured, self.config.matchups.get(board_key(rules), {}), foreseen, len(model.council.arms))
        prior, trust, explore = (measured, MEASURED_GAMES, 0.0) if measured else (self._deployment_prior(rules, side, model), PRIOR_GAMES, DEPLOYMENT_EXPLORATION)
        total = sum(row[0] for row in model.deployment_stats.values())
        scores: dict[tuple[R.Army, str], float] = {}
        for (army, formation), value in prior.items():
            games, wins = model.deployment_stats.get(f"{R.army_key(army)}:{formation}", (0.0, 0.0))
            mean = (wins + trust * value) / (games + trust)
            scores[(army, formation)] = mean + explore * math.sqrt(math.log(total + 2.0) / (games + 1.0))
        top = max(scores.values())
        arms = list(scores)
        weights = [math.exp((scores[a] - top) / DEPLOYMENT_TEMPERATURE) for a in arms]
        army, formation = rng.choices(arms, weights)[0]
        self.sealed_deployment[(match_id, side)] = {"basis": "measured" if measured else "estimated", "scouts": army[0], "cavalry": army[1], "formation": formation, "arms": len(arms), "gamesRecorded": int(total),
                                      "prior": round(prior[(army, formation)], 3), "score": round(scores[(army, formation)], 3),
                                                    "foreseen": None if not foreseen else {"deployment": max(foreseen, key=foreseen.get), "probability": round(max(foreseen.values()), 3), "how": how}}      # type: ignore[arg-type]
        return army, formation

    @staticmethod
    def _against(measured: dict[tuple[R.Army, str], float], matchups: dict[str, dict[str, float]], foreseen: dict[str, float], seen: int) -> dict[tuple[R.Army, str], float]:
        """The measured scores, moved towards the score against the expected deployment as more of this opponent's deployments are known."""
        weight = seen / (seen + FORESEEN_HALF) if foreseen else 0.0
        out = {}
        for (army, formation), value in measured.items():
            row = matchups.get(f"{R.army_key(army)}:{formation}", {})
            out[(army, formation)] = (1.0 - weight) * value + weight * sum(p * row.get(arm, value) for arm, p in foreseen.items())
        return out

    def _deployment_prior(self, rules: R.Rules, side: int, model: OpponentModel) -> dict[tuple[R.Army, str], float]:
        """Expected result in [0, 1] of every arm from a one-turn heuristic, averaged over the opponent's likely armies and formations, then discounted for armies
        other than Classic (see ``select_deployment``)."""
        formations = R.FORMATION_NAMES[:-1]
        options = R.army_options(rules)
        foe_armies = sorted(options, key=lambda a: model.army_counts[R.army_key(a)] + (0.5 if a == R.CLASSIC_ARMY else 0.0), reverse=True)[:FOE_ARMIES]
        columns = [(a, f, (model.formation_counts[f] + 1.0) * (model.army_counts[R.army_key(a)] + (1.0 if a == R.CLASSIC_ARMY else 0.25))) for a in foe_armies for f in formations]
        # A one-turn simulation of a 60-piece position costs far more than one of 18, so the number of (arm, opponent column) cells is bounded: the likeliest columns first.
        columns = sorted(columns, key=lambda c: -c[2])[:max(1, PRIOR_CELLS // (len(options) * len(formations)))]
        norm = sum(w for _, _, w in columns)
        out: dict[tuple[R.Army, str], float] = {}
        for own in options:
            for own_f in formations:
                value = 0.0
                for foe_a, foe_f, weight in columns:
                    deployments = [R.formation_tiles(rules, s, own_f if s == side else foe_f, own if s == side else foe_a) for s in (0, 1)]
                    armies = [own if s == side else foe_a for s in (0, 1)]
                    state = State.initial(rules, deployments, armies)
                    a = build_plan(Ctx(state, side), "core_rush", random.Random(0), noise=0.0, moves=rules.moves_per_turn)
                    b = build_plan(Ctx(state, 1 - side), "core_rush", random.Random(0), noise=0.0, moves=rules.moves_per_turn)
                    value += weight * simulate(state, side, a, b)[0]
                # Classic is the reference; a Cavalry is not discounted as a Scout is (it is an option the player must choose to enable)
                out[(own, own_f)] = 0.5 + 0.5 * value / norm - UNTESTED_ARMY_DISCOUNT * (abs(own[0] - R.CLASSIC_SCOUTS) + own[1])
        return out

    # ------------------------------------------------------------------------------------------------------------------ whether the policy has a say
    def set_promotion(self, record: dict[str, Any] | None) -> None:
        """Give (or take away) the say of the policy named by ``record["parameterHash"]``, with the ``balance`` and ``styleBonus`` it was tested with."""
        self.promotion = record

    def _say(self, cfg: BrainConfig) -> tuple[BrainConfig, bool]:
        """(the settings of this decision, whether the learner's style counts in it). A promotion holds for exactly the policy that was tested."""
        if cfg.policy_say:
            return cfg, True
        p = self.promotion
        if p and p.get("promoted") and self.learner.active() and self.learner.parameter_hash() == p.get("parameterHash"):
            return replace(cfg, balance=p["balance"], style_bonus=p["styleBonus"]), True
        return cfg, False

    def decide_plan(self, match: Match, side: int, *, advice: bool = False) -> tuple[list[Move], dict[str, Any]]:
        """The plan for ``side`` and its explanation. ``advice``: for a person's own eyes; it asks nothing of the learner and is not kept anywhere."""
        t0 = time.perf_counter()
        cfg = self.config
        state = match.state
        learner = None if advice else self.learner
        if match.phase != "planning":
            raise R.RuleError("phase", "Strategic plans are generated after both formations are revealed.")
        if match.history and not advice:
            self._unseal(match, match.history[-1])                                      # a turn that had paused for the secret choice is complete now
        stages: dict[str, str] = {}
        sit = situation(state, side)
        tags = situation_tags(sit)
        bias, used = self._tactic_bias(tags, stages)
        key_opp = opponent_key(match, side)
        model = self.book.get(key_opp)
        warm_key = (match.rules.size, cfg.think_ms)
        governed = cfg.governor and not advice
        if governed and (match.id, side) not in self.governors:
            self.governors[(match.id, side)] = BudgetGovernor(start=self.warm.get(warm_key, 1.0))
        governor = self.governors.get((match.id, side)) if governed else None
        ready = None
        if cfg.council:
            record, seat = model.council, (match.id, side)
            running = None if advice else self.running.get(seat)
            running = replace(running) if running else None                             # a copy: nothing moves on before the turn is played
            value = position_value(state, side, cfg.weights)
            d = model.distribution()
            ready = prepare(self.council, record, state, side, sit, [d[s] for s in STYLES], running, value, self.rng, stages)
        samples, per_style = governor.effort(cfg.samples, cfg.per_style) if governor else (cfg.samples, cfg.per_style)
        t_search = time.perf_counter()
        result = run_search(state, side, model, STYLES, self.rng, per_style=per_style, samples=samples, time_limit_s=cfg.think_ms / 1000.0,
                            lookahead_turns=cfg.lookahead_turns, weights=cfg.weights, expected=dict(zip(STYLES, ready.forecast["p"])) if ready else None, extra=ready.extra if ready else (),
                            counters=cfg.counters if ready else 0, replies=cfg.replies if ready else 0)
        control = governor.update((time.perf_counter() - t_search) * 1000.0, float(cfg.think_ms), result.truncated) if governor else None
        if control is not None:
            self.warm[warm_key] = control["scale"]
        stages["control"] = "off" if governor is None else f"native (effort {control['before']:.2f} -> {control['scale']:.2f}, load {control['load']:.2f})"       # type: ignore[index]
        stages["search"] = f"real ({result.sims} simulations, {result.samples} opponent plans" + (", cut short)" if result.truncated else ")")
        if result.truncated:
            self.stats["timeouts"] += 1
        style_value = {s: max((c.mean for c in result.candidates if c.style == s), default=-1.0) for s in STYLES}
        prior = {s: PRIOR_SCALE * style_value[s] + TACTIC_SCALE * bias[s] for s in STYLES}
        # the learner
        mode = "off" if learner is None else learner.mode
        learner_info: dict[str, Any] = {"mode": mode, "used": False, "say": False}
        chosen = max(STYLES, key=lambda s: prior[s])
        lv = None
        pick: dict[str, Any] | None = None
        refused = self.bridge.allowed("learner") if learner is not None and learner.active() else None
        if refused:
            learner.abort((match.id, side), "governance")                                # type: ignore[union-attr]  (a game played without the learner is not learned from)
            stages["learner"] = f"off ({refused})"
        elif learner is not None and learner.active():
            lv = learner.begin_turn((match.id, side), state.turn, sit)
            if lv is not None:
                got = learner.choose(lv, state.turn, feature_vector(sit, model.features()), set(STYLES), prior)
                if got is not None:
                    chosen, pick = got
                    learner_info.update({"used": True, "probability": round(float(pick["p"]), 4), "greedy": bool(pick["greedy"]), "policy": pick["policy"]})
            stages["learner"] = f"real ({mode})" if pick else f"prior only ({learner.error or 'no episode'})"
        else:
            stages["learner"] = "off" if mode == "off" else f"unavailable ({learner.error})"                       # type: ignore[union-attr]
        cfg, say = self._say(cfg) if pick else (cfg, cfg.policy_say)
        learner_info["say"] = bool(pick and (say or cfg.council))
        if pick and not cfg.council:
            stages["learner"] += "" if say else ", without a say"
        note = None
        if ready is not None:
            final, info, note = decide(self.council, record, state, side, result, ready, running, value, chosen_style=chosen if pick else None, promoted=say,
                                       override_margin=cfg.override_margin, rng=self.rng, stages=stages)
        else:
            final, info = choose(result, self.rng, confidence=model.confidence(), chosen_style=chosen if say else None, style_bonus=cfg.style_bonus, temperature=cfg.temperature,
                             override_margin=cfg.override_margin, balance=cfg.balance)
        if lv is not None and pick is not None and final.style != chosen:
            learner.executed(lv, pick, final.style)                                       # type: ignore[union-attr]
            self.stats["overrides"] += 1
            learner_info["overridden"] = True
        ms = (time.perf_counter() - t0) * 1000.0
        self.stats["decisions"] += 1
        top = sorted(result.candidates, key=lambda c: c.score or c.mean, reverse=True)[:4]
        explanation = {
            "side": side, "turn": state.turn, "style": final.style, "styleLabel": STYLE_LABELS[final.style], "learnerChose": chosen, "learner": learner_info,
            "ms": round(ms, 1), "stages": stages, "tags": sorted(tags), "tactics": used, "priors": {s: round(prior[s], 3) for s in STYLES},
            "styleValues": {s: round(v, 3) for s, v in style_value.items()}, "opponent": {**model.view(), "key": opponent_kind(match, side), "ruleSet": match.rules.fingerprint()[:8]}, "search": {
                "samples": result.samples, "simulations": result.sims, "candidates": len(result.candidates), "securityLevel": round(result.security, 3), "effort": {"samples": samples, "perStyle": per_style, "governor": control},
                "lookaheadTurns": result.lookahead_turns, "evaluation": "hand-set" if cfg.weights is None else "learned",
                "lambda": info["lambda"], "probability": info["probability"], "overridden": info["overridden"], "truncated": result.truncated,
                "cacheHits": result.cache_hits, "evaluations": result.evaluations, "exhaustiveOpponent": result.exhaustive_opponent,
                # what the numbers are made of: a restricted matrix game over sampled opponent plans, not the whole game (the panel labels them so)
                "columns": result.samples, "stratifiedColumns": result.stratified_columns, "securityUpperBound": None if result.security_upper is None else round(result.security_upper, 3),
                "primalDualGap": None if result.gap is None else round(result.gap, 3), "finalWorstCase": info.get("worstCase"), "degenerate": info.get("degenerate", False)},
            "plan": {"value": round(final.mean, 3), "worstQuarter": round(final.worst, 3), "strategosRisk": round(final.risk, 3), "winChance": round(final.win, 3),
                     "loseChance": round(final.lose, 3), "moves": len(R.movement_orders(final.plan)), "slots": len(final.plan), "delays": final.plan.count(R.DELAY),
                     "worstColumn": round(min(final.row), 3) if final.row else None,
                     "sampledColumns": len(final.row)},
            "alternatives": [{"style": c.style, "value": round(c.mean, 3), "worst": round(c.worst, 3), "risk": round(c.risk, 3), "moves": len(R.movement_orders(c.plan))} for c in top],
        }
        if note is not None:
            explanation["council"] = note.view
        if advice:
            return list(final.plan), explanation
        if note is not None:
            self.notes[(match.id, side)] = note
        self.sealed[(match.id, side)] = {"plan": list(final.plan), "explanation": explanation}
        self.bridge.record({"ms": ms, "turn": state.turn, "stages": dict(stages), "degraded": any(not str(v).startswith(("real", "native", "off")) for v in stages.values())})
        return list(final.plan), explanation

    def decide_choice(self, match: Match, side: int) -> tuple[str, dict[str, Any]]:
        """The secret choice after both Strategoi fell. *Continue* wins or equals *stop* against either answer (stop only ever draws or concedes), so the SLAI
        player always continues, and says why."""
        return R.CONTINUE, {"side": side, "choice": R.CONTINUE, "reason": "Continuing is never worse than stopping: against 'stop' it wins, against 'continue' the game goes on, "
                                                                                       "while stopping can only draw or concede."}

    # ------------------------------------------------------------------------------------------------------------------ learning from what was revealed
    def observe(self, match: Match, record: dict[str, Any]) -> None:
        """A turn has been resolved: its reasoning may be shown, and every SLAI seat reads what its opponent really played."""
        paused = (record.get("outcome") or {}).get("kind") == "mutual"                    # the rest of the turn is still secret until both sides have chosen
        if not paused:
            self._unseal(match, record)
        notes = {side: note for side in (0, 1) if (note := self.notes.pop((match.id, side), None)) is not None and note.turn == record["turn"]}
        if not self._remembers() or (not record.get("slots") and not record.get("plans")):
            return
        rules = match.rules
        before = state_of(record, rules)
        for side in (0, 1):
            if match.kind(side) != "slai":
                continue
            if str(side) in record.get("reads", {}):
                continue
            foe = 1 - side
            plan = R.parse_plan(before, foe, record["plans"][foe])                  # understands delays as well as movements
            if paused:
                plan = plan[:len(record["slots"])]                                        # only what has been played: the rest may never be revealed
                if not plan:
                    continue
            model = self.book.get(opponent_key(match, side))
            game = model.games
            style = model.observe(before, foe, plan)
            note = notes.get(side)
            if note is not None and not paused:
                fell = before.strategos_alive(side) and match.state is not None and not match.state.strategos_alive(side)
                review(self.council, model.council, note, before, side, plan, style, game, lookahead=self.config.lookahead_turns, weights=self.config.weights, strategos_fell=fell)
                if note.running is None:
                    self.running.pop((match.id, side), None)
                else:
                    self.running[(match.id, side)] = note.running
            if self.config.opponent_learning == "persist":
                self.book.save(opponent_key(match, side))
            record.setdefault("reads", {})[str(side)] = {"opponentStyle": style, "stats": {k: round(v, 3) for k, v in plan_stats(before, foe, plan).items()}}

    def _remembers(self) -> bool:
        """Whether the opponent models learn. Switching learning off means nothing is recorded; a measurement that keeps its models in memory is independent of the learner."""
        return self.config.opponent_learning == "session" or (self.config.opponent_learning == "persist" and self.learner.mode != "off")

    def _unseal(self, match: Match, record: dict[str, Any]) -> None:
        """The turn is public: show the deployments (blind until the first turn is over) and the explanation of the decision that was played. A decision that came too late (another player's plan was used) is not shown as
        SLAI's, and the learner is told which style was really played, so it is not paid for a plan it did not carry out."""
        for side in (0, 1):
            deployment = self.sealed_deployment.pop((match.id, side), None)
            if deployment is not None:
                self.last_deployment[side] = deployment
            note = self.sealed.get((match.id, side))
            if note is None or note["explanation"]["turn"] > record["turn"]:
                continue
            del self.sealed[(match.id, side)]
            played = (record.get("plans") or (None, None))[side]
            if played is None or note["explanation"]["turn"] != record["turn"]:
                continue                                                                 # the turn never took place (a resignation or a forfeit)
            before = state_of(record, match.rules)
            plan = R.parse_plan(before, side, played)
            if plan == note["plan"]:
                self.last = note["explanation"]
            else:
                self.stats["late"] += 1
                self.learner.replaced((match.id, side), record["turn"], classify_plan(before, side, plan))

    def finish(self, match: Match) -> dict[str, Any]:
        """The game is over: pay the learner and let the opponent models settle."""
        out: dict[str, Any] = {}
        if match.history:
            self._unseal(match, match.history[-1])
        settled = any(d.get("kind") == "learning" for d in match.decisions)               # its results have been counted (a finished game may be opened again)
        winner = match.outcome.winner if match.outcome else None
        for side in (0, 1):
            if match.kind(side) != "slai":
                continue
            out[str(side)] = self.learner.finish((match.id, side), winner)
            key = opponent_key(match, side)
            if self._remembers() and not settled and out[str(side)].get("status") != "duplicate":
                model = self.book.get(key)
                model.end_game()
                running = self.running.get((match.id, side))
                if running is not None:
                    close_campaign(model.council, running.name, winner == side or (winner is None and running.best - running.start >= GAIN))
                if match.state is not None and match.state.formations[side] in R.FORMATION_NAMES[:-1]:      # a custom formation is not one of the arms
                    model.record_result(match.state.armies[side], match.state.formations[side], 0.5 if winner is None else 1.0 if winner == side else 0.0)
                if self.config.opponent_learning == "persist":
                    self.book.save(key)
        self._forget(match)
        self.bridge.flush()
        return out

    def abandon(self, match: Match) -> None:
        for side in (0, 1):
            if match.kind(side) == "slai":
                self.learner.abort((match.id, side), "abandoned")
        self._forget(match)

    def _forget(self, match: Match) -> None:
        for side in (0, 1):
            self.governors.pop((match.id, side), None)
            self.running.pop((match.id, side), None)
            self.notes.pop((match.id, side), None)
            self.sealed.pop((match.id, side), None)
            self.sealed_deployment.pop((match.id, side), None)

    # ------------------------------------------------------------------------------------------------------------------ reporting
    def status(self) -> dict[str, Any]:
        return {"stats": dict(self.stats), "config": {"thinkMs": self.config.think_ms, "samples": self.config.samples, "perStyle": self.config.per_style,
                                                      "styleBonus": self.config.style_bonus, "council": self.config.council, "balance": self.config.balance, "lookaheadTurns": self.config.lookahead_turns,
                                                      "evaluation": "hand-set" if self.config.weights is None else "learned"}, "promotion": self.promotion, "last": self.last, "tactics": self.tactics.status(), "learning": self.learner.status(),
                "agents": self.bridge.status(), "control": {f"{k[0]}:{k[1]}": g.view() for k, g in self.governors.items()}, "deployment": dict(self.last_deployment), "styles": [{"key": s, "label": STYLE_LABELS[s]} for s in STYLES],
                "models": {k: m.view() for k, m in self.book.models.items()}, "opponentLearning": self.config.opponent_learning,
                "modelsRecovered": dict(self.book.recovered)}
