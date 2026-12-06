"""The SLAI player's search: simulate each candidate plan against plans the opponent might play, and choose among them with a mixed strategy.

Chronos is a simultaneous-move game: a plan cannot be "the best reply" to a plan that is not known yet. The search therefore treats one turn as a matrix game.
Rows are *candidate plans* (built in every style of play, plus variations of the best ones); columns are *opponent plans sampled from what has been learned about
this opponent* (``opponent.OpponentModel``). Every cell is the real rules engine resolving the turn (``rules.resolve_turn``), valued by ``heur.evaluate``.

Two summaries of a row are mixed by how much the opponent is understood:
* the **expected value** against the model (exploiting what is known), and
* the **security level** of an approximate equilibrium mix (fictitious play against the worst column), which cannot be exploited by someone who has read the model.
With few observations the equilibrium part dominates (play safe and unpredictably); as the model proves itself the expected-value part takes over.
"""
from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass, field
from typing import Any, Sequence

from . import rules as R
from .heur import Ctx, STYLES, STYLE_MOVES, build_plan, evaluate, random_plan
from .opponent import OpponentModel
from .rules import Move, State

try:                                                            # numpy makes the equilibrium solve ten times faster; the search works without it
    import numpy as np
except Exception:                                               # noqa: BLE001
    np = None                                                   # type: ignore[assignment]


@dataclass
class Candidate:
    plan: list[Move]
    style: str
    key: tuple[Move, ...] = ()
    row: list[float] = field(default_factory=list)              # value against each opponent sample
    mean: float = 0.0
    worst: float = 0.0                                          # mean of the worst quarter of the columns
    risk: float = 0.0                                           # share of columns in which this side's Strategos falls
    win: float = 0.0                                            # share of columns in which this plan wins the game outright
    lose: float = 0.0
    score: float = 0.0                                          # what the final choice ranks by


@dataclass
class SearchResult:
    candidates: list[Candidate]
    samples: int
    sims: int
    ms: float
    mix: list[float]                                            # the equilibrium mix over ``candidates``
    security: float
    truncated: bool = False


def simulate(state: State, side: int, plan: Sequence[Move], foe_plan: Sequence[Move]) -> tuple[float, bool, int]:
    """Resolve one turn of ``plan`` against ``foe_plan`` on a copy of ``state``. Returns (value for ``side``, own Strategos lost, +1 won / -1 lost / 0 undecided)."""
    st = state.copy()
    plans: list[Sequence[Move]] = [(), ()]
    plans[side], plans[1 - side] = plan, foe_plan
    res = R.resolve_turn(st, plans, log=False)
    end = res.outcome
    if end is not None and end.kind == "mutual":
        # both Strategoi fell: 'continue' dominates 'stop', so play on without them
        st.strategoi_gone = True
        res = R.resolve_turn(st, plans, start_slot=res.next_slot, log=False)
        end = res.outcome
        lost = True
    else:
        lost = not st.strategos_alive(side) and not state.strategoi_gone
    if end is not None and end.kind == "sudden_death":
        end = None
    if end is not None and end.kind in ("win", "draw"):
        decided = 0 if end.winner is None else (1 if end.winner == side else -1)
        return evaluate(st, side, end), lost, decided
    return evaluate(st, side), lost, 0


def solve_mix(rows: list[list[float]], iters: int = 160) -> tuple[list[float], float]:
    """An approximate maximin mixed strategy for the row player of the matrix game ``rows`` (fictitious play: the column player plays a best response to the
    mix so far). Returns (mix over rows, security level = worst column against the mix)."""
    n, m = len(rows), len(rows[0]) if rows else 0
    if n == 0 or m == 0:
        return [], 0.0
    if np is not None:
        a = np.asarray(rows, dtype=float)
        counts = np.zeros(n)
        col_totals = np.zeros(m)
        row_totals = np.zeros(n)
        i = int(np.argmax(a.mean(axis=1)))
        for _ in range(iters):
            counts[i] += 1
            col_totals += a[i]
            j = int(np.argmin(col_totals))
            row_totals += a[:, j]
            i = int(np.argmax(row_totals))
        mix = counts / counts.sum()
        return mix.tolist(), float((mix @ a).min())
    counts_l = [0.0] * n
    col_t = [0.0] * m
    row_t = [0.0] * n
    i = max(range(n), key=lambda r: sum(rows[r]))
    for _ in range(iters):
        counts_l[i] += 1
        for j in range(m):
            col_t[j] += rows[i][j]
        j = min(range(m), key=col_t.__getitem__)
        for r in range(n):
            row_t[r] += rows[r][j]
        i = max(range(n), key=row_t.__getitem__)
    total = sum(counts_l)
    mix_l = [c / total for c in counts_l]
    return mix_l, min(sum(mix_l[r] * rows[r][j] for r in range(n)) for j in range(m))


def make_candidates(ctx: Ctx, styles: Sequence[str], per_style: int, rng: random.Random) -> list[Candidate]:
    seen: set[tuple[Move, ...]] = set()
    out: list[Candidate] = []

    def add(plan: list[Move], style: str) -> None:
        key = tuple(plan)
        if plan and key not in seen:
            seen.add(key)
            out.append(Candidate(plan, style, key))

    for style in styles:
        add(build_plan(ctx, style, rng, noise=0.0), style)
        for k in range(per_style - 1):
            add(build_plan(ctx, style, rng, moves=STYLE_MOVES[style] + rng.choice((-1, 0, 0, 1))), style)
    add(random_plan(ctx.state, ctx.side, rng, 1), "probe")                          # always a quiet option on the table
    return out


def reorder_variants(c: Candidate, rng: random.Random, n: int) -> list[Candidate]:
    """The same moves in other slot orders (the order decides which clashes and which blocks happen)."""
    out = []
    for _ in range(n):
        plan = c.plan[:]
        rng.shuffle(plan)
        if tuple(plan) != c.key:
            out.append(Candidate(plan, c.style, tuple(plan)))
    return out


def run_search(state: State, side: int, model: OpponentModel, styles: Sequence[str], rng: random.Random, *, per_style: int = 4, samples: int = 20,
               time_limit_s: float = 1.2, reorder_top: int = 3) -> SearchResult:
    t0 = time.perf_counter()
    deadline = t0 + time_limit_s
    ctx, foe_ctx = Ctx(state, side), Ctx(state, 1 - side)
    cols = [model.sample_plan(state, 1 - side, rng, foe_ctx) for _ in range(samples)]
    cols = [c for c in cols if c] or [random_plan(state, 1 - side, rng)]
    cands = make_candidates(ctx, styles, per_style, rng)
    sims, truncated = 0, False

    def evaluate_all(batch: list[Candidate]) -> None:
        nonlocal sims, truncated
        for c in batch:
            if time.perf_counter() > deadline:
                truncated = True
                break
            row, lost, wins, losses = [], 0, 0, 0
            for fp in cols:
                v, l, d = simulate(state, side, c.plan, fp)
                row.append(v)
                lost += 1 if l else 0
                wins += 1 if d > 0 else 0
                losses += 1 if d < 0 else 0
                sims += 1
            n = len(row)
            lowest = sorted(row)[:max(1, int(math.ceil(n * 0.25)))]
            c.row, c.mean, c.worst = row, sum(row) / n, sum(lowest) / len(lowest)
            c.risk, c.win, c.lose = lost / n, wins / n, losses / n

    evaluate_all(cands)
    done = [c for c in cands if c.row]
    done.sort(key=lambda c: c.mean, reverse=True)
    extra: list[Candidate] = []
    known = {c.key for c in done}
    for c in done[:reorder_top]:
        for v in reorder_variants(c, rng, 2):
            if v.key not in known:
                known.add(v.key)
                extra.append(v)
    evaluate_all(extra)
    done = [c for c in done + extra if c.row]
    if not done:                                                                    # out of time before one candidate was valued: a plain plan is still a plan
        plan = build_plan(ctx, "core_hold", rng, noise=0.0)
        done = [Candidate(plan, "core_hold", tuple(plan), [0.0], 0.0, 0.0)]
    mix, security = solve_mix([c.row for c in done]) if len(done[0].row) == len(cols) and len(done) > 1 else ([1.0] * len(done), done[0].worst)
    return SearchResult(done, len(cols), sims, (time.perf_counter() - t0) * 1000.0, mix, security, truncated)


def choose(result: SearchResult, rng: random.Random, *, confidence: float, chosen_style: str | None, style_bonus: float, temperature: float = 0.06,
           override_margin: float = 0.12) -> tuple[Candidate, dict[str, Any]]:
    """The final plan: a draw from ``(1-λ)·softmax(value) + λ·equilibrium mix`` where λ falls as the opponent model gains confidence. Plans in the style the
    learner chose get a bonus, unless that would mean playing one worse than the best by more than ``override_margin`` (then the best style plays: the guardrail)."""
    cands = result.candidates
    lam = min(0.8, max(0.15, 0.7 * (1.0 - confidence) + 0.15))
    best_value = max(c.mean for c in cands)
    overridden = False
    bonus_ok = True
    if chosen_style is not None:
        in_style = [c for c in cands if c.style == chosen_style]
        if not in_style or max(c.mean for c in in_style) < best_value - override_margin:
            bonus_ok = False
            overridden = True
    for c in cands:
        c.score = c.mean + (style_bonus if bonus_ok and c.style == chosen_style else 0.0)
    top = max(c.score for c in cands)
    exp = [math.exp((c.score - top) / max(1e-6, temperature)) for c in cands]
    z = sum(exp)
    p = [(1.0 - lam) * e / z + lam * m for e, m in zip(exp, result.mix)]
    total = sum(p)
    p = [x / total for x in p]
    pick = rng.choices(range(len(cands)), p)[0]
    return cands[pick], {"lambda": round(lam, 3), "probability": round(p[pick], 4), "overridden": overridden, "bestValue": round(best_value, 4)}
