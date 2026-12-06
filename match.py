"""One game of Chronos from the first plan to the last: whose turn it is to plan, what is still secret, how a turn is recorded, and how a game ends.

The match never decides *what* a player plays. Plans arrive from outside (a person through the server, the NPC, the SLAI player) and are validated by
``rules.validate_plan``; the match only keeps them secret until both are in, resolves them with ``rules.resolve_turn`` and records everything a replay needs.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Sequence

from . import rules as R
from .rules import Move, Outcome, Rules, State

MODES = ("player-slai", "npc-slai", "player-npc")
MODE_LABELS = {"player-slai": "Player v. SLAI", "npc-slai": "NPC v. SLAI", "player-npc": "Player v. NPC"}
SEAT_KINDS = ("player", "npc", "slai")
PLANNING, CHOICE, OVER = "planning", "choice", "over"


def seats_for(mode: str, human_side: int = 0, npc_level: str = "veteran") -> list[dict[str, Any]]:
    """Who sits where. In ``player-*`` modes the person sits on ``human_side``; in ``npc-slai`` the NPC sits on it."""
    if mode not in MODES:
        raise R.RuleError("mode", f"The mode is one of {', '.join(MODES)}.")
    if human_side not in (0, 1):
        raise R.RuleError("side", "Side is 0 (Player 1) or 1 (Player 2).")
    first, second = {"player-slai": ("player", "slai"), "npc-slai": ("npc", "slai"), "player-npc": ("player", "npc")}[mode]
    out: list[dict[str, Any] | None] = [None, None]
    out[human_side], out[1 - human_side] = {"kind": first}, {"kind": second}
    for seat in out:
        assert seat is not None
        if seat["kind"] == "npc":
            seat["level"] = npc_level
    return [s for s in out if s is not None]


def tile_name(size: int, tile: int) -> str:
    r, c = divmod(tile, size)
    return f"{chr(ord('A') + c)}{r + 1}"


@dataclass
class Match:
    id: str
    mode: str
    rules: Rules
    seats: list[dict[str, Any]]
    seed: int = 0
    state: State = field(init=False)
    phase: str = PLANNING
    plans: list[list[Move] | None] = field(default_factory=lambda: [None, None])
    choices: list[str | None] = field(default_factory=lambda: [None, None])
    history: list[dict[str, Any]] = field(default_factory=list)
    outcome: Outcome | None = None
    created: float = field(default_factory=time.time)
    decisions: list[dict[str, Any]] = field(default_factory=list)      # what the AI seats decided and why, per turn (public only after the turn is resolved)
    _paused: dict[str, Any] | None = None
    rules_version: str = R.RULES_VERSION

    def __post_init__(self) -> None:
        self.state = State.initial(self.rules)

    # ------------------------------------------------------------------------------------------------------------------ seats
    def kind(self, side: int) -> str:
        return str(self.seats[side]["kind"])

    def person_sides(self) -> list[int]:
        return [s for s in (0, 1) if self.kind(s) == "player"]

    @property
    def turn(self) -> int:
        return self.state.turn

    @property
    def over(self) -> bool:
        return self.phase == OVER

    # ------------------------------------------------------------------------------------------------------------------ planning
    def submit_plan(self, side: int, plan: Sequence[Move]) -> None:
        if self.phase != PLANNING:
            raise R.RuleError("phase", "Plans are only taken while a turn is being planned.")
        if self.plans[side] is not None:
            raise R.RuleError("already_planned", "This side has already planned this turn.")
        R.validate_plan(self.state, side, plan)
        self.plans[side] = list(plan)

    def withdraw_plan(self, side: int) -> None:
        if self.phase == PLANNING:
            self.plans[side] = None

    def ready(self) -> bool:
        return self.phase == PLANNING and self.plans[0] is not None and self.plans[1] is not None

    # ------------------------------------------------------------------------------------------------------------------ resolving
    def resolve(self) -> dict[str, Any]:
        """Reveal and resolve both plans. Returns the turn's record (also appended to ``history``); the turn may pause for the secret choice."""
        if not self.ready():
            raise R.RuleError("not_ready", "Both sides must plan before the turn is resolved.")
        plans = [list(self.plans[0] or []), list(self.plans[1] or [])]
        record: dict[str, Any] = {"turn": self.state.turn, "suddenDeath": self.state.sudden_death, "strategoiGoneBefore": self.state.strategoi_gone, "before": list(self.state.pos),
                                  "scoringPotentialBefore": list(R.scoring_potential(self.state)), "alternativeVictoryBefore": R.alternative_victory_active(self.state),
                                  "plans": [R.plan_view(self.rules.size, p) for p in plans], "slots": [], "choices": None, "outcome": None,
                                  "after": None, "points": None}
        self.plans = [None, None]
        self.history.append(record)
        self._paused = {"plans": plans}
        return self._continue(record, 0)

    def _continue(self, record: dict[str, Any], start: int) -> dict[str, Any]:
        assert self._paused is not None
        plans = self._paused["plans"]
        res = R.resolve_turn(self.state, plans, start_slot=start)
        record["slots"].extend(res.slots)
        end = res.outcome
        if end is not None and end.kind == "mutual":
            self.phase, self._paused["next"] = CHOICE, res.next_slot
            self.choices = [None, None]
            record["outcome"] = end.view()
            self._snapshot(record)
            return record
        if end is not None and end.kind == "sudden_death":
            record["note"] = end.detail
        end = R.finish_turn_outcome(self.state, end, was_sudden_death=bool(record.get("suddenDeath")))
        self._paused = None
        record["outcome"] = end.view() if end is not None else None
        self._snapshot(record)
        if end is not None:
            self.outcome, self.phase = end, OVER
        else:
            self.state.turn += 1
            self.phase = PLANNING
        return record

    def _snapshot(self, record: dict[str, Any]) -> None:
        record["after"] = list(self.state.pos)
        record["points"] = list(self.state.core_points())
        record["scoringPotential"] = list(R.scoring_potential(self.state))
        record["alternativeVictory"] = R.alternative_victory_active(self.state)
        record["rulesVersion"] = self.rules_version

    # ------------------------------------------------------------------------------------------------------------------ the secret choice
    def submit_choice(self, side: int, choice: str) -> dict[str, Any] | None:
        """One side's secret choice after both Strategoi fell. Returns the turn's record once both choices are in and have been applied."""
        if self.phase != CHOICE or self._paused is None:
            raise R.RuleError("phase", "There is no choice to make.")
        if choice not in R.CHOICES:
            raise R.RuleError("choice", "Choose 'continue' or 'stop'.")
        if self.choices[side] is not None:
            raise R.RuleError("already_chose", "This side has already chosen.")
        self.choices[side] = choice
        if self.choices[0] is None or self.choices[1] is None:
            return None
        record = self.history[-1]
        record["choices"] = list(self.choices)
        end = R.mutual_outcome(self.choices[0], self.choices[1])  # type: ignore[arg-type]
        if end is not None:
            self._paused = None
            record["outcome"] = end.view()
            self.outcome, self.phase = end, OVER
            return record
        self.state.strategoi_gone = True
        self.phase = PLANNING                                                    # (the turn goes on; ``_continue`` sets the phase again where needed)
        nxt = self._paused["next"]
        record["outcome"] = None
        return self._continue(record, nxt)

    def resign(self, side: int) -> dict[str, Any]:
        """``side`` gives the game up: the other side wins. Allowed in any phase before the end."""
        if self.phase == OVER:
            raise R.RuleError("phase", "The game is already over.")
        end = Outcome("win", 1 - side, "resigned", f"Player {side + 1} resigned.")
        record = {"turn": self.state.turn, "suddenDeath": self.state.sudden_death, "before": list(self.state.pos), "after": list(self.state.pos), "plans": [[], []], "slots": [],
                  "choices": None, "outcome": end.view(), "points": self.points(), "note": "resigned"}
        self.history.append(record)
        self.plans, self._paused = [None, None], None
        self.outcome, self.phase = end, OVER
        return record

    def needs_choice(self, side: int) -> bool:
        return self.phase == CHOICE and self.choices[side] is None

    # ------------------------------------------------------------------------------------------------------------------ views
    def points(self) -> list[int]:
        return list(self.state.core_points())

    def board(self) -> dict[str, Any]:
        s = self.state
        return {"size": self.rules.size, "turn": s.turn, "suddenDeath": s.sudden_death, "strategoiGone": s.strategoi_gone, "points": self.points(),
                "pieces": R.tiles_view(s), "centreHolder": s.centre_holder(),
                "scoringPotential": list(R.scoring_potential(s)), "alternativeVictory": self.rules_version == R.RULES_VERSION and R.alternative_victory_active(s)}

    def required(self, side: int) -> dict[str, int]:
        low, high = R.required_moves(self.state, side)
        return {"min": low, "max": high}

    def view(self, viewer: int | None = None, *, history_from: int = 0) -> dict[str, Any]:
        """What a client may see. Plans in progress are never included: a side's plan becomes public only inside the record of the resolved turn."""
        return {"id": self.id, "mode": self.mode, "modeLabel": MODE_LABELS[self.mode], "seats": self.seats, "seed": self.seed, "phase": self.phase,
                "rules": {"size": self.rules.size, "movesPerTurn": self.rules.moves_per_turn, "winPoints": self.rules.win_points, "maxTurns": self.rules.max_turns,
                          "version": self.rules_version},
                "board": self.board(), "planned": [p is not None for p in self.plans], "needsChoice": [self.needs_choice(0), self.needs_choice(1)],
                "required": [self.required(0), self.required(1)], "outcome": self.outcome.view() if self.outcome else None,
                "history": self.history[history_from:], "historyFrom": history_from, "turns": len(self.history), "viewer": viewer}

    def summary(self) -> dict[str, Any]:
        o = self.outcome
        return {"id": self.id, "mode": self.mode, "modeLabel": MODE_LABELS[self.mode], "seats": self.seats, "turns": len(self.history), "phase": self.phase,
                "winner": o.winner if o else None, "reason": o.reason if o else None, "points": self.points(), "pieces": [self.state.count(0), self.state.count(1)],
                "created": self.created, "size": self.rules.size}

    # ------------------------------------------------------------------------------------------------------------------ persistence
    def to_json(self) -> dict[str, Any]:
        return {"id": self.id, "mode": self.mode, "rulesVersion": self.rules_version, "rules": {"size": self.rules.size, "moves": self.rules.moves_per_turn, "win": self.rules.win_points,
                                                             "max": self.rules.max_turns}, "seats": self.seats, "seed": self.seed, "phase": self.phase,
                "pos": self.state.pos, "turn": self.state.turn, "gone": self.state.strategoi_gone, "sd": self.state.sudden_death,
                "choices": self.choices, "history": self.history, "outcome": self.outcome.view() if self.outcome else None, "created": self.created,
                "decisions": self.decisions, "paused": None if self._paused is None else {"plans": [[(p, d) for p, d in pl] for pl in self._paused["plans"]],
                                                                                              "next": self._paused.get("next", 0)}}

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "Match":
        version = data.get("rulesVersion", "chronos.rules.v1")
        if version != R.RULES_VERSION and data["phase"] != OVER:
            raise R.RuleError("rules_version", "This unfinished game uses older Chronos rules. Start a new game; completed games remain available for replay.")
        r = data["rules"]
        m = cls(data["id"], data["mode"], Rules(r["size"], r["moves"], r["win"], r["max"]), data["seats"], data.get("seed", 0))
        m.state = State(m.rules, data["pos"], data["turn"], data["gone"], data["sd"])
        m.phase, m.choices, m.history, m.created = data["phase"], list(data["choices"]), list(data["history"]), data.get("created", time.time())
        m.decisions = list(data.get("decisions", []))
        m.rules_version = version
        if data.get("outcome"):
            o = data["outcome"]
            m.outcome = Outcome(o["kind"], o["winner"], o["reason"], o.get("detail", ""))
        if data.get("paused"):
            m._paused = {"plans": [[(p, d) for p, d in pl] for pl in data["paused"]["plans"]], "next": data["paused"]["next"]}
        return m


# ---------------------------------------------------------------------------------------------------------------------------------------- log text
OUTCOME_WORDS = {R.MOVED: "moves to", R.VOID: "is gone, move wasted", R.BLOCKED: "cannot jump an enemy to", R.CANCELLED: "is cancelled (a friend stands on)",
                 R.CLASH: "collides on", R.BRACED: "hits a braced enemy on"}


def describe_turn(record: dict[str, Any], size: int) -> list[str]:
    """Plain sentences for the log panel, one per move, in slot order."""
    lines = [f"Turn {record['turn']}" + (" (Sudden Death)" if record.get("suddenDeath") else "")]
    names = ("P1", "P2")
    for slot in record["slots"]:
        for m in slot["moves"]:
            where = tile_name(size, m["to"])
            lines.append(f"  slot {slot['slot'] + 1}: {names[m['side']]} {m['piece']} {OUTCOME_WORDS.get(m['outcome'], m['outcome'])} {where}")
        if slot["eliminated"]:
            lines.append(f"    eliminated: {', '.join(slot['eliminated'])}")
    if record.get("note"):
        lines.append("  " + str(record["note"]))
    end = record.get("outcome")
    if end:
        lines.append("  " + (end.get("detail") or end.get("reason", "")))
    return lines
