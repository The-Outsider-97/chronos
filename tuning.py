"""What was measured from played games and is shipped with Chronos: the weights of the position evaluation and the strongest deployments.

Both live in ``data/`` as checked JSON documents that name the rules and features they were measured under and carry their evidence (how many games, against what,
with which seeds). A file that is missing, damaged or made for other rules is reported and ignored, never repaired: the player then uses the hand-set evaluation, or
the older deployment bandit, and says so.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from . import rules as R
from .heur import EVAL_FEATURES

DATA = Path(__file__).resolve().parent / "data"
EVALUATION_FILE, DEPLOYMENT_FILE = "evaluation.json", "deployments.json"
EVALUATION_SCHEMA, DEPLOYMENT_SCHEMA = "chronos.evaluation.v1", "chronos.deployments.v1"
PROMOTION_FILE, PROMOTION_SCHEMA = "promotion.json", "chronos.promotion.v1"
BOUND = 60.0
Arm = tuple[R.Army, str]


def _document(path: Path, schema: str) -> dict[str, Any]:
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or doc.get("schema") != schema or doc.get("rules") != R.RULES_VERSION:
        raise ValueError("it is for other rules or another version of Chronos")
    return doc


def _number(x: Any, low: float, high: float) -> float:
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or not low <= x <= high:
        raise ValueError(f"a number is outside [{low}, {high}]")
    return float(x)


def load_evaluation(path: Path = DATA / EVALUATION_FILE) -> tuple[tuple[float, ...] | None, str]:
    """(the fitted weights in ``EVAL_FEATURES`` order, or ``None`` for the hand-set evaluation; where they came from)."""
    try:
        doc = _document(path, EVALUATION_SCHEMA)
        if doc.get("features") != list(EVAL_FEATURES) or not isinstance(doc.get("weights"), list) or len(doc["weights"]) != len(EVAL_FEATURES):
            raise ValueError("it is for other features")
        return tuple(_number(x, -BOUND, BOUND) for x in doc["weights"]), "learned"
    except (OSError, ValueError) as exc:
        return None, f"hand-set (the learned weights were ignored: {exc})"


def load_promotion(folder: Path) -> dict[str, Any] | None:
    """The record ``training promote`` left beside the learner's checkpoints, or ``None`` when there is no usable one: then no policy has a say."""
    try:
        doc = _document(folder / PROMOTION_FILE, PROMOTION_SCHEMA)
        _number(doc["balance"], 0.0, 1.0)
        _number(doc["styleBonus"], 0.0, 1.0)
        return doc if isinstance(doc.get("parameterHash"), str) and isinstance(doc.get("promoted"), bool) else None
    except (OSError, ValueError, KeyError):
        return None


def board_key(rules: R.Rules) -> str:
    return f"{rules.size}{'+cavalry' if rules.cavalry else ''}"


def load_deployments(path: Path = DATA / DEPLOYMENT_FILE) -> tuple[dict[str, dict[Arm, float]], str]:
    """(board -> deployment -> its measured score against the other strong deployments, where it came from). Boards the file does not name use the bandit."""
    try:
        doc = _document(path, DEPLOYMENT_SCHEMA)
        table: dict[str, dict[Arm, float]] = {}
        for key, rows in doc["boards"].items():
            size, cavalry = int(key.split("+")[0]), key.endswith("+cavalry")
            legal = R.army_options(R.Rules(size=size, cavalry=cavalry))
            arms: dict[Arm, float] = {}
            for row in rows:
                arm = ((row["scouts"], row["cavalry"]), row["formation"])
                if arm[0] not in legal or arm[1] not in R.FORMATION_NAMES[:-1]:
                    raise ValueError(f"{key}: {row} is not a legal deployment")
                arms[arm] = _number(row["score"], 0.0, 1.0)
            if not arms:
                raise ValueError(f"{key} names no deployment")
            table[board_key(R.Rules(size=size, cavalry=cavalry))] = arms
        return table, "measured"
    except (OSError, ValueError, KeyError, TypeError, AttributeError, R.RuleError) as exc:
        return {}, f"none (the measured deployments were ignored: {exc})"


def load_matchups(path: Path = DATA / DEPLOYMENT_FILE) -> dict[str, dict[str, dict[str, float]]]:
    """board -> our deployment -> the opponent's -> our measured score ("scouts/cavalry:formation"). Empty when the file is missing, damaged or has none."""
    try:
        names = {f"{R.army_key((s, c))}:{f}" for s in R.ARMY_SCOUTS for c in range(R.CAVALRY_MAX + 1) for f in R.FORMATION_NAMES[:-1]}
        table: dict[str, dict[str, dict[str, float]]] = {}
        for board, rows in _document(path, DEPLOYMENT_SCHEMA).get("matchups", {}).items():
            if any(a not in names or set(row) - names for a, row in rows.items()):
                raise ValueError(f"{board} names an unknown deployment")
            table[board] = {a: {b: _number(v, 0.0, 1.0) for b, v in row.items()} for a, row in rows.items()}
        return table
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}
