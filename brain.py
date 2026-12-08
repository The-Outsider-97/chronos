"""The SLAI player: one decision pipeline that uses everything the SLAI integration offers, and says honestly which part of it ran.

For one turn (``SlaiBrain.decide_plan``), in order:

1. **Situation**    the public position, as facts and as tags (``heur.situation``, ``situation_tags``).
2. **Knowledge**    the tactics whose conditions hold, from the governed knowledge repository (``knowledge.TacticStore``); each biases some styles.
3. **Planning**     the HTN decomposes every style; a style with no feasible decomposition is masked out (``bridge.SlaiBridge.feasible_styles``).
4. **Opponent**     what this opponent has done so far, and in earlier games (``opponent.OpponentModel``), as a distribution over styles.
5. **Search**       candidate plans in every feasible style, each resolved by the real rules against sampled opponent plans (``search.run_search``).
6. **Learner**      SLAI's external learner picks the style to commit to, on top of the search's own value of each style and the tactics' bias (``learner``).
7. **Guardrails**   the choice must not be far worse than the best plan found; a plan that risks the Strategos gets a second opinion from the Collaborative Agent.
8. **Mixed play**   the plan is drawn from a mix of "best against the model" and an equilibrium mix, so that a read opponent cannot exploit it.

After the turn is revealed (``observe``), the opponent's plan is read and counted; after the game (``finish``) the learner is paid the result.
"""
from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from . import rules as R
from .bridge import SlaiBridge, facts_of
from .heur import Ctx, STYLES, STYLE_LABELS, build_plan, plan_stats, situation, situation_tags
from .knowledge import KnowledgeStoreError, TacticStore
from .learner import ChronosLearner, feature_vector
from .match import Match, tile_name
from .opponent import InvalidModel, OpponentModel
from .rules import Move, State
from .search import SearchResult, choose, run_search, simulate, solve_mix

PRIOR_SCALE = 4.0                  # value in [-1, 1] -> logit
TACTIC_SCALE = 1.5


@dataclass
class BrainConfig:
    opponent_learning: str = "persist"       # "persist": models learn and are saved; "session": they learn in memory and are never saved; "off": frozen, never updated
    think_ms: int = 1200
    samples: int = 28
    per_style: int = 5
    style_bonus: float = 0.07
    override_margin: float = 0.12
    temperature: float = 0.06
    plan_budget_s: float = 0.6
    risk_budget_s: float = 0.4
    lookahead_turns: int = 2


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


def state_of(record: dict[str, Any], rules: R.Rules, key: str = "before") -> State:
    return State(rules, record[key], record["turn"], bool(record.get("strategoiGoneBefore")), bool(record.get("suddenDeath")), record.get("formations"))


class SlaiBrain:
    def __init__(self, bridge: SlaiBridge, learner: ChronosLearner, tactics: TacticStore, book: ModelBook, config: BrainConfig | None = None, seed: int = 0) -> None:
        self.bridge, self.learner, self.tactics, self.book = bridge, learner, tactics, book
        self.config = config or BrainConfig()
        if self.config.opponent_learning not in OPPONENT_LEARNING:
            raise ValueError(f"opponent_learning is one of {OPPONENT_LEARNING}")
        self.rng = random.Random(seed)
        self.lock = threading.RLock()
        self.stats = {"decisions": 0, "overrides": 0, "vetoes": 0, "tactic_hits": 0, "masked": 0, "lite_knowledge": 0, "timeouts": 0}
        self.last: dict[str, Any] = {}

    # ------------------------------------------------------------------------------------------------------------------ the knowledge stage
    def _tactic_bias(self, tags: set[str], stages: dict[str, str]) -> tuple[dict[str, float], list[dict[str, Any]]]:
        by_id = self.tactics.by_id
        try:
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
    def select_formation(self, rules: R.Rules, side: int, opponent: str = "player", seed: int = 0) -> str:
        """Blind deployment: only rules and previously revealed opponent preferences are inputs.

        This is a bounded one-turn heuristic matrix, not a balance proof or an equilibrium of Chronos.
        Each formation is tested against every predefined opponent deployment with identical work.
        """
        rng = random.Random(f"{seed}:{rules.fingerprint()}:{side}:deployment")
        keys = R.FORMATION_NAMES[:-1]
        model = self.book.get(f"{opponent}:{rules.fingerprint()}")
        rows: list[list[float]] = []
        for own in keys:
            row = []
            for foe in keys:
                deployments = [R.formation_tiles(rules, s, own if s == side else foe) for s in (0, 1)]
                state = State.initial(rules, deployments)
                a = build_plan(Ctx(state, side), "core_rush", random.Random(0), noise=0.0, moves=rules.moves_per_turn)
                b = build_plan(Ctx(state, 1-side), "core_rush", random.Random(0), noise=0.0, moves=rules.moves_per_turn)
                row.append(simulate(state, side, a, b)[0])
            rows.append(row)
        mix, _ = solve_mix(rows)
        weights = [model.formation_counts[key] + 1.0 for key in keys]
        means = [sum(v*w for v, w in zip(row, weights))/sum(weights) for row in rows]
        best = max(means)
        distribution = [0.5 * probability + 0.5 * (1.0 if value >= best - 1e-9 else 0.0) / sum(v >= best - 1e-9 for v in means)
                        for probability, value in zip(mix, means)]
        return rng.choices(keys, distribution)[0]

    def decide_plan(self, match: Match, side: int) -> tuple[list[Move], dict[str, Any]]:
        t0 = time.perf_counter()
        cfg = self.config
        state = match.state
        if match.phase != "planning":
            raise R.RuleError("phase", "Strategic plans are generated after both formations are revealed.")
        stages: dict[str, str] = {}
        sit = situation(state, side)
        tags = situation_tags(sit)
        bias, used = self._tactic_bias(tags, stages)
        ctx = Ctx(state, side)
        foe_tiles = [state.pos[p] for p in ctx.foe_alive]
        extra = {"foe_in_reach": any(ctx.own_attack[t] for t in foe_tiles),
                 "foe_strategos_near": ctx.foe_strategos >= 0 and any(ctx.man[state.pos[p]][ctx.foe_strategos] <= 6 for p in ctx.alive if R.kind_of(p) != R.STRATEGOS)}
        feasible_map, how = self.bridge.feasible_styles(facts_of(sit, extra), cfg.plan_budget_s)
        stages["planning"] = how
        feasible = [s for s in STYLES if feasible_map.get(s)] or list(STYLES)
        masked = [s for s in STYLES if s not in feasible]
        self.stats["masked"] += len(masked)
        self.bridge.masked_total += len(masked)
        key_opp = opponent_key(match, side)
        model = self.book.get(key_opp)
        result = run_search(state, side, model, feasible, self.rng, per_style=cfg.per_style, samples=cfg.samples, time_limit_s=cfg.think_ms / 1000.0,
                            lookahead_turns=cfg.lookahead_turns)
        stages["search"] = f"real ({result.sims} simulations, {result.samples} opponent plans" + (", cut short)" if result.truncated else ")")
        if result.truncated:
            self.stats["timeouts"] += 1
        style_value = {s: max((c.mean for c in result.candidates if c.style == s), default=-1.0) for s in feasible}
        prior = {s: (PRIOR_SCALE * style_value[s] if s in style_value else -8.0) + TACTIC_SCALE * bias[s] for s in STYLES}
        # the learner
        learner_info: dict[str, Any] = {"mode": self.learner.mode, "used": False}
        chosen = max(feasible, key=lambda s: prior[s])
        lv = None
        pick: dict[str, Any] | None = None
        if self.learner.active():
            lv = self.learner.begin_turn((match.id, side), state.turn, sit)
            if lv is not None:
                got = self.learner.choose(lv, state.turn, feature_vector(sit, model.features()), set(feasible), prior)
                if got is not None:
                    chosen, pick = got
                    learner_info.update({"used": True, "probability": round(float(pick["p"]), 4), "greedy": bool(pick["greedy"]), "policy": pick["policy"]})
            stages["learner"] = "real (" + self.learner.mode + ")" if pick else f"prior only ({self.learner.error or 'no episode'})"
        else:
            stages["learner"] = "off" if self.learner.mode == "off" else f"unavailable ({self.learner.error})"
        final, info = choose(result, self.rng, confidence=model.confidence(), chosen_style=chosen, style_bonus=cfg.style_bonus, temperature=cfg.temperature,
                             override_margin=cfg.override_margin)
        # the risk second opinion
        risk_note = "not needed"
        if final.risk >= 0.4 and not state.strategoi_gone and final.win < 1.0:
            verdict, how_r = self.bridge.risk_opinion(final.risk, {"turn": state.turn, "side": side, "style": final.style}, cfg.risk_budget_s)
            stages["collaborative"] = how_r
            risk_note = f"{verdict}: {how_r}"
            if verdict == "veto":
                safer = [c for c in result.candidates if c.risk < final.risk and c.mean >= final.mean - 0.25 and c.lose <= final.lose]
                if safer:
                    final = min(safer, key=lambda c: (c.risk, -c.mean))
                    self.stats["vetoes"] += 1
                    info["vetoed"] = True
        else:
            stages["collaborative"] = "not needed" if self.bridge.usable("collaborative") else "off"
        if lv is not None and pick is not None and final.style != chosen:
            self.learner.executed(lv, pick, final.style)
            self.stats["overrides"] += 1
            learner_info["overridden"] = True
        ms = (time.perf_counter() - t0) * 1000.0
        self.stats["decisions"] += 1
        top = sorted(result.candidates, key=lambda c: c.score or c.mean, reverse=True)[:4]
        explanation = {
            "side": side, "turn": state.turn, "style": final.style, "styleLabel": STYLE_LABELS[final.style], "learnerChose": chosen, "learner": learner_info,
            "ms": round(ms, 1), "stages": stages, "tags": sorted(tags), "tactics": used, "masked": masked, "priors": {s: round(prior[s], 3) for s in STYLES},
            "styleValues": {s: round(v, 3) for s, v in style_value.items()}, "opponent": {**model.view(), "key": opponent_kind(match, side), "ruleSet": match.rules.fingerprint()[:8]}, "search": {
                "samples": result.samples, "simulations": result.sims, "candidates": len(result.candidates), "securityLevel": round(result.security, 3),
                "lookaheadTurns": result.lookahead_turns,
                "lambda": info["lambda"], "probability": info["probability"], "overridden": info["overridden"], "truncated": result.truncated,
                "cacheHits": result.cache_hits, "evaluations": result.evaluations, "exhaustiveOpponent": result.exhaustive_opponent,
                # what the numbers are made of: a restricted matrix game over sampled opponent plans, not the whole game (the panel labels them so)
                "columns": result.samples, "stratifiedColumns": result.stratified_columns, "securityUpperBound": None if result.security_upper is None else round(result.security_upper, 3),
                "primalDualGap": None if result.gap is None else round(result.gap, 3), "finalWorstCase": info.get("worstCase"), "degenerate": info.get("degenerate", False)},
            "plan": {"value": round(final.mean, 3), "worstQuarter": round(final.worst, 3), "strategosRisk": round(final.risk, 3), "winChance": round(final.win, 3),
                     "loseChance": round(final.lose, 3), "moves": len(R.movement_orders(final.plan)), "slots": len(final.plan), "delays": final.plan.count(R.DELAY),
                     "worstColumn": round(min(final.row), 3) if final.row else None,
                     "sampledColumns": len(final.row)},
            "risk": risk_note, "alternatives": [{"style": c.style, "value": round(c.mean, 3), "worst": round(c.worst, 3), "risk": round(c.risk, 3), "moves": len(R.movement_orders(c.plan))} for c in top],
        }
        self.last = explanation
        self.bridge.record({"ms": ms, "turn": state.turn, "stages": dict(stages), "degraded": any(not str(v).startswith(("real", "off", "not needed")) for v in stages.values())})
        return list(final.plan), explanation

    def decide_choice(self, match: Match, side: int) -> tuple[str, dict[str, Any]]:
        """The secret choice after both Strategoi fell. *Continue* wins or equals *stop* against either answer (stop only ever draws or concedes), so the SLAI
        player always continues, and says why."""
        return R.CONTINUE, {"side": side, "choice": R.CONTINUE, "reason": "Continuing is never worse than stopping: against 'stop' it wins, against 'continue' the game goes on, "
                                                                                       "while stopping can only draw or concede."}

    # ------------------------------------------------------------------------------------------------------------------ learning from what was revealed
    def observe(self, match: Match, record: dict[str, Any]) -> None:
        """A turn has been resolved: every SLAI seat reads what its opponent really played."""
        if self.learner.mode == "off" or self.config.opponent_learning == "off" or (not record.get("slots") and not record.get("plans")):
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
            model = self.book.get(opponent_key(match, side))
            style = model.observe(before, foe, plan)
            if self.config.opponent_learning == "persist":
                self.book.save(opponent_key(match, side))
            record.setdefault("reads", {})[str(side)] = {"opponentStyle": style, "stats": {k: round(v, 3) for k, v in plan_stats(before, foe, plan).items()}}

    def finish(self, match: Match) -> dict[str, Any]:
        """The game is over: pay the learner and let the opponent models settle."""
        out: dict[str, Any] = {}
        winner = match.outcome.winner if match.outcome else None
        for side in (0, 1):
            if match.kind(side) != "slai":
                continue
            out[str(side)] = self.learner.finish((match.id, side), winner)
            key = opponent_key(match, side)
            if self.learner.mode != "off" and self.config.opponent_learning != "off" and out[str(side)].get("status") == "finished":
                self.book.get(key).end_game()
                if self.config.opponent_learning == "persist":
                    self.book.save(key)
        self.bridge.flush()
        return out

    def abandon(self, match: Match) -> None:
        for side in (0, 1):
            if match.kind(side) == "slai":
                self.learner.abort((match.id, side), "abandoned")

    # ------------------------------------------------------------------------------------------------------------------ reporting
    def status(self) -> dict[str, Any]:
        return {"stats": dict(self.stats), "config": {"thinkMs": self.config.think_ms, "samples": self.config.samples, "perStyle": self.config.per_style,
                                                      "styleBonus": self.config.style_bonus}, "last": self.last, "tactics": self.tactics.status(), "learning": self.learner.status(),
                "agents": self.bridge.status(), "styles": [{"key": s, "label": STYLE_LABELS[s]} for s in STYLES],
                "models": {k: m.view() for k, m in self.book.models.items()}, "opponentLearning": self.config.opponent_learning,
                "modelsRecovered": dict(self.book.recovered)}
