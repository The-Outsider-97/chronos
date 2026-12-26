"""The SLAI player's search: simulate each candidate plan against plans the opponent might play, and choose among them with a mixed strategy.

Chronos is a simultaneous-move game: a plan cannot be "the best reply" to a plan that is not known yet. The search therefore treats one turn as a matrix game.
Rows are *candidate plans* (built in every style of play, plus variations of the best ones); columns are *opponent plans sampled from what has been learned about
this opponent* (``opponent.OpponentModel``). Every cell is the real rules engine resolving the turn (``rules.resolve_turn``), valued by ``heur.evaluate``.

Two summaries of a row can be mixed (``balance`` is the share of the second):
* the **expected value** against the model (exploiting what is known), and
* the **security level** of an approximate equilibrium mix (fictitious play against the worst column), which reduces exploitability against the tested columns.
Measured, the equilibrium mix alone (``balance`` 1, the default) is the stronger player on every board: the opponent model still decides which plans the columns are.
Without a ``balance`` the share follows the model's confidence, as it did up to version 3.5.
"""
from __future__ import annotations

import math
import random
import time
from itertools import permutations, product
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

from . import rules as R
from .heur import Ctx, STYLES, STYLE_MOVES, build_plan, classify_plan, evaluate, random_plan, score_move, seen_from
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
    campaign: str = ""                                          # the campaign (``campaign``) this plan carries out, else empty
    note: str = ""                                              # why this candidate carries a style it was not built in (an emergency tactic), else empty

COUNTER = "made against the forecast"
COUNTER_STARTS = 2                  # plans that are sharpened against the forecast
COUNTER_COLUMNS = 8                 # the likeliest opponent plans they are sharpened against
REPLY_LIKELIHOOD = 0.05             # how likely the found reply counts in the forecast: it is a warning, not an expectation


@dataclass
class SearchResult:
    candidates: list[Candidate]
    samples: int
    sims: int
    ms: float
    mix: list[float]                                            # the equilibrium mix over ``candidates``
    security: float
    truncated: bool = False
    cache_hits: int = 0
    evaluations: int = 0
    exhaustive_opponent: bool = False
    security_upper: float | None = None                         # the dual bound of the restricted matrix game: no row mix can guarantee more than this against these columns
    gap: float | None = None                                    # ``security_upper - security``: how far the fictitious-play mix may be from the restricted game's value
    allowed: tuple[str, ...] = ()                               # the styles the caller supplied: every candidate's style is one of them
    stratified_columns: int = 0                                 # opponent columns built as one deterministic plan per style (coverage); the rest are sampled from the model
    lookahead_turns: int = 1
    columns: list[list[Move]] = field(default_factory=list)     # the opponent plans, in the order of every candidate's ``row``
    likelihood: list[float] = field(default_factory=list)       # how likely the forecast makes each of them


def simulate(state: State, side: int, plan: Sequence[Move], foe_plan: Sequence[Move], *, evaluation_cache: dict[tuple[Any, ...], float] | None = None,
             lookahead_turns: int = 1, weights: Sequence[float] | None = None) -> tuple[float, bool, int]:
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
    end = R.finish_turn_outcome(st, end, was_sudden_death=state.sudden_death)
    if end is not None and end.kind in ("win", "draw"):
        decided = 0 if end.winner is None else (1 if end.winner == side else -1)
        return evaluate(st, side, end), lost, decided
    key = (st.rules.fingerprint(), side, *st.key(), st.turn, st.strategoi_gone, st.sudden_death, lookahead_turns)
    value = evaluation_cache.get(key) if evaluation_cache is not None else None
    if value is None:
        value = evaluate(st, side, weights=weights)
        if lookahead_turns > 1:
            # Bounded deterministic simultaneous continuation. This is a heuristic horizon extension,
            # not MCTS or a best-response guarantee. Both sides see only the same revealed position.
            st.turn += 1
            continuations = [build_plan(Ctx(st, s), "core_hold" if st.core_points()[s] else "core_rush", random.Random(0), noise=0.0,
                                        moves=st.rules.moves_per_turn) for s in (0, 1)]
            future, _, _ = simulate(st, side, continuations[side], continuations[1-side], evaluation_cache=evaluation_cache, lookahead_turns=lookahead_turns-1,
                                    weights=weights)
            value = 0.5 * value + 0.5 * future
        if evaluation_cache is not None and len(evaluation_cache) < 4096:
            evaluation_cache[key] = value
    return value, lost, 0


def solve_mix_bounds(rows: list[list[float]], iters: int = 160) -> tuple[list[float], float, float]:
    """An approximate maximin mixed strategy for the row player of the matrix game ``rows`` (fictitious play: the column player plays a best response to the
    mix so far). Returns (mix over rows, lower bound = security level = worst column against the mix, upper bound = best row against the column player's
    empirical mix). The value of the restricted game lies between the two bounds; their difference is the primal-dual gap."""
    n, m = len(rows), len(rows[0]) if rows else 0
    if n == 0 or m == 0:
        return [], 0.0, 0.0
    if np is not None:
        a = np.asarray(rows, dtype=float)
        counts = np.zeros(n)
        col_counts = np.zeros(m)
        col_totals = np.zeros(m)
        row_totals = np.zeros(n)
        i = int(np.argmax(a.mean(axis=1)))
        for _ in range(iters):
            counts[i] += 1
            col_totals += a[i]
            j = int(np.argmin(col_totals))
            col_counts[j] += 1
            row_totals += a[:, j]
            i = int(np.argmax(row_totals))
        mix = counts / counts.sum()
        y = col_counts / col_counts.sum()
        return mix.tolist(), float((mix @ a).min()), float((a @ y).max())
    counts_l = [0.0] * n
    col_c = [0.0] * m
    col_t = [0.0] * m
    row_t = [0.0] * n
    i = max(range(n), key=lambda r: sum(rows[r]))
    for _ in range(iters):
        counts_l[i] += 1
        for j in range(m):
            col_t[j] += rows[i][j]
        j = min(range(m), key=col_t.__getitem__)
        col_c[j] += 1
        for r in range(n):
            row_t[r] += rows[r][j]
        i = max(range(n), key=row_t.__getitem__)
    total = sum(counts_l)
    mix_l = [c / total for c in counts_l]
    y_l = [c / sum(col_c) for c in col_c]
    return (mix_l, min(sum(mix_l[r] * rows[r][j] for r in range(n)) for j in range(m)),
            max(sum(rows[r][j] * y_l[j] for j in range(m)) for r in range(n)))


def solve_mix(rows: list[list[float]], iters: int = 160) -> tuple[list[float], float]:
    """(mix over rows, security level): see ``solve_mix_bounds``."""
    mix, lower, _ = solve_mix_bounds(rows, iters)
    return mix, lower


def _allowed_label(label: str, styles: Sequence[str]) -> tuple[str, str]:
    """The style a candidate may carry. ``label`` is the style it was built in; when the caller did not allow that style the candidate keeps the first allowed
    style and a note says what it really is (an emergency tactic stays available without escaping the supplied set)."""
    if label in styles:
        return label, ""
    return styles[0], f"built as {label}"


def with_cavalry(ctx: Ctx, plan: list[Move], style: str) -> list[Move]:
    """``plan`` with one more (or, when the plan is as long as it may be, a weaker move replaced by) move of the side's best-placed Cavalry; ``[]`` when there is none
    to add. The result is a legal plan whenever ``plan`` is."""
    state = ctx.state
    planned = {p for p, _ in plan}
    targets = {d for _, d in plan}
    ahead = seen_from(ctx.size, ctx.side)
    best: tuple[float, int, int, int] | None = None
    for p in ctx.alive:
        if state.kinds[p] != R.CAVALRY or p in planned:
            continue
        for d in ctx.dests[p]:
            if d not in targets:
                option = (score_move(ctx, style, p, d), -p, ahead[d], d)
                if best is None or option > best:
                    best = option
    if best is None:
        return []
    piece, dst = -best[1], best[3]
    _, high = R.required_moves(state, ctx.side)
    if len(plan) < high:
        return [*plan, (piece, dst)]
    weakest = min((i for i, (p, _) in enumerate(plan) if state.kinds[p] != R.STRATEGOS), key=lambda i: score_move(ctx, style, plan[i][0], plan[i][1]), default=None)
    if weakest is None:
        return []
    return [*plan[:weakest], (piece, dst), *plan[weakest + 1:]]


def make_candidates(ctx: Ctx, styles: Sequence[str], per_style: int, rng: random.Random) -> list[Candidate]:
    """Candidate plans, every one carrying a style from ``styles``. Emergency tactics (an immediate win, a forced first move) are built in their natural style and
    relabelled with ``Candidate.note`` when that style is not allowed; the quiet ``probe`` option exists only when ``probe`` is allowed."""
    if not styles:
        raise ValueError("make_candidates needs at least one allowed style")
    styles = [s for s in STYLES if s in styles] or list(styles)
    seen: set[tuple[Move, ...]] = set()
    out: list[Candidate] = []

    def add(plan: list[Move], style: str, *, tactic: bool = False) -> None:
        key = tuple(plan)
        if plan and key not in seen:
            seen.add(key)
            label, note = _allowed_label(style, styles) if tactic else (style, "")
            out.append(Candidate(plan, label, key, note=note))

    # Give every feasible style a deterministic candidate before spending budget on noisy variants.
    for k in range(1 if ctx.rules.tactical_delays else max(1, per_style)):
        for style in styles:
            add(build_plan(ctx, style, rng, noise=0.0) if k == 0 else
                build_plan(ctx, style, rng, moves=STYLE_MOVES[style] + rng.choice((-1, 0, 0, 1))), style)
    if ctx.rules.tactical_delays and ctx.rules.max_delays:
        low, _ = R.required_moves(ctx.state, ctx.side)
        filler = build_plan(ctx, styles[0], rng, noise=0.0)
        tactical = []
        for piece in ctx.alive:
            for dst, path in R.reach(ctx.size, ctx.state.kinds[piece], ctx.state.pos[piece]):
                cap, cell = ctx.state.cap, ctx.state.cell
                blockers = [cell[t] for t in path if cell[t] >= 0 and cell[t] // cap != ctx.side]
                target = cell[dst]
                if blockers or (target >= 0 and target // cap != ctx.side):
                    priority = (int(any(ctx.state.kinds[b] == R.STRATEGOS for b in blockers)) + int(target >= 0 and ctx.state.kinds[target] == R.STRATEGOS),
                                R.modifier(ctx.rules, dst))
                    tactical.append((priority, piece, dst))
        ahead = seen_from(ctx.size, ctx.side)
        for _, piece, dst in sorted(tactical, key=lambda t: (t[0], t[1], ahead[t[2]]), reverse=True)[:8]:
            plain = [(piece, dst)] + [mv for mv in filler if mv[0] != piece][:max(0, low-1)]
            add(plain, "hunt", tactic=True)
            for delayed in R.delay_variants(ctx.state, ctx.side, plain):
                add(delayed, "hunt", tactic=True)
    # Bounded temporal expansion: one deterministic base per style, one shorter base when a full
    # movement plan leaves no delay slot, and every eligible single-delay insertion. Never enumerate
    # all piece permutations or destination products in ordinary positions.
    for style in styles:
        if ctx.rules.moves_per_turn == 6:
            add(build_plan(ctx, style, rng, noise=0.0, moves=ctx.rules.moves_per_turn), style)
        if ctx.rules.tactical_delays and ctx.rules.max_delays:
            base_temporal = build_plan(ctx, style, rng, noise=0.0, moves=ctx.rules.moves_per_turn - 1)
            add(base_temporal, style)
            for temporal in R.delay_variants(ctx.state, ctx.side, base_temporal):
                add(temporal, style)
    # Put possible immediate scoring wins and Strategos strikes first, then let the exact
    # simultaneous simulations reject plans that only work against an idle opponent.
    base = build_plan(ctx, "core_rush", rng, noise=0.0)
    for piece in ctx.alive:
        for dst in ctx.dests[piece]:
            if not R.in_core(ctx.rules, dst) and ctx.state.cell[dst] < 0:
                continue
            after = ctx.state.copy()
            moves: list[Move | None] = [None, None]
            moves[ctx.side] = (piece, dst)
            R.resolve_slot(after, moves)
            end = R.check_end(after)
            if end is not None and end.kind == "win" and end.winner == ctx.side:
                # With five or more pieces a single move is legal, and wins earlier than an
                # otherwise impressive five-slot sequence. Below five, all pieces still move.
                tail = [mv for mv in base if mv[0] != piece] if len(ctx.alive) < ctx.rules.moves_per_turn else []
                add([(piece, dst)] + tail, "hunt" if end.reason == "strategos" else "core_rush", tactic=True)
    # In low-material positions every piece must move. Enumerating its first move keeps decisive
    # one-slot scoring/escape opportunities out of the noise lottery, without expanding whole plans.
    if len(ctx.alive) < ctx.rules.moves_per_turn:
        for piece in ctx.alive:
            for dst in ctx.dests[piece]:
                add([(piece, dst)] + [mv for mv in base if mv[0] != piece], "core_rush", tactic=True)
    # The Cavalry scores nothing on the core, so the style heuristics seldom rank its moves first. They still block, contest and strike, so every style also gets a
    # variant that spends one slot on the Cavalry's best move: the search then judges it by the exact simulation, not by the style's taste.
    for style in styles:
        add(with_cavalry(ctx, build_plan(ctx, style, rng, noise=0.0), style), style)
    if "probe" in styles:
        add(random_plan(ctx.state, ctx.side, rng, 1), "probe")                      # a quiet option on the table whenever the caller allows probing
    for _ in range(1, max(1, per_style)) if ctx.rules.tactical_delays else ():
        for style in styles:
            add(build_plan(ctx, style, rng, moves=STYLE_MOVES[style] + rng.choice((-1, 0, 0, 1))), style)
    return out


def reorder_variants(c: Candidate, rng: random.Random, n: int) -> list[Candidate]:
    """The same moves in other slot orders (the order decides which clashes and which blocks happen)."""
    out = []
    for _ in range(n):
        plan = c.plan[:]
        rng.shuffle(plan)
        if plan and plan[-1] != R.DELAY and tuple(plan) != c.key:
            out.append(Candidate(plan, c.style, tuple(plan), campaign=c.campaign, note=c.note))
    return out


def improve(state: State, side: int, plan: list[Move], against: Sequence[tuple[Sequence[Move], float]], ctx: Ctx, rng: random.Random, tries: int, value: Callable[[Sequence[Move], Sequence[Move]], float],
            deadline: float) -> tuple[list[Move], float]:
    """Sharpen ``plan`` against particular opponent plans: ``tries`` small changes (another tile, another piece, another order), each kept when the rules show that it does better on
    the weighted average of ``against``. Returns the plan and that average."""
    worth = lambda q: sum(w * value(q, foe) for foe, w in against)                                            # noqa: E731
    plan, best = list(plan), worth(plan)
    for _ in range(tries):
        if best >= 1.0 or time.perf_counter() > deadline:
            break
        new = plan[:]
        slots = [i for i, m in enumerate(new) if not R.is_delay(m)]
        kind, i = rng.random(), rng.choice(slots)
        used = {m[0] for m in new}
        if kind < 0.45:
            options = ctx.dests[new[i][0]]
            new[i] = (new[i][0], rng.choice(options)) if options else new[i]
        elif kind < 0.75:
            free = [p for p in ctx.alive if p not in used and ctx.dests[p]]
            if free:
                piece = rng.choice(free)
                new[i] = (piece, rng.choice(ctx.dests[piece]))
        elif len(new) > 1:
            j = rng.choice(slots)
            new.insert(j, new.pop(i))
        if new == plan or R.is_delay(new[-1]):
            continue
        got = worth(new)
        if got > best:
            plan, best = new, got
    return plan, best


def small_plan_space(state: State, side: int, limit: int = 64) -> list[list[Move]] | None:
    """All legal plans only when the complete space is small. Never treat a partial list as exhaustive."""
    pieces = state.alive(side)
    low, high = R.required_moves(state, side)
    if not pieces or low != high or len(pieces) > 2 or len(pieces) != high:
        return None
    options = [R.legal_destinations(state, p) for p in pieces]
    count = R.plan_complexity(state, side)["legalPlans"]
    if count > limit:
        return None
    plain = [list(order) for destinations in product(*options) for order in permutations(zip(pieces, destinations))]
    return [candidate for plan in plain for candidate in [plan, *R.delay_variants(state, side, plan)]]


def run_search(state: State, side: int, model: OpponentModel, styles: Sequence[str], rng: random.Random, *, per_style: int = 4, samples: int = 20,
               time_limit_s: float = 1.2, reorder_top: int = 3, lookahead_turns: int = 1, candidate_limit: int = 48,
               weights: Sequence[float] | None = None, expected: dict[str, float] | None = None, extra: Sequence[Candidate] = (),
               counters: int = 0, replies: int = 0) -> SearchResult:
    """``expected``: a forecast of the opponent's style that decides which plans are prepared for (default: the opponent model's own). ``extra``: more candidates, such as
    the plans of a campaign; they are searched like the others and never crowd them out.

    ``counters`` (needs ``expected``): so many small changes are tried to turn the best plans against the forecast into *counter-plans*, made for what the opponent is expected
    to do and not merely picked for it. ``replies``: so many are tried on the opponent's side to find what punishes our best plan; the reply joins the columns, so that a
    counter-plan which only works if the forecast is right is seen for what it is."""
    if type(lookahead_turns) is not int or lookahead_turns not in (1, 2):
        raise ValueError("lookahead_turns is 1 or 2")
    if type(candidate_limit) is not int or candidate_limit < 1:
        raise ValueError("candidate_limit is a positive integer")
    if not styles:
        raise ValueError("run_search needs at least one allowed style")
    allowed = tuple(s for s in STYLES if s in styles)
    if not allowed:
        raise ValueError(f"unknown styles {list(styles)!r}")
    styles = allowed
    t0 = time.perf_counter()
    deadline = t0 + time_limit_s
    ctx, foe_ctx = Ctx(state, side), Ctx(state, 1 - side)
    samples = max(1, samples)
    # A stratified part of the budget covers adversarial styles even when a model is overconfident.
    coverage = min(len(STYLES), max(1, samples // 3))
    likely = expected or model.distribution()
    ranked = sorted(STYLES, key=lambda s: likely[s], reverse=True)
    cols = [build_plan(foe_ctx, s, rng, noise=0.0, moves=state.rules.moves_per_turn) for s in ranked[:coverage]]
    cols += [model.sample_plan(state, 1 - side, rng, foe_ctx, likely) for _ in range(samples - coverage)]
    complete = small_plan_space(state, 1 - side)
    if complete is not None:
        cols = complete
    elif state.rules.tactical_delays:
        # Reserve a portion of the existing column budget for temporal counterplans.
        temporal_cols = [p for base in cols[:coverage] for p in R.delay_variants(state, 1 - side, base)]
        if not temporal_cols:
            base = build_plan(foe_ctx, ranked[0], rng, noise=0.0, moves=state.rules.moves_per_turn - 1)
            temporal_cols = R.delay_variants(state, 1 - side, base)
        reserve = min(len(temporal_cols), max(1, samples // 3), max(0, len(cols) - coverage))
        if reserve:
            cols[-reserve:] = temporal_cols[:reserve]
    cols = [c for c in cols if c] or [random_plan(state, 1 - side, rng)]
    # Keep every deterministic style before expansion; larger slot budgets receive a bounded
    # proportional candidate allowance. This caps the matrix independently of the raw plan count.
    cands = make_candidates(ctx, styles, per_style, rng)[:min(candidate_limit, max(len(styles), 8 * state.rules.moves_per_turn))]
    known_plans = {c.key for c in cands}
    for c in extra:
        if c.key in known_plans:                                                     # the search had the same idea: the plan then also belongs to the campaign
            next(k for k in cands if k.key == c.key).campaign = c.campaign
        else:
            known_plans.add(c.key)
            cands.append(c)
    sims, truncated = 0, False
    pair_cache: dict[tuple[tuple[Move, ...], tuple[Move, ...]], tuple[float, bool, int]] = {}
    evaluation_cache: dict[tuple[Any, ...], float] = {}
    cache_hits = 0

    def evaluate_all(batch: list[Candidate]) -> None:
        nonlocal sims, truncated, cache_hits
        for c in batch:
            if time.perf_counter() > deadline:
                truncated = True
                break
            row, lost, wins, losses = [], 0, 0, 0
            for fp in cols:
                key = c.key, tuple(fp)
                cached = pair_cache.get(key)
                if cached is None:
                    cached = simulate(state, side, c.plan, fp, evaluation_cache=evaluation_cache, lookahead_turns=lookahead_turns, weights=weights)
                    if len(pair_cache) < 4096:
                        pair_cache[key] = cached
                    sims += 1
                else:
                    cache_hits += 1
                v, l, d = cached
                row.append(v)
                lost += 1 if l else 0
                wins += 1 if d > 0 else 0
                losses += 1 if d < 0 else 0
            n = len(row)
            lowest = sorted(row)[:max(1, int(math.ceil(n * 0.25)))]
            c.row, c.mean, c.worst = row, sum(row) / n, sum(lowest) / len(lowest)
            c.risk, c.win, c.lose = lost / n, wins / n, losses / n

    evaluate_all(cands)
    done = [c for c in cands if c.row]
    done.sort(key=lambda c: c.mean, reverse=True)
    variants: list[Candidate] = []
    known = {c.key for c in done}
    for c in done[:reorder_top]:
        for v in reorder_variants(c, rng, 2):
            if v.key not in known:
                known.add(v.key)
                variants.append(v)
    evaluate_all(variants)
    done = [c for c in done + variants if c.row]
    likelihood: list[float] = []
    if expected is not None and done:
        def worth(plan: Sequence[Move], foe: Sequence[Move], seat: int = side) -> float:
            nonlocal sims
            sims += 1
            ours, theirs = (plan, foe) if seat == side else (foe, plan)
            v = simulate(state, side, ours, theirs, evaluation_cache=evaluation_cache, lookahead_turns=lookahead_turns, weights=weights)[0]
            return v if seat == side else -v

        styles_of = [classify_plan(state, 1 - side, c) for c in cols]
        likelihood = [expected.get(s, 0.0) / styles_of.count(s) for s in styles_of]
        total = sum(likelihood)
        likelihood = [w / total for w in likelihood] if total > 0.0 else [1.0 / len(cols)] * len(cols)
        hopes = sorted(done, key=lambda c: -sum(w * v for w, v in zip(likelihood, c.row)))[:COUNTER_STARTS]
        likeliest = sorted(range(len(cols)), key=lambda j: -likelihood[j])[:COUNTER_COLUMNS]
        against = [(cols[j], likelihood[j]) for j in likeliest]
        scale = sum(w for _, w in against)
        against = [(c, w / scale) for c, w in against]
        made = []
        for c in hopes if counters else ():
            plan, _ = improve(state, side, c.plan, against, ctx, rng, counters // len(hopes), worth, deadline)
            style = classify_plan(state, side, plan)
            if tuple(plan) not in {x.key for x in done + made} and style in allowed:
                made.append(Candidate(plan, style, tuple(plan), note=COUNTER))
        evaluate_all(made)
        done += [c for c in made if c.row]
        if replies and complete is None and time.perf_counter() < deadline:
            targets = {max(done, key=lambda c: c.mean).key: 0.5}
            hope = max(done, key=lambda c: sum(w * v for w, v in zip(likelihood, c.row))).key
            targets[hope] = targets.get(hope, 0.0) + 0.5
            worst = min(range(len(cols)), key=lambda j: sum(w * next(c.row[j] for c in done if c.key == k) for k, w in targets.items()))
            reply, _ = improve(state, 1 - side, cols[worst], list(targets.items()), foe_ctx, rng, replies, lambda q, ours: worth(q, ours, 1 - side), deadline)
            if reply not in cols:
                cols.append(reply)
                likelihood = [w * (1.0 - REPLY_LIKELIHOOD) for w in likelihood] + [REPLY_LIKELIHOOD]
                for c in done:
                    v, lost, decided = simulate(state, side, c.plan, reply, evaluation_cache=evaluation_cache, lookahead_turns=lookahead_turns, weights=weights)
                    sims += 1
                    n = len(c.row)
                    c.row.append(v)
                    lowest = sorted(c.row)[:max(1, int(math.ceil((n + 1) * 0.25)))]
                    c.mean, c.worst = (c.mean * n + v) / (n + 1), sum(lowest) / len(lowest)
                    c.risk, c.win, c.lose = (c.risk * n + lost) / (n + 1), (c.win * n + (decided > 0)) / (n + 1), (c.lose * n + (decided < 0)) / (n + 1)
    if not done:                                                                    # out of time before one candidate was valued: a plain plan is still a plan
        style = "core_hold" if "core_hold" in allowed else allowed[0]                 # a legal fallback from the feasible styles, never one outside them
        plan = build_plan(ctx, style, rng, noise=0.0)
        done = [Candidate(plan, style, tuple(plan), [0.0], 0.0, 0.0, note="no candidate was valued before the time limit")]
    upper: float | None = None
    if len(done[0].row) == len(cols) and len(done) > 1:
        mix, security, upper = solve_mix_bounds([c.row for c in done])
    else:
        mix, security = [1.0] * len(done), done[0].worst
    return SearchResult(done, len(cols), sims, (time.perf_counter() - t0) * 1000.0, mix, security, truncated, cache_hits, len(evaluation_cache), complete is not None,
                        security_upper=upper, gap=None if upper is None else max(0.0, upper - security), allowed=allowed,
                        stratified_columns=0 if complete is not None else coverage, lookahead_turns=lookahead_turns, columns=cols, likelihood=likelihood)


def eligible_rows(cands: Sequence[Candidate], finite: Sequence[int]) -> set[int]:
    """The candidates that may be played: certain wins (against every sampled plan) if there are any, else those that never lose outright, else all of them."""
    sampled_wins = [i for i in finite if cands[i].win == 1.0]
    sampled_safe = [i for i in finite if cands[i].lose == 0.0]
    eligible = set(sampled_wins or sampled_safe or finite)
    # An empty slot has an opportunity cost. Keep a delay only when the simultaneous simulations
    # improve its corresponding movement-only plan (or the best available movement-only fallback).
    plain = [i for i in finite if R.DELAY not in cands[i].plan]
    for i in list(eligible):
        c = cands[i]
        if R.DELAY not in c.plan or not plain:
            continue
        parent = next((j for j in plain if cands[j].plan == R.movement_orders(c.plan)), max(plain, key=lambda j: cands[j].mean))
        b = cands[parent]
        if 0.75 * c.mean + 0.25 * c.worst <= 0.75 * b.mean + 0.25 * b.worst + 0.002:
            eligible.discard(i)
    return eligible or set(plain or finite)


def choose(result: SearchResult, rng: random.Random, *, confidence: float, chosen_style: str | None, style_bonus: float, temperature: float = 0.06,
           override_margin: float = 0.12, balance: float | None = None) -> tuple[Candidate, dict[str, Any]]:
    """The final plan: a draw from ``(1-λ)·softmax(value) + λ·equilibrium mix``. λ is ``balance``, or without one it falls as the opponent model gains confidence.
    Plans in ``chosen_style`` get a bonus in the softmax part, unless that would mean playing one worse than the best by more than ``override_margin`` (then the best style plays: the guardrail).

    The softmax runs over the *eligible* candidates only, with the largest eligible score subtracted, so the best eligible plan always has weight 1 and the
    normalisation cannot underflow however small the temperature. A candidate whose values are not finite is never eligible; when nothing finite remains, or the
    distribution is degenerate, the choice is the best finite candidate (``info['degenerate']``)."""
    cands = result.candidates
    if not cands:
        raise ValueError("choose needs at least one candidate")
    if isinstance(temperature, bool) or not isinstance(temperature, (int, float)) or not math.isfinite(float(temperature)) or temperature <= 0.0:
        raise ValueError(f"temperature must be a positive finite number, got {temperature!r}")
    if balance is not None and not 0.0 <= balance <= 1.0:
        raise ValueError(f"balance is a share between 0 and 1, got {balance!r}")
    if len(result.mix) != len(cands):
        raise ValueError("the equilibrium mix does not match the candidates")
    finite = [i for i, c in enumerate(cands) if math.isfinite(c.mean) and math.isfinite(c.worst)]
    if not finite:
        return cands[0], {"lambda": 0.0, "probability": 1.0, "overridden": False, "bestValue": 0.0, "degenerate": True, "worstCase": None}
    eligible = eligible_rows(cands, finite)
    lam = min(0.8, max(0.15, 0.7 * (1.0 - confidence) + 0.15)) if balance is None else float(balance)
    best_value = max(cands[i].mean for i in finite)
    overridden = False
    bonus_ok = True
    if chosen_style is not None:
        in_style = [c for c in cands if c.style == chosen_style and math.isfinite(c.mean)]
        if not in_style or max(c.mean for c in in_style) < best_value - override_margin:
            bonus_ok = False
            overridden = True
    for i in finite:
        c = cands[i]
        c.score = 0.75 * c.mean + 0.25 * c.worst + (style_bonus if bonus_ok and c.style == chosen_style else 0.0)
    top = max(cands[i].score for i in eligible)                                   # the largest *eligible* score: ineligible plans must not set the scale
    exp = [math.exp(max(-745.0, (cands[i].score - top) / temperature)) if i in eligible else 0.0 for i in range(len(cands))]
    z = sum(exp)
    mix_ok = all(math.isfinite(m) and m >= 0.0 for m in result.mix)
    p = [(1.0 - lam) * e / z + (lam * m if (i in eligible and mix_ok) else 0.0) for i, (e, m) in enumerate(zip(exp, result.mix))] if z > 0.0 else []
    total = sum(p)
    degenerate = not p or not math.isfinite(total) or total <= 0.0
    if degenerate:
        pick = max(eligible, key=lambda i: cands[i].score)
        p = [1.0 if i == pick else 0.0 for i in range(len(cands))]
    else:
        p = [x / total for x in p]
        pick = rng.choices(range(len(cands)), p)[0]
    rows = [c.row for c in cands]
    worst = (min(sum(p[i] * rows[i][j] for i in range(len(cands))) for j in range(len(rows[0])))
             if rows[0] and all(len(r) == len(rows[0]) for r in rows) else None)
    return cands[pick], {"lambda": round(lam, 3), "probability": round(p[pick], 4), "overridden": overridden, "bestValue": round(best_value, 4),
                         "degenerate": degenerate, "worstCase": None if worst is None else round(worst, 4)}
