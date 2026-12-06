"""The rules of Chronos: the one authority on what a move, a clash and a win are. Everything else (the NPC, the SLAI player's search, the server, the tests)
asks this module; nothing re-implements a rule.

Board and pieces
    A square board (9x9; 11x11 and 13x13 are accepted variants), the middle 3x3 is the *core* and its middle tile the *centre* (x2). Each side has nine pieces
    on its home row, in the order  Scout Scout Scout Warden Strategos Warden Scout Scout Scout. Values: Strategos 3, Warden 2, Scout 1.
    Strategos moves one adjacent tile in any of eight directions. A Scout moves up to two tiles orthogonally or one diagonally; a Warden moves one tile orthogonally.

A turn
    Both sides secretly write a plan of moves (at most five, never the same piece twice, at least one). With fewer than five pieces a side must move every
    piece it has. The plans are then resolved *slot by slot*: slot k reveals and resolves the k-th move of each side at the same time.

Resolving one slot (see ``resolve_slot``), in this order for each move
    1. the piece is already gone                           -> *void*       (the move is spent)
    2. a two-tile move across a tile held by an enemy       -> *blocked*    (jumping over an enemy is not allowed; over a friend it is)
    3. the destination holds one of the mover's own pieces  -> *cancelled*  (no friendly elimination: the first piece there stays)
    4. otherwise the piece goes.
    Then: two moves to the same tile eliminate both pieces; a piece landing on an enemy that is *not moving this slot* ("braced") eliminates both; an enemy
    that moves away this slot is not there any more. Whenever a Strategos is eliminated its owner loses the game (the "Strategos exception"); if both
    Strategoi are eliminated in the same slot each player secretly chooses *continue* or *stop* (``mutual_outcome``).

Winning (checked after every slot, in this order)
    Strategos eliminated  ->  annihilation (a side with no piece left; both sides empty is a draw)  ->  five core points. When both sides have five or
    more at once: the side on the centre wins, else the side that used fewer pieces for its points, else a Sudden Death turn (most core points after one
    more full turn wins, equal is a draw). Below the target, if either side's remaining scoring potential is insufficient, the first core-point lead wins.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Iterable, Sequence

SCOUT, WARDEN, STRATEGOS = 0, 1, 2
KIND_NAMES = ("scout", "warden", "strategos")
VALUE = (1, 2, 3)
LINEUP = (SCOUT, SCOUT, SCOUT, WARDEN, STRATEGOS, WARDEN, SCOUT, SCOUT, SCOUT)
PIECES_PER_SIDE = 9
SIDE_LETTERS = ("A", "B")
SIZES = (9, 11, 13)
RULES_VERSION = "chronos.rules.v2"
STRATEGOS_DIRECTIONS = ((-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1))

CONTINUE, STOP = "continue", "stop"
CHOICES = (CONTINUE, STOP)


class RuleError(ValueError):
    """A plan or choice that breaks a rule; ``code`` is stable (the client and the tests rely on it)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


@dataclass(frozen=True)
class Rules:
    size: int = 9
    moves_per_turn: int = 5
    win_points: int = 5
    max_turns: int = 40                 # an improvement on the printed rules, which have no end for a standoff: see ``adjudicate_turn_limit``

    def __post_init__(self) -> None:
        if self.size not in SIZES:
            raise RuleError("board_size", f"The board is {', '.join(map(str, SIZES))} tiles wide.")
        if not 1 <= self.moves_per_turn <= PIECES_PER_SIDE or not 1 <= self.win_points <= 40 or not 4 <= self.max_turns <= 400:
            raise RuleError("rules", "Moves per turn, points to win and the turn limit are out of range.")

    @property
    def mid(self) -> int:
        return self.size // 2

    @property
    def offset(self) -> int:
        return (self.size - PIECES_PER_SIDE) // 2

    @property
    def home_rows(self) -> tuple[int, int]:
        return (0, self.size - 1)

    @property
    def core_lo(self) -> int:
        return self.mid - 1

    @property
    def core_hi(self) -> int:
        return self.mid + 1


# ---------------------------------------------------------------------------------------------------------------------------------------- pieces
def owner_of(piece: int) -> int:
    return piece // PIECES_PER_SIDE


def kind_of(piece: int) -> int:
    return LINEUP[piece % PIECES_PER_SIDE]


def piece_id(piece: int) -> str:
    return f"{SIDE_LETTERS[owner_of(piece)]}{piece % PIECES_PER_SIDE + 1}"


def piece_from_id(text: Any) -> int:
    if isinstance(text, str) and len(text) == 2 and text[0] in SIDE_LETTERS and text[1] in "123456789":
        return SIDE_LETTERS.index(text[0]) * PIECES_PER_SIDE + int(text[1]) - 1
    raise RuleError("piece", f"'{text}' is not a piece (A1..A9 or B1..B9).")


def strategos_of(side: int) -> int:
    return side * PIECES_PER_SIDE + LINEUP.index(STRATEGOS)


# ---------------------------------------------------------------------------------------------------------------------------------------- geometry
@lru_cache(maxsize=None)
def reach_table(size: int) -> tuple[tuple[tuple[tuple[int, int], ...], ...], ...]:
    """Geometry indexed by piece kind, then tile. Only Scouts have a crossed middle tile."""
    long_: list[tuple[tuple[int, int], ...]] = []
    short: list[tuple[tuple[int, int], ...]] = []
    strategos: list[tuple[tuple[int, int], ...]] = []
    for r in range(size):
        for c in range(size):
            lo: list[tuple[int, int]] = []
            sh: list[tuple[int, int]] = []
            for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                r1, c1, r2, c2 = r + dr, c + dc, r + 2 * dr, c + 2 * dc
                if 0 <= r1 < size and 0 <= c1 < size:
                    sh.append((r1 * size + c1, -1))
                    lo.append((r1 * size + c1, -1))
                    if 0 <= r2 < size and 0 <= c2 < size:
                        lo.append((r2 * size + c2, r1 * size + c1))
            for dr, dc in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
                r1, c1 = r + dr, c + dc
                if 0 <= r1 < size and 0 <= c1 < size:
                    lo.append((r1 * size + c1, -1))
            long_.append(tuple(lo))
            short.append(tuple(sh))
            strategos.append(tuple(((r + dr) * size + c + dc, -1) for dr, dc in STRATEGOS_DIRECTIONS
                                    if 0 <= r + dr < size and 0 <= c + dc < size))
    return tuple(long_), tuple(short), tuple(strategos)


def reach(size: int, kind: int, cell: int) -> tuple[tuple[int, int], ...]:
    return reach_table(size)[kind][cell]


def middle_of(size: int, kind: int, src: int, dst: int) -> int | None:
    """The tile crossed by the move, ``-1`` when it crosses none, ``None`` when the move is not one the piece can make."""
    for d, mid in reach(size, kind, src):
        if d == dst:
            return mid
    return None


def rc(size: int, cell: int) -> tuple[int, int]:
    return divmod(cell, size)


def in_core(rules: Rules, cell: int) -> bool:
    return modifier(rules, cell) > 0


@lru_cache(maxsize=3)
def modifier_table(size: int) -> tuple[int, ...]:
    mid = size // 2
    return tuple(2 if r == mid and c == mid else int(abs(r - mid) <= 1 and abs(c - mid) <= 1)
                 for r in range(size) for c in range(size))


def modifier(rules: Rules, cell: int) -> int:
    """The core multiplier of a tile: 2 on the centre, 1 elsewhere on the core, 0 outside it."""
    return modifier_table(rules.size)[cell]


# ---------------------------------------------------------------------------------------------------------------------------------------- state
class State:
    """Where every piece is. ``pos[p]`` is the tile of piece ``p`` (or -1 once eliminated); ``cell[t]`` the piece on tile ``t`` (or -1)."""

    __slots__ = ("rules", "pos", "cell", "turn", "strategoi_gone", "sudden_death")

    def __init__(self, rules: Rules, pos: Sequence[int] | None = None, turn: int = 1, strategoi_gone: bool = False, sudden_death: bool = False) -> None:
        self.rules = rules
        self.turn, self.strategoi_gone, self.sudden_death = turn, strategoi_gone, sudden_death
        self.cell = [-1] * (rules.size * rules.size)
        if pos is None:
            pos = []
            for side, row in enumerate(rules.home_rows):
                pos.extend(row * rules.size + rules.offset + k for k in range(PIECES_PER_SIDE))
        self.pos = list(pos)
        for p, t in enumerate(self.pos):
            if t >= 0:
                self.cell[t] = p

    @classmethod
    def initial(cls, rules: Rules) -> "State":
        return cls(rules)

    def copy(self) -> "State":
        other = State.__new__(State)
        other.rules, other.pos, other.cell = self.rules, self.pos[:], self.cell[:]
        other.turn, other.strategoi_gone, other.sudden_death = self.turn, self.strategoi_gone, self.sudden_death
        return other

    # ---- queries
    def alive(self, side: int) -> list[int]:
        base = side * PIECES_PER_SIDE
        return [p for p in range(base, base + PIECES_PER_SIDE) if self.pos[p] >= 0]

    def count(self, side: int) -> int:
        base = side * PIECES_PER_SIDE
        return sum(1 for p in range(base, base + PIECES_PER_SIDE) if self.pos[p] >= 0)

    def strategos_alive(self, side: int) -> bool:
        return self.pos[strategos_of(side)] >= 0

    def kill(self, piece: int) -> None:
        t = self.pos[piece]
        if t >= 0:
            self.cell[t] = -1
            self.pos[piece] = -1

    def place(self, piece: int, tile: int) -> None:
        t = self.pos[piece]
        if t >= 0:
            self.cell[t] = -1
        self.pos[piece] = tile
        self.cell[tile] = piece

    def core_points(self) -> tuple[int, int]:
        pts = [0, 0]
        rules = self.rules
        for p, t in enumerate(self.pos):
            if t >= 0:
                m = modifier(rules, t)
                if m:
                    pts[p // PIECES_PER_SIDE] += VALUE[kind_of(p)] * m
        return pts[0], pts[1]

    def core_pieces(self) -> tuple[int, int]:
        n = [0, 0]
        for p, t in enumerate(self.pos):
            if t >= 0 and in_core(self.rules, t):
                n[p // PIECES_PER_SIDE] += 1
        return n[0], n[1]

    def centre_holder(self) -> int | None:
        p = self.cell[self.rules.mid * self.rules.size + self.rules.mid]
        return None if p < 0 else owner_of(p)

    def material(self, side: int) -> int:
        return sum(VALUE[kind_of(p)] for p in self.alive(side))

    def key(self) -> tuple[int, ...]:
        return tuple(self.pos)


# ---------------------------------------------------------------------------------------------------------------------------------------- plans
Move = tuple[int, int]          # (piece, destination tile)


def required_moves(state: State, side: int) -> tuple[int, int]:
    """(fewest, most) moves a plan of ``side`` may have: up to five, but with fewer than five pieces every piece must move; never an empty plan."""
    n = state.count(side)
    most = min(state.rules.moves_per_turn, n)
    return (n if n < state.rules.moves_per_turn else 1), most


def validate_plan(state: State, side: int, plan: Sequence[Move]) -> None:
    """Raise ``RuleError`` unless ``plan`` is a legal plan for ``side`` from ``state`` (the position at the start of the turn)."""
    low, high = required_moves(state, side)
    if low == 0:
        raise RuleError("no_pieces", "This side has no pieces left.")
    if len(plan) > high:
        raise RuleError("too_many_moves", f"A plan has at most {high} move(s) now.")
    if len(plan) < low:
        raise RuleError("too_few_moves", f"Plan at least {low} move(s)." if low == 1 else f"With {low} pieces left every piece must move ({low} moves).")
    seen: set[int] = set()
    size = state.rules.size
    for piece, dst in plan:
        if not 0 <= piece < 2 * PIECES_PER_SIDE or owner_of(piece) != side:
            raise RuleError("not_yours", f"{piece_id(piece) if 0 <= piece < 18 else piece} is not your piece.")
        if state.pos[piece] < 0:
            raise RuleError("eliminated", f"{piece_id(piece)} is no longer on the board.")
        if piece in seen:
            raise RuleError("twice", f"{piece_id(piece)} cannot move twice in one turn.")
        seen.add(piece)
        if not 0 <= dst < size * size or middle_of(size, kind_of(piece), state.pos[piece], dst) is None:
            raise RuleError("out_of_reach", f"{piece_id(piece)} cannot reach that tile.")


def legal_destinations(state: State, piece: int) -> list[int]:
    """Where ``piece`` could be sent in a plan (any tile within reach: whether the move will succeed is only known when the slot is resolved)."""
    t = state.pos[piece]
    return [] if t < 0 else [d for d, _ in reach(state.rules.size, kind_of(piece), t)]


# ---------------------------------------------------------------------------------------------------------------------------------------- one slot
# What happened to one side's move in a slot.
MOVED, VOID, BLOCKED, CANCELLED, CLASH, BRACED, IDLE = "moved", "void", "blocked", "cancelled", "clash", "braced", "idle"


def resolve_slot(state: State, moves: Sequence[Move | None], log: list[dict[str, Any]] | None = None) -> tuple[list[int], list[str]]:
    """Resolve one slot for both sides at once, changing ``state``. ``moves[side]`` is a ``(piece, tile)`` or ``None`` (that side has no move in this slot).
    Returns the eliminated pieces and what happened to each side's move (``MOVED``, ``VOID`` ...). ``log`` (when given) receives one record per move."""
    size = state.rules.size
    status = [IDLE, IDLE]
    go: list[Move | None] = [None, None]
    for side in (0, 1):
        mv = moves[side]
        if mv is None:
            continue
        piece, dst = mv
        src = state.pos[piece]
        if src < 0:
            status[side] = VOID
            continue
        mid = middle_of(size, kind_of(piece), src, dst)
        if mid is None:                       # cannot happen for a validated plan; treated as spent rather than trusted
            status[side] = VOID
            continue
        if mid >= 0 and state.cell[mid] >= 0 and owner_of(state.cell[mid]) != side:
            status[side] = BLOCKED
            continue
        occupant = state.cell[dst]
        if occupant >= 0 and owner_of(occupant) == side:
            status[side] = CANCELLED
            continue
        go[side] = (piece, dst)
        status[side] = MOVED
    dead: list[int] = []
    origin = [state.pos[m[0]] if m else -1 for m in go]
    a, b = go
    if a is not None and b is not None and a[1] == b[1]:                      # both land on the same tile: both pieces are eliminated
        dead += [a[0], b[0]]
        status[0] = status[1] = CLASH
    else:
        stationary_enemy = [None, None]
        for side in (0, 1):
            g = go[side]
            if g is None:
                continue
            occupant = state.cell[g[1]]
            if occupant >= 0:                                                  # an enemy (a friend would have cancelled the move)
                other = go[1 - side]
                if other is None or other[0] != occupant:                      # it is not moving away this slot: it is braced
                    stationary_enemy[side] = occupant
        for side in (0, 1):
            g = go[side]
            if g is None:
                continue
            braced = stationary_enemy[side]
            if braced is not None:
                dead += [g[0], braced]
                status[side] = BRACED
    dead = list(dict.fromkeys(dead))
    # apply: the movers that survive first leave their tile, then land (so a swap works), then the eliminated are removed
    survivors = [(g, s) for s, g in enumerate(go) if g is not None and g[0] not in dead]
    for g, _ in survivors:
        t = state.pos[g[0]]
        if t >= 0 and state.cell[t] == g[0]:
            state.cell[t] = -1
    for piece in dead:
        t = state.pos[piece]
        if t >= 0 and state.cell[t] == piece:
            state.cell[t] = -1
        state.pos[piece] = -1
    for g, _ in survivors:
        state.pos[g[0]] = g[1]
        state.cell[g[1]] = g[0]
    if log is not None:
        for side in (0, 1):
            mv = moves[side]
            if mv is None:
                continue
            log.append({"side": side, "piece": piece_id(mv[0]), "from": origin[side] if origin[side] >= 0 else None, "to": mv[1], "outcome": status[side],
                        "eliminated": [piece_id(p) for p in dead]})
    return dead, status


# ---------------------------------------------------------------------------------------------------------------------------------------- outcomes
@dataclass
class Outcome:
    """How a game ended (or that it must go on): ``winner`` is 0, 1, or None for a draw; ``reason`` is stable text for the log and the client."""

    kind: str                       # "win" | "draw" | "mutual" | "sudden_death"
    winner: int | None = None
    reason: str = ""
    detail: str = ""

    def view(self) -> dict[str, Any]:
        return {"kind": self.kind, "winner": self.winner, "reason": self.reason, "detail": self.detail}


@lru_cache(maxsize=32)
def scoring_multipliers(rules: Rules) -> tuple[int, ...]:
    """Available scoring capacity, ignoring occupancy and access (an optimistic bound)."""
    return tuple(sorted((m for t in range(rules.size ** 2) if (m := modifier(rules, t)) > 0), reverse=True))


def maximum_core_points(state: State, side: int) -> int:
    """Sound upper bound: match the highest surviving values to the highest scoring multipliers.

    For nine pieces and the current core this is surviving material plus its largest value.
    Ignoring enemies, distance and mandatory movement can overestimate, never falsely rule out five.
    Capacity is derived from the rules so additional pieces cannot all occupy the one centre.
    """
    values = sorted((VALUE[kind_of(p)] for p in state.alive(side)), reverse=True)
    return sum(v * m for v, m in zip(values, scoring_multipliers(state.rules)))


def scoring_potential(state: State) -> tuple[int, int]:
    return maximum_core_points(state, 0), maximum_core_points(state, 1)


def alternative_victory_active(state: State) -> bool:
    return not state.sudden_death and min(scoring_potential(state)) < state.rules.win_points


def check_end(state: State, *, final_slot: bool = True) -> Outcome | None:
    """The result of the position after a slot, or ``None`` when play goes on. See the module text for the order."""
    rules = state.rules
    a0, a1 = state.strategos_alive(0), state.strategos_alive(1)
    if not state.strategoi_gone:
        if not a0 and not a1:
            return Outcome("mutual", None, "mutual_strategos", "Both Strategoi were eliminated in the same slot.")
        if not a0 or not a1:
            w = 1 if not a0 else 0
            return Outcome("win", w, "strategos", "The Strategos was eliminated.")
    n0, n1 = state.count(0), state.count(1)
    if n0 == 0 and n1 == 0:
        return Outcome("draw", None, "wipeout", "Neither side has a piece left on the board.")
    if n0 == 0 or n1 == 0:
        return Outcome("win", 1 if n0 == 0 else 0, "annihilation", "The other side has no piece left.")
    if state.sudden_death:
        return None                                                            # a Sudden Death turn is settled by the points at its end
    p0, p1 = state.core_points()
    win = rules.win_points
    if p0 >= win and p1 >= win:
        holder = state.centre_holder()
        if holder is not None:
            return Outcome("win", holder, "tiebreak_centre", f"Both reached {win} points; the centre decides.")
        c0, c1 = state.core_pieces()
        if c0 != c1:
            return Outcome("win", 0 if c0 < c1 else 1, "tiebreak_fewest", f"Both reached {win} points; fewer pieces used decides ({c0} v {c1}).")
        return Outcome("sudden_death", None, "sudden_death", "Everything is level: one more turn decides it by core points.")
    if p0 >= win:
        return Outcome("win", 0, "core", f"{p0} core points.")
    if p1 >= win:
        return Outcome("win", 1, "core", f"{p1} core points.")
    potential = scoring_potential(state)
    if min(potential) < win and p0 != p1:
        return Outcome("win", 0 if p0 > p1 else 1, "insufficient_scoring_potential",
                       f"At least one side can no longer reach {win} core points (maximum {potential[0]} v {potential[1]}); "
                       f"the first core-point lead wins: {p0} v {p1}.")
    return None


def finish_turn_outcome(state: State, end: Outcome | None, *, was_sudden_death: bool) -> Outcome | None:
    """Authoritative turn boundary, shared by live matches and search simulations."""
    if end is not None and end.kind == "sudden_death":
        state.sudden_death = True
        return None
    if end is not None:
        return end
    if was_sudden_death:
        return settle_sudden_death(state)
    if state.turn >= state.rules.max_turns:
        return adjudicate_turn_limit(state)
    return None


def settle_sudden_death(state: State) -> Outcome:
    """After the Sudden Death turn: the most core points wins, equal is a draw."""
    p0, p1 = state.core_points()
    if p0 == p1:
        return Outcome("draw", None, "sudden_death", f"Sudden Death ended level at {p0} points.")
    return Outcome("win", 0 if p0 > p1 else 1, "sudden_death", f"Sudden Death: {max(p0, p1)} v {min(p0, p1)} core points.")


def adjudicate_turn_limit(state: State) -> Outcome:
    """The printed rules never end a standoff. After ``Rules.max_turns`` turns the game is settled by (in order) core points, the centre, the value of the
    pieces left; equal on all of them is a draw."""
    p0, p1 = state.core_points()
    if p0 != p1:
        return Outcome("win", 0 if p0 > p1 else 1, "turn_limit", f"Turn limit: {p0} v {p1} core points.")
    holder = state.centre_holder()
    if holder is not None:
        return Outcome("win", holder, "turn_limit", "Turn limit: level on points, the centre decides.")
    m0, m1 = state.material(0), state.material(1)
    if m0 != m1:
        return Outcome("win", 0 if m0 > m1 else 1, "turn_limit", f"Turn limit: level on points, more material ({m0} v {m1}).")
    return Outcome("draw", None, "turn_limit", "Turn limit: level on every count.")


def mutual_outcome(choice0: str, choice1: str) -> Outcome | None:
    """Both Strategoi were eliminated in one slot and each player secretly chose to *continue* or to *stop*.

    The printed table labels its columns inconsistently (its key says o = continue, x = stop, but its text says that both continuing means the game goes on and
    that a wipe-out is then a draw). Read together with the rule text, it is: both continue, the game goes on without Strategoi; both stop, a draw; one
    continues and one stops, the player who continued wins (the other conceded). Returns ``None`` when the game goes on."""
    if choice0 not in CHOICES or choice1 not in CHOICES:
        raise RuleError("choice", "Choose 'continue' or 'stop'.")
    if choice0 == CONTINUE and choice1 == CONTINUE:
        return None
    if choice0 == STOP and choice1 == STOP:
        return Outcome("draw", None, "mutual_stop", "Both players stopped after losing their Strategoi.")
    winner = 0 if choice0 == CONTINUE else 1
    return Outcome("win", winner, "mutual_concede", "The other player stopped after both Strategoi were lost.")


# ---------------------------------------------------------------------------------------------------------------------------------------- a whole turn
@dataclass
class TurnResult:
    slots: list[dict[str, Any]] = field(default_factory=list)
    outcome: Outcome | None = None
    next_slot: int = 0                    # the slot to resume from after a mutual-Strategos choice
    finished: bool = True                 # False when the turn is paused for the secret choice


def resolve_turn(state: State, plans: Sequence[Sequence[Move]], *, start_slot: int = 0, log: bool = True) -> TurnResult:
    """Resolve slots ``start_slot..`` of a turn, changing ``state``. Stops early on a result; pauses (``finished=False``) when both Strategoi fall in one slot,
    so the caller can collect the two secret choices and resume with ``start_slot=result.next_slot``."""
    res = TurnResult()
    slots = max(len(plans[0]), len(plans[1]))
    if start_slot > 0:
        # A mutual-Strategos choice resumes the same resolved position, even at the last slot.
        end = check_end(state)
        if end is not None:
            res.outcome, res.next_slot = end, start_slot
            res.finished = end.kind != "mutual"
            return res
    for k in range(start_slot, slots):
        moves = [plans[s][k] if k < len(plans[s]) else None for s in (0, 1)]
        entries: list[dict[str, Any]] | None = [] if log else None
        dead, _ = resolve_slot(state, moves, entries)
        end = check_end(state)
        if log:
            res.slots.append({"slot": k, "moves": entries, "eliminated": [piece_id(p) for p in dead], "points": list(state.core_points()),
                              "scoringPotential": list(scoring_potential(state)), "alternativeVictory": alternative_victory_active(state)})
        if end is not None and end.kind in ("win", "draw"):
            res.outcome, res.next_slot = end, k + 1
            return res
        if end is not None and end.kind == "mutual":
            res.outcome, res.next_slot, res.finished = end, k + 1, False
            return res
        if end is not None and end.kind == "sudden_death":
            res.outcome, res.next_slot = end, k + 1
            return res
    res.next_slot = slots
    return res


def tiles_view(state: State) -> list[dict[str, Any]]:
    return [{"id": piece_id(p), "side": owner_of(p), "kind": KIND_NAMES[kind_of(p)], "tile": state.pos[p]} for p in range(2 * PIECES_PER_SIDE)]


def parse_plan(state: State, side: int, raw: Any) -> list[Move]:
    """A plan as the client sends it, ``[{"piece": "A5", "to": [row, col]}, ...]``, as ``(piece, tile)`` pairs; raises ``RuleError`` (not validated yet)."""
    if not isinstance(raw, list):
        raise RuleError("plan", "A plan is a list of moves.")
    out: list[Move] = []
    size = state.rules.size
    for item in raw:
        if not isinstance(item, dict):
            raise RuleError("plan", "Every move is an object with 'piece' and 'to'.")
        to = item.get("to")
        if (not isinstance(to, (list, tuple)) or len(to) != 2 or any(isinstance(v, bool) or not isinstance(v, int) for v in to)
                or not (0 <= to[0] < size and 0 <= to[1] < size)):
            raise RuleError("out_of_reach", "A move goes to a tile [row, column] on the board.")
        out.append((piece_from_id(item.get("piece")), to[0] * size + to[1]))
    return out


def plan_view(size: int, plan: Iterable[Move]) -> list[dict[str, Any]]:
    return [{"piece": piece_id(p), "to": list(divmod(d, size))} for p, d in plan]
