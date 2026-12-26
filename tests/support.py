"""Shared test helpers: the SLAI checkout and a brain wired like the application's."""
from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from applications.tools import slai
from applications.chronos.bridge import SlaiBridge
from applications.chronos.brain import BrainConfig, ModelBook, SlaiBrain
from applications.chronos.knowledge import TacticStore, load_library
from applications.chronos.learner import ChronosLearner
from applications.chronos.tuning import load_evaluation

ROOT = slai.activate(slai.find_slai_root(None))
LIBRARY = Path(__file__).resolve().parents[1] / "data" / "tactics.json"


def make_brain(tmp: Path, *, learning: str = "off", think_ms: int = 300, samples: int = 12, per_style: int = 3, bridge: SlaiBridge | None = None, seed: int = 1,
               **config: Any) -> tuple[SlaiBrain, dict[str, Any]]:
    store: dict[str, Any] = {}
    bridge = bridge or SlaiBridge(enabled=())
    learner = ChronosLearner(learning, tmp / "learning", min_episodes=2, max_episodes=4, seed=seed) if ROOT is not None else ChronosLearner("off", None)
    tactics = TacticStore(tmp / "knowledge.sqlite3", load_library(LIBRARY))
    book = ModelBook(store.get, store.__setitem__)
    return SlaiBrain(bridge, learner, tactics, book, BrainConfig(think_ms=think_ms, samples=samples, per_style=per_style, weights=load_evaluation()[0], **config), seed=seed), store
