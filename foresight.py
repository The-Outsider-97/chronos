"""Foresight: what the opponent will do next, forecast by SLAI's Prediction Agent.

The opponent's revealed plans are read as styles of play. From that public history the Prediction Agent makes up to four forecasts of the next style, each a different
idea of how somebody plays:

* ``tendency``   a hidden Markov model whose hidden state is a lasting intention that the plans show with some noise: what are they up to lately?
* ``sequence``   a hidden Markov model with the opponent's own learned transitions: what do they do after what they just did? (feints, alternation, a drill)
* ``situation``  the tendency model over the earlier turns that looked like this one: what do they do when they are behind and their Strategos is in danger?
* ``habit``      the agent's category frequencies over everything seen; it takes part from twenty turns on (the agent abstains before).

The forecasts are blended by how well each has done against *this* opponent. The blend is a forecast, never knowledge: it is made from revealed turns only, and it is
scored against the plan that is revealed afterwards."""
from __future__ import annotations

import math
import time
from typing import Any, Sequence

from .heur import STYLES

K = len(STYLES)
MODELS = ("tendency", "sequence", "situation", "habit")
MODEL_LABELS = {"tendency": "recent intention", "sequence": "what follows what", "situation": "same situation", "habit": "long habit"}
HABIT_FROM = 20                 # labels from which the agent's category frequencies stop abstaining
WINDOW = 60                     # labels a forecast looks at
LOSS_DECAY = 0.9
FLOOR = 0.08                    # share of the uniform distribution in every blend: no style is ever ruled out
STEP_S = 60.0                   # the agent wants time stamps; they only carry the order
TARGET = "chronos.style"

Turn = tuple[int, int, int]     # (game, style, situation)


def situation_code(sit: dict[str, Any]) -> int:
    """The coarse situation of the side of ``sit``: behind, level or ahead on the core, and whether its Strategos can be taken."""
    lead = 0 if sit["own_points"] < sit["foe_points"] else 1 if sit["own_points"] == sit["foe_points"] else 2
    return 2 * lead + int(bool(sit["own_exposure"]))


def _row(weights: Sequence[float]) -> list[float]:
    total = sum(weights)
    row = [w / total for w in weights]
    row[row.index(max(row))] += 1.0 - sum(row)
    return row


def _marginal(labels: Sequence[int]) -> list[float]:
    return _row([0.5 + labels.count(k) for k in range(K)])


def _hmm(labels: Sequence[int], stay: float, clarity: float, links: Sequence[tuple[int, int]] | None = None) -> dict[str, Any]:
    marginal = _marginal(labels)
    if links is None:
        transition = [_row([stay * (i == j) + (1.0 - stay) * marginal[j] for j in range(K)]) for i in range(K)]
    else:
        transition = [_row([2.0 * marginal[j] + sum(1 for a, b in links if a == i and b == j) for j in range(K)]) for i in range(K)]
    return {"initial": marginal, "transition": transition, "emission": [_row([clarity * (i == j) + (1.0 - clarity) / K for j in range(K)]) for i in range(K)]}


def questions(history: Sequence[Turn], situation: int) -> list[tuple[str, str, list[int], dict[str, Any] | None]]:
    """What to ask the agent: (name, the agent's model, the labels, the parameters of a declared model). Empty before the first revealed turn."""
    turns = list(history)[-WINDOW:]
    labels = [t[1] for t in turns]
    if not labels:
        return []
    out: list[tuple[str, str, list[int], dict[str, Any] | None]] = [("tendency", "hmm", labels[-20:], _hmm(labels[-20:], 0.85, 0.55))]
    links = [(a[1], b[1]) for a, b in zip(turns, turns[1:]) if a[0] == b[0]]
    if len(links) >= 3:
        out.append(("sequence", "hmm", labels, _hmm(labels, 0.0, 0.93, links)))
    same = [t[1] for t in turns if t[2] == situation][-20:]
    if len(same) >= 2 and len(same) < len(labels):
        out.append(("situation", "hmm", same, _hmm(same, 0.85, 0.55)))
    if len(labels) >= HABIT_FROM:
        out.append(("habit", "category_frequency", labels, None))
    return out


def ask(agent: Any, asked: Sequence[tuple[str, str, list[int], dict[str, Any] | None]]) -> dict[str, list[float]]:
    """The Prediction Agent's answers: name -> probabilities over ``STYLES``. A forecast the agent withholds is left out."""
    out: dict[str, list[float]] = {}
    now = time.time()
    for name, model, labels, parameters in asked:
        observations = [{"observed_at": now - (len(labels) - i) * STEP_S, "value": STYLES[k]} for i, k in enumerate(labels)]
        answer = agent.predict(target={"target_id": TARGET, "type": "categorical", "categories": list(STYLES)}, horizon={"steps": 1, "step_seconds": STEP_S},
                               data={"observations": observations}, model={"id": model, **({"parameters": parameters} if parameters else {})})
        data = answer.get("data") if isinstance(answer, dict) else None
        if not isinstance(data, dict) or data.get("status") not in ("issued", "limited") or not data.get("forecasts"):
            continue
        p = data["forecasts"][0].get("probabilities") or {}
        row = [float(p.get(s, 0.0)) for s in STYLES]
        if all(math.isfinite(v) and v >= 0.0 for v in row) and sum(row) > 0.0:
            out[name] = _row(row)
    return out


def blend(answers: dict[str, list[float]], losses: dict[str, float]) -> tuple[list[float], dict[str, float]]:
    """(the forecast, the weight of every model). A model weighs by its decayed log loss against this opponent."""
    if not answers:
        return [1.0 / K] * K, {}
    known = [losses.get(n, 0.0) for n in answers]
    raw = {n: math.exp(min(known) - losses.get(n, 0.0)) for n in answers}
    total = sum(raw.values())
    weights = {n: w / total for n, w in raw.items()}
    return _row([FLOOR / K + (1.0 - FLOOR) * sum(weights[n] * answers[n][k] for n in answers) for k in range(K)]), weights


def score(answers: dict[str, list[float]], losses: dict[str, float], style: int) -> None:
    """The style that was played is known: update every model's decayed log loss relative to an even guess."""
    for name, row in answers.items():
        losses[name] = LOSS_DECAY * losses.get(name, 0.0) - math.log(max(row[style] * K, 1e-3))
