"""What the SLAI player has learned about the one it plays against.

Every revealed plan is read as a *style* (``heur.classify_plan``: which weighting would have liked those moves) and counted, with older turns fading. From the
counts come the distribution the search samples the opponent's next plan from, and a few numbers the learner sees (aggression, core preference, how often the
Strategos moves). The model is saved per kind of opponent (``player``, ``npc:veteran``, ``slai`` ...) and loaded again next game, so a second game against the
same opponent starts with what the first one taught.
"""
from __future__ import annotations

import math
import random
import hashlib
import json
from typing import Any

from . import rules as R
from .heur import Ctx, STYLES, build_plan, classify_plan, plan_stats, random_plan
from .rules import Move, State

DECAY = 0.93                   # weight of a turn one turn later
PRIOR = 0.5                    # pseudo-count per style before anything is seen
CONFIDENCE_HALF = 8.0          # turns observed at which the model is trusted half-way
MODEL_SCHEMA = "chronos.opponent.v2"


class OpponentModel:
    def __init__(self, key: str, data: dict[str, Any] | None = None) -> None:
        self.key = key
        self.counts: dict[str, float] = {s: 0.0 for s in STYLES}
        self.turns = 0.0
        self.games = 0
        self.moves_mean = 3.5
        self.strategos_rate = 0.1
        self.onto_enemy_rate = 0.1
        self.random_share = 0.1
        self.pred_hits = 0
        self.pred_total = 0
        self.brier = 1.0 - 1.0 / len(STYLES)
        self.openings: dict[str, dict[str, Any]] = {}
        self.centre_rate = 0.0
        if data and data.get("schema") == MODEL_SCHEMA and data.get("rules") == R.RULES_VERSION:
            self.counts.update({k: float(v) for k, v in data.get("counts", {}).items() if k in self.counts})
            self.turns = float(data.get("turns", 0.0))
            self.games = int(data.get("games", 0))
            self.moves_mean = float(data.get("moves_mean", self.moves_mean))
            self.strategos_rate = float(data.get("strategos_rate", self.strategos_rate))
            self.onto_enemy_rate = float(data.get("onto_enemy_rate", self.onto_enemy_rate))
            self.pred_hits = int(data.get("pred_hits", 0))
            self.pred_total = int(data.get("pred_total", 0))
            self.brier = float(data.get("brier", self.brier))
            self.centre_rate = float(data.get("centre_rate", 0.0))
            self.openings = dict(list(data.get("openings", {}).items())[-64:])

    # ---- learning
    def observe(self, state_before: State, side: int, plan: list[Move]) -> str:
        """Read the plan ``side`` just played (from the position it was made in) and update the model; returns the style it was read as."""
        style = classify_plan(state_before, side, plan)
        forecast = self.distribution()
        if self.turns >= 1.0:                                       # score the model's own forecast before it learns from the answer
            self.pred_total += 1
            self.pred_hits += 1 if self.top_style() == style else 0
            score = sum((forecast[s] - float(s == style)) ** 2 for s in STYLES)
            self.brier += 0.2 * (score - self.brier)
        # Surprising observations reduce stale evidence faster; varied opponents retain low confidence.
        decay = 0.65 if self.turns >= 4 and forecast[style] < 0.08 else DECAY
        for s in self.counts:
            self.counts[s] *= decay
        self.counts[style] += 1.0
        self.turns = self.turns * 0.995 + 1.0
        st = plan_stats(state_before, side, plan)
        a = 0.2
        self.moves_mean += a * (st["moves"] - self.moves_mean)
        self.strategos_rate += a * (min(1.0, st["strategos"]) - self.strategos_rate)
        self.onto_enemy_rate += a * (min(1.0, st["onto_enemy"]) - self.onto_enemy_rate)
        centre = state_before.rules.mid * state_before.rules.size + state_before.rules.mid
        self.centre_rate += a * (float(any(dst == centre for _, dst in plan)) - self.centre_rate)
        if state_before.turn <= 4:
            key = self._opening_key(state_before, side)
            entry = self.openings.get(key)
            encoded = [[p % R.PIECES_PER_SIDE, d] for p, d in plan]
            if entry is not None and entry.get("plan") == encoded:
                entry["count"] = min(20, entry["count"] + 1)
            else:
                self.openings[key] = {"plan": encoded, "count": 1}
            if len(self.openings) > 64:
                self.openings.pop(next(iter(self.openings)))
        return style

    def end_game(self) -> None:
        self.games += 1
        for s in self.counts:                                       # keep the lessons, soften them: the next game is a fresh start with a prejudice
            self.counts[s] *= 0.6
        self.turns *= 0.6

    # ---- reading
    def confidence(self) -> float:
        support = sum(self.counts.values())
        uniform = 1.0 - 1.0 / len(STYLES)
        skill = max(0.0, min(1.0, 1.0 - self.brier / uniform))
        return support / (support + CONFIDENCE_HALF) * skill

    def distribution(self) -> dict[str, float]:
        total = sum(self.counts.values()) + PRIOR * len(STYLES)
        return {s: (self.counts[s] + PRIOR) / total for s in STYLES}

    def entropy(self) -> float:
        d = self.distribution().values()
        return -sum(p * math.log(p) for p in d) / math.log(len(STYLES))

    def features(self) -> dict[str, float]:
        d = self.distribution()
        return {"aggression": d["hunt"] + d["trade"] + d["contest"], "core_pref": d["core_rush"] + d["core_hold"], "defence": d["guard"],
                "strategos_activity": self.strategos_rate, "confidence": self.confidence(), "predictability": 1.0 - self.entropy()}

    def top_style(self) -> str:
        d = self.distribution()
        return max(d, key=d.get)  # type: ignore[arg-type]

    # ---- sampling the opponent's next plan
    def sample_plan(self, state: State, side: int, rng: random.Random, ctx: Ctx | None = None) -> list[Move]:
        """A plan ``side`` (the opponent) might play from ``state``: a style drawn from the model, built with that style's own noise; sometimes anything legal."""
        entry = self.openings.get(self._opening_key(state, side)) if state.turn <= 4 else None
        if entry and entry["count"] >= 3 and rng.random() < min(0.35, (entry["count"] - 2) / 20.0):
            plan = [(side * R.PIECES_PER_SIDE + p, d) for p, d in entry["plan"]]
            try:
                R.validate_plan(state, side, plan)
                return plan
            except R.RuleError:
                pass
        if rng.random() < self.random_share * (1.0 - 0.5 * self.confidence()):
            return random_plan(state, side, rng)
        d = self.distribution()
        style = rng.choices(STYLES, [d[s] for s in STYLES])[0]
        low, high = R.required_moves(state, side)
        n = max(low, min(high, int(round(self.moves_mean + rng.choice((-1, 0, 0, 1))))))
        return build_plan(ctx or Ctx(state, side), style, rng, moves=n)

    def to_json(self) -> dict[str, Any]:
        return {"schema": MODEL_SCHEMA, "rules": R.RULES_VERSION, "brier": self.brier, "openings": self.openings, "centre_rate": self.centre_rate,
                "counts": {k: round(v, 4) for k, v in self.counts.items()}, "turns": round(self.turns, 3), "games": self.games, "moves_mean": round(self.moves_mean, 3),
                "strategos_rate": round(self.strategos_rate, 4), "onto_enemy_rate": round(self.onto_enemy_rate, 4), "pred_hits": self.pred_hits,
                "pred_total": self.pred_total}

    def view(self) -> dict[str, Any]:
        return {"key": self.key, "games": self.games, "turnsSeen": round(self.turns, 1), "confidence": round(self.confidence(), 3),
                "distribution": {k: round(v, 3) for k, v in self.distribution().items()}, "likelyStyle": self.top_style(), "movesMean": round(self.moves_mean, 2),
                "strategosRate": round(self.strategos_rate, 3), "forecastHits": self.pred_hits, "forecastTotal": self.pred_total,
                "forecastBrier": round(self.brier, 4), "centreRate": round(self.centre_rate, 3), "openingPositions": len(self.openings),
                "features": {k: round(v, 3) for k, v in self.features().items()}}

    @staticmethod
    def _opening_key(state: State, side: int) -> str:
        # Public position only; never a pending plan, a match object or a human identity.
        data = (state.rules.size, state.turn, side, state.key())
        return hashlib.sha256(json.dumps(data).encode()).hexdigest()[:24]
