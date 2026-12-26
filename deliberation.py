"""One turn of the council (``council``), from the forecast to the drawn plan, and what is learned once the turn has been revealed.

``prepare`` runs before the search (what will the opponent do, which campaigns are possible), ``decide`` after it (campaign, proposals, risk, lead, shares, the draw) and
``review`` when the opponent's plan is public. ``decide`` changes nothing that lasts: whatever it wants to remember waits in the ``Note`` until the turn has really been
played, so a decision that is thrown away or asked for twice leaves no trace."""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field, replace
from typing import Any, Sequence

from . import campaign as C
from . import foresight as F
from .council import ADVISER_LABELS, ADVISERS, Council, CouncilRecord, learn, shares
from .heur import Ctx, STYLE_LABELS, STYLES, classify_plan, evaluate, situation
from .rules import Move, State
from .search import COUNTER, Candidate, SearchResult, eligible_rows, simulate, solve_mix

HEDGE = (0.50, 1.00)             # how much of the prediction adviser's answer is aimed at the forecast without any trust in it and with full trust
CAMPAIGN_MARGIN = 0.10           # how much worse than the best candidate a plan of the campaign may look
COMMITMENT = 1.0                 # a campaign that is under way counts as this many successes more: a plan for several turns is not dropped for a trifle
GAIN = 0.05                      # a campaign that raised the value of the position by this much was a success


@dataclass
class Prepared:
    forecast: dict[str, Any]
    trust: float
    facts: dict[str, bool]
    extra: list[Candidate]
    barred: str | None               # the campaign given up now, and why
    why: str | None


@dataclass
class Note:
    """Everything a decision leaves to be settled when its turn is revealed. Private until then."""
    turn: int
    plans: list[tuple[list[Move], float]]            # the candidates that could be drawn, with their probability
    proposals: dict[str, list[float]]                # adviser -> its probabilities over ``plans``
    answers: dict[str, list[float]]                  # the forecasts by model
    forecast: list[float]
    trust: float
    running: C.Running | None
    closed: tuple[str, bool] | None                  # a campaign that ended with this decision, and whether it did any good
    view: dict[str, Any] = field(default_factory=dict)


def prepare(council: Council, record: CouncilRecord, state: State, side: int, sit: dict[str, Any], plain: Sequence[float], running: C.Running | None, value: float, rng: random.Random,
            stages: dict[str, str]) -> Prepared:
    forecast, stages["prediction"] = council.forecast(record, F.situation_code(situation(state, 1 - side)), plain)
    trust, stages["evaluation"] = council.trust(record)
    trust = trust if stages["prediction"].startswith("real") else 0.0                # a stand-in for the forecast has earned no trust
    ctx = Ctx(state, side)
    facts = C.facts_of(sit, ctx)
    why = C.verdict(running, value, facts, state.turn) if running else None
    barred = running.name if running and why else None
    extra: list[Candidate] = []
    for campaign in C.CAMPAIGNS:
        if campaign.name == barred or not C.carried_through(campaign, facts):
            continue
        plans = C.plans_for(campaign, facts, ctx, rng)
        for plan in plans if running and running.name == campaign.name else plans[:1]:
            extra.append(Candidate(plan, classify_plan(state, side, plan), tuple(plan), campaign=campaign.name, note=C.current_step(campaign, facts).name))
    return Prepared(forecast, trust, facts, extra, barred, why)


def _mix(rows: Sequence[Sequence[float]], among: Sequence[int], n: int) -> list[float]:
    """The equilibrium mix over the candidates ``among``, as probabilities over all ``n``."""
    out = [0.0] * n
    if len(among) == 1:
        out[among[0]] = 1.0
        return out
    mix, _ = solve_mix([list(rows[i]) for i in among])
    for i, p in zip(among, mix):
        out[i] = p
    return out


def decide(council: Council, record: CouncilRecord, state: State, side: int, result: SearchResult, ready: Prepared, running: C.Running | None, value: float, *, chosen_style: str | None,
           promoted: bool, override_margin: float, rng: random.Random, stages: dict[str, str]) -> tuple[Candidate, dict[str, Any], Note]:
    cands = result.candidates
    n, width = len(cands), max(len(c.row) for c in cands)
    usable = [i for i, c in enumerate(cands) if len(c.row) == width and all(math.isfinite(v) for v in c.row)]
    if not usable:
        usable = [0]
    rows = [c.row for c in cands]
    # ---- what is not worth proposing: outright losing plans (the search's rule), then plans that are too risky for the Strategos (the Collaborative Agent's judgement)
    eligible = sorted(eligible_rows(cands, usable))
    stopped: set[int] = set()
    if any(cands[i].risk > 0.0 for i in eligible):
        found, stages["risk"] = council.too_risky(record, [cands[i].risk for i in eligible])
        stopped = {eligible[k] for k in found}
        if len(stopped) < len(eligible):
            eligible = [i for i in eligible if i not in stopped]
        else:
            stopped = set()                                                         # every plan is dangerous: then the least bad one is still to be found
    else:
        stages["risk"] = "off (no candidate risks the Strategos)"
    # ---- the forecast, plan by plan
    p = ready.forecast["p"]
    weights = result.likelihood if len(result.likelihood) == width else [1.0] * width
    total = sum(weights)
    expected = [sum(w * v for w, v in zip(weights, rows[i])) / total if len(rows[i]) == width else -1.0 for i in range(n)]
    # ---- the campaign
    possible = [c for c in C.CAMPAIGNS if c.name != ready.barred and C.carried_through(c, ready.facts)]
    of = {c.name: found for c in possible if (found := [i for i in eligible if C.serves(c, ready.facts, cands[i].style, cands[i].campaign)])}
    rates = C.success_rates({name: max(0.5 * (expected[i] + cands[i].mean) for i in rowset) for name, rowset in of.items()}, record.campaigns)
    if running and running.name in rates and running.name != ready.barred:
        good, tries = rates[running.name]
        rates[running.name] = (min(tries, good + COMMITMENT), tries)
    name, stages["planning"] = council.campaign(ready.facts, rates, ready.barred) if rates else (None, "off (no campaign can be carried through)")
    closed = None
    if running is not None and running.name != name:
        closed = (running.name, value - running.start >= GAIN)
    if name is None:
        now = None
    elif running is not None and running.name == name:
        now = replace(running)
    else:
        now = C.Running(name, state.turn, value, value, state.turn, f"{C.BY_NAME[running.name].label} was given up: {ready.why}" if running and ready.why else
                        "it promises more" if running else "first campaign")
    # ---- what every adviser proposes
    hedge = HEDGE[0] + (HEDGE[1] - HEDGE[0]) * ready.trust
    aimed = {i: [hedge * expected[i] + (1.0 - hedge) * v for v in rows[i]] for i in eligible}
    best = max(cands[i].mean for i in eligible)
    in_style = [i for i in eligible if cands[i].style == chosen_style and cands[i].mean >= best - override_margin]
    proposals = {"search": _mix(rows, eligible, n), "prediction": _mix([aimed.get(i, ()) for i in range(n)], eligible, n)}      # type: ignore[arg-type]
    if name in of:                                                                  # a campaign is worth something, but not a bad turn: then only its best plan is put forward
        sound = [i for i in of[name] if cands[i].mean >= best - CAMPAIGN_MARGIN]
        proposals["planning"] = _mix(rows, sound or [max(of[name], key=lambda i: cands[i].mean)], n)
    if chosen_style is not None and in_style:
        proposals["learning"] = _mix(rows, in_style, n)
    present = [a for a in ADVISERS if a in proposals and a not in council.silent()]
    # ---- the weighing
    lead, stages["collaborative"] = council.lead(record, present)
    share = shares(record, present, promoted, lead, ready.trust)
    final = [sum(share[a] * proposals[a][i] for a in present) for i in range(n)]
    pick = rng.choices(range(n), final)[0]
    kept = [i for i in range(n) if final[i] > 1e-6]
    by_style = lambda q: max(STYLES, key=lambda s: sum(q[i] for i in range(n) if cands[i].style == s))                            # noqa: E731
    step = C.current_step(C.BY_NAME[name], ready.facts) if name else None
    view = {
        "lead": lead, "advisers": [{"key": a, "label": ADVISER_LABELS[a], "share": round(share[a], 3), "style": by_style(proposals[a]), "styleLabel": STYLE_LABELS[by_style(proposals[a])],
                                    "backed": round(proposals[a][pick], 3), "expected": round(sum(q * expected[i] for i, q in enumerate(proposals[a]) if q), 3),
                                    "record": [round(v, 1) for v in record.track.get(a, [0.0, 0.0])]} for a in present],
        "forecast": {"styles": {s: round(v, 3) for s, v in zip(STYLES, p)}, "likely": STYLES[p.index(max(p))], "likelyLabel": STYLE_LABELS[STYLES[p.index(max(p))]],
                     "models": {F.MODEL_LABELS[k]: round(v, 3) for k, v in ready.forecast["weights"].items()}, "trust": round(ready.trust, 3), "aim": round(hedge, 3), "how": stages["prediction"]},
        "campaign": None if name is None or step is None else {"key": name, "label": C.BY_NAME[name].label, "step": step.name, "stepLabel": step.label, "since": now.since, "why": now.reason,        # type: ignore[union-attr]
                                                               "steps": [{"label": s.label, "current": s is step} for s in C.BY_NAME[name].steps], "backed": pick in of[name]},
        "givenUp": None if ready.barred is None else {"label": C.BY_NAME[ready.barred].label, "why": ready.why},
        "counter": {"made": sum(c.note == COUNTER for c in cands), "played": cands[pick].note == COUNTER, "odds": round(sum(final[i] for i in range(n) if cands[i].note == COUNTER), 3)},
        "stopped": len(stopped), "tuning": {k: round(v, 4) for k, v in record.tuning.items()}}
    note = Note(state.turn, [(list(cands[i].plan), final[i]) for i in kept], {a: [proposals[a][i] for i in kept] for a in present}, ready.forecast["answers"], list(p), ready.trust, now, closed, view)
    matrix = [rows[i] for i in kept]
    worst = min(sum(final[i] * row[j] for i, row in zip(kept, matrix)) for j in range(width)) if width else None
    info = {"lambda": round(share.get("search", 1.0), 3), "probability": round(final[pick], 4), "overridden": chosen_style is not None and not in_style, "bestValue": round(best, 4), "degenerate": False,
            "worstCase": None if worst is None else round(worst, 4)}
    return cands[pick], info, note


def review(council: Council, record: CouncilRecord, note: Note, before: State, side: int, foe_plan: list[Move], foe_style: str, game: int, *, lookahead: int,
           weights: Sequence[float] | None, strategos_fell: bool) -> None:
    """The turn is public. Judge the forecast and every adviser against what the opponent really played, and let the Adaptive Agent retune."""
    style = STYLES.index(foe_style)
    record.trust = note.trust
    F.score(note.answers, record.losses, style)
    if note.answers:
        record.cases = (record.cases + [(f"{game}:{note.turn // 4}", list(note.forecast), style)])[-48:]
    worth = [simulate(before, side, plan, foe_plan, lookahead_turns=lookahead, weights=weights)[0] for plan, _ in note.plans]
    values = {a: sum(q * w for q, w in zip(mix, worth)) for a, mix in note.proposals.items()}
    ours = sum(q * w for (_, q), w in zip(note.plans, worth))
    learn(record, values, ours)
    record.care = [0.98 * record.care[0] + float(not strategos_fell), 0.98 * record.care[1] + float(strategos_fell)]
    if note.closed:
        close_campaign(record, *note.closed)
    how = council.adapt(record)
    note.view["review"] = {"played": foe_style, "playedLabel": STYLE_LABELS[foe_style], "expected": round(note.forecast[style], 3), "hit": note.forecast[style] == max(note.forecast),
                           "values": {a: round(v, 3) for a, v in values.items()}, "council": round(ours, 3), "best": max(values, key=values.get), "adaptive": how,       # type: ignore[arg-type]
                           "tuning": {k: round(v, 4) for k, v in record.tuning.items()}}


def close_campaign(record: CouncilRecord, name: str, good: bool) -> None:
    was = record.campaigns.get(name, [0.0, 0.0])
    record.campaigns[name] = [0.95 * was[0] + float(good), 0.95 * was[1] + 1.0]


def position_value(state: State, side: int, weights: Sequence[float] | None) -> float:
    return evaluate(state, side, weights=weights)
