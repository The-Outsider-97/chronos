"""The council: how the SLAI agents play Chronos together.

Every turn the search lays out candidate plans against plans the opponent might play. The council's *advisers* then each say how they would choose among them, as
probabilities over the candidates, and the plan is drawn from the weighted sum of what they say:

* **Search**      the equilibrium mix: what cannot be exploited, whoever the opponent is.
* **Prediction**  the best answer to the forecast of the *Prediction Agent* (``foresight``), counter-plans made for it included (``search.improve``), hedged by as much as the *Evaluation Agent*'s verdict on that forecast allows.
* **Planning**    the plans that carry out the campaign the *Planning Agent* has chosen (``campaign``).
* **Learning**    the plans in the style chosen by the policy SLAI's external learner is training.

Who counts how much is learned. When a turn is revealed, what every adviser proposed is played out by the real rules against the plan the opponent *really* played, so
all of them are judged every turn, not only the one whose plan was drawn. Better advice earns a larger share. How fast shares move, how long old evidence counts and
how evenly the voices are kept is set by the *Adaptive Agent* from whether the weighing pays: whether the council does better than its average adviser. The *Collaborative Agent* appoints the turn's
lead from the advisers' track records and stops plans that risk the Strategos more than experience allows. No adviser ever falls silent: each keeps a minimum share.

``CouncilRecord`` is what is remembered about one opponent (inside its ``opponent.OpponentModel``). Every agent that cannot be asked is replaced by something plain and
named as such: ``stages`` says ``real`` only when the agent itself answered. Nothing here sees a plan before it is revealed."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

from . import campaign as C
from . import foresight as F

ADVISERS = ("search", "prediction", "planning", "learning")
ADVISER_LABELS = {"search": "Search", "prediction": "Prediction", "planning": "Planning", "learning": "Learning"}
SHARES = {"search": 0.25, "prediction": 0.40, "planning": 0.25, "learning": 0.10}         # before anything is known about an opponent (measured: docs/SLAI.md)
PROMOTED_SHARE = 0.25            # the learning adviser's share once ``training promote`` has shown that its policy plays better
LEAD_BONUS = 1.5                 # the lead's share is multiplied by this
TRUST_BONUS = 0.40               # what full trust adds to the prediction adviser's first share
VOICE = 0.25                     # whatever happens, every adviser keeps this part of its first share
STEP = 8.0                       # how strongly one turn's result moves the shares, at the Adaptive Agent's base learning rate
TUNING = {"learning_rate": 0.01, "exploration_rate": 0.30, "discount_factor": 0.95, "temperature": 1.0}      # the Adaptive Agent's own starting point
TRUST_CASES = 48                 # forecasts the Evaluation Agent looks at
TRUST_BLOCK = 4                  # neighbouring turns of a game that count as one block of evidence
CARE = (6.0, 1.0)                # (turns the Strategos survived, turns it fell) assumed before anything is known
AS_GOOD = 0.02                   # advice this close to the best of the turn was good advice
TRACK = (2.0, 2.0)               # (good, tries) assumed per adviser
MAX_HISTORY, MAX_ARMS, MAX_REWARDS = 160, 40, 8
KEPT_AFTER_CHANGE = 6            # turns of history that still count when the opponent has changed its ways


class InvalidRecord(ValueError):
    pass


def _numbers(doc: Any, names: Sequence[str], low: float, high: float, what: str) -> dict[str, float]:
    if not isinstance(doc, dict) or set(doc) - set(names):
        raise InvalidRecord(f"invalid {what}")
    for v in doc.values():
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not low <= v <= high:
            raise InvalidRecord(f"{what} holds an impossible number {v!r}")
    return {k: float(v) for k, v in doc.items()}


def _pairs(doc: Any, names: Sequence[str], what: str) -> dict[str, list[float]]:
    if not isinstance(doc, dict) or set(doc) - set(names):
        raise InvalidRecord(f"invalid {what}")
    for v in doc.values():
        if not isinstance(v, list) or len(v) != 2 or any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or x < 0 for x in v) or v[0] > v[1] + 1e-9:
            raise InvalidRecord(f"{what} holds an impossible count")
    return {k: [float(v[0]), float(v[1])] for k, v in doc.items()}


@dataclass
class CouncilRecord:
    """What the council remembers about one opponent."""
    history: list[F.Turn] = field(default_factory=list)                        # (game, style, situation) of every revealed turn, the oldest dropped
    arms: list[str] = field(default_factory=list)                              # the opponent's deployments, oldest first: "scouts/cavalry:formation"
    losses: dict[str, float] = field(default_factory=dict)                     # decayed log loss of the forecasting models
    cases: list[tuple[str, list[float], int]] = field(default_factory=list)    # (block, forecast, style played) for the Evaluation Agent
    weights: dict[str, float] = field(default_factory=dict)                    # log weight of every adviser
    track: dict[str, list[float]] = field(default_factory=dict)                # adviser -> [good, tries], decayed
    campaigns: dict[str, list[float]] = field(default_factory=dict)            # campaign -> [good, tries]
    care: list[float] = field(default_factory=lambda: [0.0, 0.0])              # turns our Strategos survived and fell
    tuning: dict[str, float] = field(default_factory=lambda: dict(TUNING))
    rewards: list[float] = field(default_factory=list)                         # how much better the weighed advice was than the advisers' average, lately
    trust: float = 0.0

    def see(self, game: int, style: int, situation: int, *, changed: bool = False) -> None:
        """A turn of the opponent has been revealed and read. ``changed``: it has changed its ways, so most of what is remembered no longer speaks for it."""
        self.history.append((game, style, situation))
        if changed:
            self.history, self.cases = self.history[-KEPT_AFTER_CHANGE:], self.cases[-2 * TRUST_BLOCK:]
            self.losses = {k: 0.5 * v for k, v in self.losses.items()}
        del self.history[:-MAX_HISTORY]

    @classmethod
    def from_json(cls, doc: Any, arm_names: Sequence[str]) -> "CouncilRecord":
        """The checked record. Raises ``InvalidRecord`` (``opponent.validate_model`` turns it into its own error, and the file is set aside)."""
        if doc is None:
            return cls()
        if not isinstance(doc, dict):
            raise InvalidRecord("the council record is not an object")
        history = doc.get("history", [])
        if not isinstance(history, list) or len(history) > MAX_HISTORY or any(
                not isinstance(t, list) or len(t) != 3 or any(type(v) is not int or v < 0 for v in t) or t[1] >= F.K or t[2] > 5 for t in history):
            raise InvalidRecord("invalid history")
        arms = doc.get("arms", [])
        if not isinstance(arms, list) or len(arms) > MAX_ARMS or any(a not in arm_names for a in arms):
            raise InvalidRecord("invalid deployments")
        cases = doc.get("cases", [])
        if not isinstance(cases, list) or len(cases) > TRUST_CASES or any(
                not isinstance(c, list) or len(c) != 3 or not isinstance(c[0], str) or type(c[2]) is not int or not 0 <= c[2] < F.K or not isinstance(c[1], list) or len(c[1]) != F.K
                or any(type(v) not in (int, float) or not 0.0 <= v <= 1.0 for v in c[1]) for c in cases):
            raise InvalidRecord("invalid forecasts")
        rewards = _numbers(dict(enumerate(doc.get("rewards", []))), range(MAX_REWARDS), -10.0, 10.0, "rewards")
        care = _pairs({"care": [doc.get("care", [0.0, 0.0])[1], sum(doc.get("care", [0.0, 0.0]))]}, ("care",), "care")["care"]
        return cls([(t[0], t[1], t[2]) for t in history], list(arms), _numbers(doc.get("losses", {}), F.MODELS, -100.0, 100.0, "losses"),
                   [(c[0], [float(v) for v in c[1]], c[2]) for c in cases], _numbers(doc.get("weights", {}), ADVISERS, -50.0, 50.0, "shares"),
                   _pairs(doc.get("track", {}), ADVISERS, "track record"), _pairs(doc.get("campaigns", {}), tuple(C.BY_NAME), "campaign record"), [care[1] - care[0], care[0]],
                   {**TUNING, **_numbers(doc.get("tuning", {}), tuple(TUNING), 0.0, 10.0, "tuning")}, list(rewards.values()),
                   _numbers({"trust": doc.get("trust", 0.0)}, ("trust",), 0.0, 1.0, "trust")["trust"])

    def to_json(self) -> dict[str, Any]:
        r = lambda d: {k: round(v, 5) for k, v in d.items()}                                                      # noqa: E731
        return {"history": [list(t) for t in self.history], "arms": self.arms, "losses": r(self.losses), "cases": [[b, [round(v, 5) for v in p], s] for b, p, s in self.cases],
                "weights": r(self.weights), "track": {k: [round(x, 4) for x in v] for k, v in self.track.items()}, "campaigns": {k: [round(x, 4) for x in v] for k, v in self.campaigns.items()},
                "care": [round(v, 4) for v in self.care], "tuning": r(self.tuning), "rewards": [round(v, 4) for v in self.rewards], "trust": round(self.trust, 4)}

    def view(self) -> dict[str, Any]:
        return {"turns": len(self.history), "trust": round(self.trust, 3), "tuning": {k: round(v, 4) for k, v in self.tuning.items()},
                "track": {k: [round(v[0], 1), round(v[1], 1)] for k, v in self.track.items()}, "campaigns": {k: [round(v[0], 1), round(v[1], 1)] for k, v in self.campaigns.items()}}


# ---------------------------------------------------------------------------------------------------------------------- the agents' parts
class Council:
    """Asks the agents. Every method returns its answer and how it came about (``real …`` or ``lite …``)."""

    def __init__(self, bridge: Any, budget_s: Callable[[], float], silent: Callable[[], tuple[str, ...]] = tuple) -> None:
        self.bridge, self.budget_s, self.silent = bridge, budget_s, silent

    def _ask(self, key: str, job: Callable[[Any], Any], plain: Any, instead: str, real: str = "real") -> tuple[Any, str]:
        if key in self.silent():
            return plain, "off (left out)"
        try:
            return self.bridge.call(key, job, self.budget_s()), real
        except Exception as exc:                                                     # noqa: BLE001 - whatever is wrong with an agent, the game goes on and says so
            return plain, f"lite ({instead}; {str(exc)[:80] or type(exc).__name__})"

    # ---- prediction
    def forecast(self, record: CouncilRecord, situation: int, plain: Sequence[float]) -> tuple[dict[str, Any], str]:
        """The opponent's next style. ``plain`` is the opponent model's own estimate, which is all there is before a first turn or without the agent."""
        asked = F.questions(record.history, situation)
        if not asked:
            return {"answers": {}, "p": list(plain), "weights": {}}, "real (nothing revealed yet)" if self.bridge.usable("prediction") else "lite (no agent)"
        answers, how = self._ask("prediction", lambda agent: F.ask(agent, asked), {}, "counting styles")
        if not answers:
            return {"answers": {}, "p": list(plain), "weights": {}}, how if how.startswith("lite") else "lite (the agent withheld every forecast)"
        p, weights = F.blend(answers, record.losses)
        return {"answers": answers, "p": p, "weights": weights}, f"real ({len(answers)} forecasts)"

    def foe_arms(self, arms: Sequence[str]) -> tuple[dict[str, float], str]:
        """The deployment the opponent will choose, from those of its earlier games: arm -> probability."""
        seen = sorted(set(arms))
        if len(arms) < 2 or len(seen) < 2:
            return ({seen[0]: 1.0} if seen else {}), "real (one deployment seen)" if seen else "nothing seen yet"

        def job(agent: Any) -> dict[str, float]:
            import time
            n, marginal = len(arms), [(0.5 + arms.count(a)) for a in seen]
            base = F._row(marginal)
            links = list(zip(arms, arms[1:]))
            transition = [F._row([2.0 * base[j] + sum(1 for x, y in links if x == a and y == b) for j, b in enumerate(seen)]) for a in seen]
            emission = [F._row([0.96 * (i == j) + 0.04 / len(seen) for j in range(len(seen))]) for i in range(len(seen))]
            now = time.time()
            out = agent.predict(target={"target_id": "chronos.deployment", "type": "categorical", "categories": seen}, horizon={"steps": 1, "step_seconds": F.STEP_S},
                                data={"observations": [{"observed_at": now - (n - i) * F.STEP_S, "value": a} for i, a in enumerate(arms)]},
                                model={"id": "hmm", "parameters": {"initial": base, "transition": transition, "emission": emission}})
            p = out["data"]["forecasts"][0]["probabilities"]
            return {a: float(p.get(a, 0.0)) for a in seen}

        return self._ask("prediction", job, {a: arms.count(a) / len(arms) for a in seen}, "counting deployments")

    # ---- evaluation
    def trust(self, record: CouncilRecord) -> tuple[float, str]:
        """How far the forecasts may be relied on, 0 to 1: from the Evaluation Agent's independent score of them against an even guess, on the cautious side."""
        if "evaluation" in self.silent():
            return 0.0, "off (left out)"
        if len({c[0] for c in record.cases}) < 2:
            return 0.0, "real (too few forecasts to judge)" if self.bridge.usable("evaluation") else "lite (no agent)"
        even = [1.0 / F.K] * F.K
        records = [{"block": b, "reference": [float(k == s) for k in range(F.K)], "candidate": p, "baseline": even} for b, p, s in record.cases]
        verdict, how = self._ask("evaluation", lambda agent: self.bridge._verdict(agent, "control", records, None), None, "the last verdict stands")        # noqa: SLF001
        if verdict is None:
            return record.trust, how                                                # not judged anew: what was last judged still holds
        ratio, interval = verdict.get("errorRatio"), verdict.get("errorRatioInterval")
        if not isinstance(ratio, (int, float)):
            return 0.0, "real (no verdict)"
        upper = interval[1] if isinstance(interval, (list, tuple)) and len(interval) == 2 and interval[1] is not None else 1.0
        cautious = 0.5 * (float(ratio) + float(upper))
        return max(0.0, min(1.0, (1.0 - cautious) / 0.6)), f"real (error {float(ratio):.2f} of an even guess, {len(record.cases)} forecasts)"

    # ---- planning
    def campaign(self, facts: dict[str, bool], rates: dict[str, tuple[float, float]], barred: str | None) -> tuple[str | None, str]:
        """The Planning Agent's campaign: the most successful one that can be carried through from here. ``barred``: the one just given up."""
        names = [c.name for c in C.CAMPAIGNS if c.name in rates and c.name != barred]
        known = {**facts, **{f"open_{c.name}": c.name in names for c in C.CAMPAIGNS}}

        def job(agent: Any) -> str | None:
            self._teach(agent)
            for i, c in enumerate(C.CAMPAIGNS):
                good, tries = rates.get(c.name, (0.0, 1.0))
                agent.method_stats[(C.ROOT, str(i))].update(success=float(good), total=float(tries))
            agent.memo_table.clear()
            agent.world_state = dict(known)
            steps = agent.decompose_task(agent.task_library[C.ROOT].copy(), dict(known))
            return steps[0].name.split("__")[1] if steps else None

        plain = max((n for n in names if C.carried_through(C.BY_NAME[n], facts)), key=lambda n: rates[n][0] / rates[n][1], default=None)
        return self._ask("planning", job, plain, "best success rate")

    @staticmethod
    def _teach(agent: Any) -> None:
        """Register the campaigns with the Planning Agent, once per agent."""
        if C.ROOT in agent.task_library:
            return
        from src.agents.planning.planning_types import Task, TaskType                                  # type: ignore

        def primitive(c: C.Campaign, i: int, step: C.Step) -> Any:
            ready = [lambda s, need=step.needs: bool(s.get(need))] + ([lambda s, name=f"open_{c.name}": bool(s.get(name))] if i == 0 else [])
            gives = [lambda s, fact=step.gives: s.__setitem__(fact, True)] if step.gives else []
            task = Task(f"ch__{c.name}__{step.name}", TaskType.PRIMITIVE, preconditions=ready, effects=gives, duration=1.0)
            task.id = task.name
            return task

        root = Task(C.ROOT, TaskType.ABSTRACT, methods=[[primitive(c, i, s) for i, s in enumerate(c.steps)] for c in C.CAMPAIGNS], duration=3.0)
        root.id = C.ROOT
        agent.register_task(root)
        # Of the agent's rankers only the success-rate one (GB, untrained) reads the statistics given here; its default route picks by measured speed. It must not write
        # its log into SLAI's source folder either.
        agent.heuristic_selector.heuristic_priority = ["GB"]
        agent.heuristic_selector.performance_log_path = None

    # ---- collaboration
    def lead(self, record: CouncilRecord, present: Sequence[str]) -> tuple[str | None, str]:
        """The adviser the Collaborative Agent hands this turn to, from the advisers' real track records."""
        def track(name: str) -> tuple[float, float]:
            good, tries = record.track.get(name, (0.0, 0.0))
            return good + TRACK[0], tries - good + TRACK[1]

        def job(agent: Any) -> str | None:
            self._judge(agent, {f"agent:{n}": track(n) for n in present})
            out = agent.coordinate_tasks([{"id": "turn", "type": "chronos_turn", "requirements": ["plan_turn"], "estimated_risk": 0.2}],
                                         {n: {"capabilities": ["plan_turn"], "current_load": 0} for n in present})
            return next((str(a.get("agent")) for a in out.get("assignments", {}).values() if a.get("agent") in present), None)

        if "collaborative" in self.silent():
            return None, "off (left out)"
        plain = max(present, key=lambda n: track(n)[0] / sum(track(n)), default=None)
        return self._ask("collaborative", job, plain, "best track record")

    def too_risky(self, record: CouncilRecord, risks: Sequence[float]) -> tuple[set[int], str]:
        """The candidates (by index) the Collaborative Agent stops: their risk to the Strategos is above its limit, given how often it has really fallen against this opponent."""
        if "collaborative" in self.silent():
            return set(), "off (left out)"
        care = (record.care[0] + CARE[0], record.care[1] + CARE[1])

        def job(agent: Any) -> set[int]:
            self._judge(agent, {"task:strategos": care, "agent:chronos": care})
            verdicts = {r: agent.assess_risk(r, task_type="strategos", source_agent="chronos", record=False).recommended_action for r in {round(x, 4) for x in risks}}
            return {i for i, r in enumerate(risks) if verdicts[round(r, 4)] in ("human_review", "halt_and_escalate")}

        return self._ask("collaborative", job, {i for i, r in enumerate(risks) if r >= 0.75}, "a fixed limit")

    @staticmethod
    def _judge(agent: Any, posterior: dict[str, tuple[float, float]]) -> None:
        """Give the agent's risk model the real results. It would otherwise learn from its own verdicts (it counts what it lets pass as safe)."""
        if agent.runtime_config.delegate_during_coordination:
            object.__setattr__(agent.runtime_config, "delegate_during_coordination", False)              # choose who leads; there is nothing to hand to another agent
            object.__setattr__(agent.runtime_config, "shared_memory_enabled", False)                     # who leads is as secret as the plan until the turn is revealed
        model = agent._risk_model                                                                         # noqa: SLF001 - the agent offers no other way to give it evidence
        model.restore({**model.snapshot(), "posterior": {k: [a, b] for k, (a, b) in posterior.items()}, "event_counts": {k: 1 for k in posterior}})

    # ---- adaptation
    def adapt(self, record: CouncilRecord) -> str:
        """The Adaptive Agent retunes how the council learns from how it has been doing."""
        def job(agent: Any) -> dict[str, float]:
            tuner = agent.tuner
            tuner.import_state({"params": dict(record.tuning)})
            tuner.adapt(list(record.rewards))
            return {k: float(tuner.params[k]) for k in TUNING}

        record.tuning, how = self._ask("adaptive", job, record.tuning, "tuning unchanged")
        return how


# ---------------------------------------------------------------------------------------------------------------------- the arithmetic of the council
def shares(record: CouncilRecord, present: Sequence[str], promoted: bool, lead: str | None = None, trust: float = 0.0) -> dict[str, float]:
    """How much each adviser counts, from what it has shown and the Adaptive Agent's tuning."""
    first = {a: PROMOTED_SHARE if a == "learning" and promoted else SHARES[a] for a in present}
    if "prediction" in first:
        first["prediction"] += TRUST_BONUS * trust                                   # forecasts that the Evaluation Agent has found good count for more
    total = sum(first.values())
    first = {a: v / total for a, v in first.items()}
    heat = max(0.05, record.tuning["temperature"])
    logs = {a: math.log(first[a]) + record.weights.get(a, 0.0) / heat for a in present}
    top = max(logs.values())
    earned = {a: math.exp(v - top) for a, v in logs.items()}
    total = sum(earned.values())
    even = max(VOICE, min(0.9, record.tuning["exploration_rate"]))
    out = {a: ((1.0 - even) * earned[a] / total + even * first[a]) * (LEAD_BONUS if a == lead else 1.0) for a in present}
    total = sum(out.values())
    return {a: v / total for a, v in out.items()}


def learn(record: CouncilRecord, values: dict[str, float], council_value: float) -> None:
    """A turn is revealed: ``values`` is what each adviser's proposal is worth against the plan that was really played, ``council_value`` what the council's mix is worth."""
    average = sum(values.values()) / len(values)
    rate = STEP * record.tuning["learning_rate"] / TUNING["learning_rate"]
    keep = min(0.999, record.tuning["discount_factor"])
    for a in ADVISERS:
        record.weights[a] = keep * record.weights.get(a, 0.0) + (rate * (values[a] - average) if a in values else 0.0)
    top = max(record.weights.values())
    record.weights = {a: max(-6.0, w - top) for a, w in record.weights.items()}                          # only differences count; nobody falls further behind than can be made up
    best = max(values.values())
    for a, v in values.items():
        good, tries = record.track.get(a, [0.0, 0.0])
        record.track[a] = [keep * good + float(v >= best - AS_GOOD), keep * tries + 1.0]
    record.rewards = (record.rewards + [max(-2.0, min(2.0, 10.0 * (council_value - average)))])[-MAX_REWARDS:]
