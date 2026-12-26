"""What the SLAI player wants over several turns: campaigns, planned by SLAI's Planning Agent.

The search looks one turn ahead. A *campaign* is an intention that outlives the turn ("break their hold, then take the core"): a sequence of steps, each with a fact it
needs, a fact it brings about and a mix of roles for the pieces. The Planning Agent holds them as methods of one task (an HTN, ``planning_types.Task``): it checks every
step against the facts of the position and against what the steps before it bring about, passes over campaigns that cannot be carried through, and among the others
takes the one with the best success rate. That rate is evidence, not a rule: what the search makes of the campaign's next move here, together with how the campaign has
turned out against this opponent before.

A step becomes real moves through its roles (``heur.compose_plan``): two pieces guard while three advance, for instance, which no single style of play does. Those plans
join the search's candidates, so a campaign is always judged by the exact simulation like everything else."""
from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Any

from .heur import Ctx, compose_plan
from .rules import SCORE_VALUE, STRATEGOS, in_core

Roles = tuple[tuple[str, int], ...]
ROOT = "ch_win"
PATIENCE = 3                        # turns without a gain after which a campaign is given up
EVIDENCE = 6.0                      # the search's view of a campaign counts as this many campaigns carried out


@dataclass(frozen=True)
class Step:
    name: str
    label: str
    roles: Roles
    needs: str                      # the fact that must hold (or have been brought about by an earlier step)
    gives: str | None               # the fact it brings about; the step is over once it holds


@dataclass(frozen=True)
class Campaign:
    name: str
    label: str
    steps: tuple[Step, ...]


HOLD = Step("hold", "hold what has been taken", (("core_hold", 3), ("contest", 1), ("core_rush", 1)), "on_core", None)
CAMPAIGNS: tuple[Campaign, ...] = (
    Campaign("storm", "Storm the core", (
        Step("gather", "bring the Scouts to the gates", (("core_rush", 5),), "core_open", "at_gates"),
        Step("occupy", "enter together", (("core_rush", 4), ("guard", 1)), "at_gates", "on_core"), HOLD)),
    Campaign("break", "Break their hold", (
        Step("contest", "take their pieces off the core", (("contest", 3), ("trade", 2)), "foe_on_core", "leading"),
        Step("occupy", "take their place", (("core_rush", 4), ("contest", 1)), "leading", "on_core"), HOLD)),
    Campaign("guarded", "Advance under guard", (
        Step("shield", "make the Strategos safe", (("guard", 2), ("core_rush", 3)), "own_strategos_alive", "own_strategos_safe"),
        Step("advance", "advance with an escort", (("core_rush", 3), ("guard", 2)), "own_strategos_safe", "on_core"),
        Step("hold", "hold with the escort", (("core_hold", 3), ("guard", 2)), "on_core", None))),
    Campaign("hunt", "Hunt the Strategos", (
        Step("close_in", "close the net", (("hunt", 3), ("core_rush", 2)), "foe_strategos_alive", "foe_strategos_in_reach"),
        Step("strike", "strike", (("hunt", 4), ("contest", 1)), "foe_strategos_in_reach", None))),
    Campaign("grind", "Win the exchanges", (
        Step("trade", "trade where it pays", (("trade", 4), ("guard", 1)), "contact", "ahead_material"),
        Step("occupy", "use the numbers", (("core_rush", 4), ("guard", 1)), "ahead_material", None))),
)
BY_NAME = {c.name: c for c in CAMPAIGNS}


def facts_of(sit: dict[str, Any], ctx: Ctx) -> dict[str, bool]:
    """The public facts the steps are written in, for the side of ``ctx``."""
    state = ctx.state
    gates = sum(1 for p in ctx.alive if SCORE_VALUE[state.kinds[p]] and state.kinds[p] != STRATEGOS
                and (in_core(ctx.rules, state.pos[p]) or any(in_core(ctx.rules, d) for d in ctx.dests[p])))
    return {"core_open": sit["foe_core"] < 7, "at_gates": gates >= 3, "on_core": sit["own_points"] >= 2, "leading": sit["own_points"] > sit["foe_points"],
            "foe_on_core": sit["foe_points"] > 0, "own_strategos_alive": bool(sit["own_strategos"]), "own_strategos_safe": not sit["own_exposure"],
            "foe_strategos_alive": bool(sit["foe_strategos"]), "foe_strategos_in_reach": bool(sit["foe_exposure"]),
            "contact": any(ctx.own_attack[state.pos[p]] for p in ctx.foe_alive), "ahead_material": sit["own_material"] > sit["foe_material"]}


def carried_through(campaign: Campaign, facts: dict[str, bool]) -> bool:
    """Whether every step's need holds now or is brought about on the way (what the Planning Agent works out; here for when it cannot be asked)."""
    known = dict(facts)
    for step in campaign.steps:
        if not known.get(step.needs):
            return False
        if step.gives:
            known[step.gives] = True
    return True


def current_step(campaign: Campaign, facts: dict[str, bool]) -> Step:
    """The first step that is not over."""
    return next((s for s in campaign.steps if s.gives is None or not facts.get(s.gives)), campaign.steps[-1])


def serves(campaign: Campaign, facts: dict[str, bool], style: str, made_for: str) -> bool:
    """Whether a candidate carries out the campaign's current step: it was built for it, or it is a plan in the style that does most of the step's work."""
    return made_for == campaign.name or style == current_step(campaign, facts).roles[0][0]


def plans_for(campaign: Campaign, facts: dict[str, bool], ctx: Ctx, rng: random.Random) -> list[list[tuple[int, int]]]:
    """Concrete plans for the campaign's current step: the straightforward one and a varied one."""
    roles = current_step(campaign, facts).roles
    out: list[list[tuple[int, int]]] = []
    for noise in (0.0, 0.6):
        plan = compose_plan(ctx, roles, rng, noise=noise)
        if plan and plan not in out:
            out.append(plan)
    return out


def success_rates(values: dict[str, float], record: dict[str, list[float]]) -> dict[str, tuple[float, float]]:
    """campaign -> (successes, tries) for the Planning Agent: the search's value in [-1, 1] as ``EVIDENCE`` tries, plus what happened before."""
    out = {}
    for name, value in values.items():
        good, tries = record.get(name, (0.0, 0.0))
        out[name] = (EVIDENCE * 0.5 * (1.0 + value) + good, EVIDENCE + tries)
    return out


@dataclass
class Running:
    """The campaign a seat is carrying out."""
    name: str
    since: int
    start: float                     # the value of the position when it began
    best: float
    best_turn: int
    reason: str = "first campaign"


def verdict(running: Running, value: float, facts: dict[str, bool], turn: int) -> str | None:
    """Why the running campaign must be planned anew now, or ``None`` to go on with it."""
    campaign = BY_NAME[running.name]
    if not carried_through(campaign, facts):
        return "it can no longer be carried through"
    if value > running.best + 0.02:
        running.best, running.best_turn = value, turn
    if turn - running.best_turn >= PATIENCE:
        return f"no progress for {PATIENCE} turns"
    return None
