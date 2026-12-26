"""Playing one version of the SLAI player against another, and the two decisions that rest on it:

* ``training ablate``    what each choice in the player's make-up is worth: the player as configured against the same player with one thing changed;
* ``training promote``   whether the trained style policy plays better with a say than without one. Only then does the application give it one, and only to that policy.

Both sides of a match are complete players with their own opponent models, learner and random stream. The unit is a matched *pair*: one seed played twice, each player
once on either side, so that neither the side nor the seed favours anyone. Results come with a 95% t interval over pairs (``stats``). Search effort is fixed (no
clock), so a result does not depend on the computer. ``Switcher`` is an opponent that shares no code or weights with ``heur`` and ``npc``.
"""
from __future__ import annotations

import argparse
import json
import random
import shutil
import sys
import tempfile
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any, Callable, Sequence

from ..tools import slai
from ..tools.storage import atomic_write_json
from . import rules as R
from . import stats
from .brain import BrainConfig, ModelBook, SlaiBrain
from .bridge import PLAYING, SlaiBridge
from .checkpoints import checkpoint_folder
from .knowledge import TacticStore, load_library
from .learner import ChronosLearner, policy_folder
from .match import Match
from .npc import LEVELS, Npc
from .rules import Move, State
from .seeds import decision_seed
from .tuning import PROMOTION_FILE, PROMOTION_SCHEMA

HERE = Path(__file__).resolve().parent
NO_CLOCK_MS = 10**8
Seats = Sequence[dict[str, Any]]


# ---------------------------------------------------------------------------------------------------------------------- opponents
class Switcher:
    """Plays from the rules alone and changes its whole aim every few turns: rush the core, hunt the Strategos, or sit tight and take what comes near."""

    AIMS = ("rush", "kill", "turtle")

    def __init__(self, seed: int = 0, period: int = 3, noise: float = 0.3) -> None:
        self.rng, self.period, self.noise = random.Random(seed), period, noise
        self.order = list(self.AIMS)
        self.rng.shuffle(self.order)

    def aim(self, turn: int) -> str:
        return self.order[((turn - 1) // self.period) % len(self.order)]

    def _worth(self, st: State, side: int, aim: str, piece: int, dst: int, hit: dict[int, int]) -> float:
        n, src, kind = st.rules.size, st.pos[piece], st.kinds[piece]
        far = lambda a, b: max(abs(a // n - b // n), abs(a % n - b % n))                                   # noqa: E731
        mid, king, target = (n // 2) * n + n // 2, st.pos[st.strategos(side)], st.pos[st.strategos(1 - side)]
        victim = st.cell[dst]
        prey = R.VALUE[st.kinds[victim]] if victim >= 0 else 0
        gain = R.SCORE_VALUE[kind] * (R.modifier(st.rules, dst) - R.modifier(st.rules, src))
        danger = min(2, hit.get(dst, 0))
        if kind == R.STRATEGOS:
            return (4 if hit.get(src) else -3) - 6 * bool(danger) - (9 if victim >= 0 else 0)
        if aim == "rush":
            return 2.5 * gain + 0.8 * (far(src, mid) - far(dst, mid)) + 1.5 * prey - 0.3 * danger
        if aim == "kill":
            closer = 1.6 * (far(src, target) - far(dst, target)) if target >= 0 else 0.5 * (far(src, mid) - far(dst, mid))
            return closer + 1.4 * prey + (20 if dst == target else 0) - 0.1 * R.VALUE[kind]
        home = 0.7 * (abs(far(src, king) - 2) - abs(far(dst, king) - 2)) if king >= 0 else 0.0
        return home + (3 * prey + 2 * R.modifier(st.rules, dst) if victim >= 0 else 0) + (0 if danger else 1.2 * gain) - 0.6 * danger

    def plan(self, st: State, side: int) -> list[Move]:
        aim, mine = self.aim(st.turn), st.alive(side)
        hit: dict[int, int] = {}
        for p in st.alive(1 - side):
            for d in R.legal_destinations(st, p):
                hit[d] = hit.get(d, 0) + 1
        options = [(self._worth(st, side, aim, p, d, hit) + self.rng.random() * self.noise, p, d) for p in mine for d in R.legal_destinations(st, p)
                   if st.cell[d] < 0 or st.cell[d] // st.cap != side]
        low, high = R.required_moves(st, side)
        plan: list[Move] = []
        used: set[int] = set()
        taken: set[int] = set()
        for value, p, d in sorted(options, reverse=True):
            if len(plan) >= high:
                break
            if p not in used and d not in taken and (value >= 0 or len(plan) < low):
                plan.append((p, d))
                used.add(p)
                taken.add(d)
        for p in mine:                                                                                      # every piece must move when few are left
            if len(plan) < low and p not in used:
                plan.append((p, R.legal_destinations(st, p)[0]))
                used.add(p)
        return plan


class Scripted:
    """A scripted opponent in the seat of a player."""

    def __init__(self, kind: str, seed: int) -> None:
        self.kind, self.source = kind, Switcher(seed) if kind == "switcher" else Npc(kind, seed)
        self.seat = {"kind": "npc", "level": kind if kind in LEVELS else "veteran"}

    def deploy(self, rules: R.Rules, side: int, seed: int) -> tuple[R.Army, str]:
        return R.CLASSIC_ARMY, "classic"

    def plan(self, match: Match, side: int, seed: int) -> list[Move]:
        self.source.rng.seed(seed)
        return self.source.plan(match.state, side)

    def observe(self, match: Match, record: dict[str, Any]) -> None:
        pass

    def finish(self, match: Match) -> None:
        pass


class Player:
    """A complete SLAI player for measurements: its opponent models live in memory, it writes nothing, and it never sees the clock."""

    seat = {"kind": "slai"}

    def __init__(self, config: BrainConfig, tactics: TacticStore, *, learner: ChronosLearner | None = None, deploys: bool = False, remembers: bool = True, bridge: SlaiBridge | None = None) -> None:
        self.own = bridge is None                                             # ``bridge``: the real agents, shared by all players of a measurement (they keep nothing
        self.bridge = bridge or SlaiBridge(enabled=())                        # between calls: ``council`` hands them everything they need each time)
        self.deploys, self.remembers = deploys, remembers
        self.brain = SlaiBrain(self.bridge, learner or ChronosLearner("off"), tactics, self._book(),
                               replace(config, think_ms=NO_CLOCK_MS, governor=False, opponent_learning="session"))

    @staticmethod
    def _book() -> ModelBook:
        return ModelBook(lambda key: None, lambda key, doc: None)

    def deploy(self, rules: R.Rules, side: int, seed: int) -> tuple[R.Army, str]:
        return self.brain.select_deployment(rules, side, "slai", seed) if self.deploys else (R.CLASSIC_ARMY, "classic")

    def plan(self, match: Match, side: int, seed: int) -> list[Move]:
        if not self.remembers:
            self.brain.book = self._book()
        self.brain.rng.seed(seed)
        return self.brain.decide_plan(match, side)[0]

    def observe(self, match: Match, record: dict[str, Any]) -> None:
        self.brain.observe(match, {k: v for k, v in record.items() if k != "reads"})

    def finish(self, match: Match) -> None:
        self.brain.finish(match)

    def close(self) -> None:
        if self.own:
            self.bridge.close()


def agents() -> SlaiBridge:
    """The real SLAI agents for a measurement. Raises when one is missing: a player with stand-ins is another player."""
    bridge = SlaiBridge(enabled=PLAYING).start()
    missing = [f"{k}: {bridge.stages[k].error}" for k in PLAYING if not bridge.usable(k)]
    if missing:
        bridge.close()
        raise RuntimeError("these SLAI agents could not be loaded: " + "; ".join(missing))
    return bridge


# ---------------------------------------------------------------------------------------------------------------------- matches
def play(a: Any, b: Any, side: int, rules: R.Rules, seed: int, name: str) -> float:
    """One match with ``a`` on ``side``; ``a``'s score. Each player sees the match through its own eyes: the other seat is a person's or a scripted opponent's, never
    another copy of itself, so neither can learn from the other's thoughts."""
    players = [b, b]
    players[side] = a
    match = Match(name, "slai-slai", rules, [{"kind": "slai"}, {"kind": "slai"}], seed)
    seats: list[Seats] = []
    for s in (0, 1):
        other = {"kind": "player"} if isinstance(players[1 - s], Player) else players[1 - s].seat
        seats.append([players[s].seat, other] if s == 0 else [other, players[s].seat])
    match.begin_deployment()
    chosen = [players[s].deploy(rules, s, seed) for s in (0, 1)]
    for s, (army, formation) in enumerate(chosen):
        match.submit_formation(s, R.formation_tiles(rules, s, formation, army), army)

    def as_seen_by(s: int) -> Match:
        match.seats = [dict(x) for x in seats[s]]
        return match

    while not match.over:
        if match.phase == "choice":
            for s in (0, 1):
                if match.needs_choice(s):
                    match.submit_choice(s, R.CONTINUE)
            continue
        plans = [players[s].plan(as_seen_by(s), s, decision_seed(seed, 0, match.turn, s)) for s in (0, 1)]
        for s in (0, 1):
            R.validate_plan(match.state, s, plans[s])
            match.submit_plan(s, plans[s])
        record = match.resolve()
        for s in (0, 1):
            players[s].observe(as_seen_by(s), record)
    for s in (0, 1):
        players[s].finish(as_seen_by(s))
    assert match.outcome is not None
    return 0.5 if match.outcome.winner is None else float(match.outcome.winner == side)


def pairs(make_a: Callable[[], Any], make_b: Callable[[int], Any], rules: R.Rules, count: int, seed: int, progress: Callable[[], None] = lambda: None) -> list[float]:
    """``count`` matched pairs; the score of ``a`` in each. Both players start every match without memories of the last."""
    out = []
    for k in range(count):
        total = 0.0
        for side in (0, 1):
            a, b = make_a(), make_b(seed + k)
            try:
                total += play(a, b, side, rules, seed + k, f"trial-{rules.size}-{seed + k}-{side}")
            finally:
                for p in (a, b):
                    if isinstance(p, Player):
                        p.close()
        out.append(total / 2.0)
        progress()
    return out


def summary(scores: Sequence[float]) -> dict[str, Any]:
    i = stats.t_interval(scores)
    return {"score": round(i["mean"], 4), "interval95": None if i["interval"] is None else [round(x, 4) for x in i["interval"]], "pairs": i["clusters"]}


def verdict(row: dict[str, Any]) -> str:
    low, high = row["interval95"] or (0.0, 1.0)
    return "stronger" if low > 0.5 else "weaker" if high < 0.5 else "inconclusive"


# ---------------------------------------------------------------------------------------------------------------------- ablate
#: What is changed -> the settings of the changed player. ``deploys`` and ``remembers`` belong to ``Player``.
CHANGES: dict[str, dict[str, Any]] = {
    "hand-set evaluation": {"weights": None},
    "without the council": {"council": False},
    "without prediction": {"silent": ("prediction",)},
    "without planning": {"silent": ("planning",)},
    "without evaluation": {"silent": ("evaluation",)},
    "without collaboration": {"silent": ("collaborative",)},
    "without adaptation": {"silent": ("adaptive",)},
    "one more guessed turn": {"lookahead_turns": 2},
    "no opponent model": {"remembers": False},
    "estimated deployment": {"deployments": {}, "deploys": True},
    "as version 3.5": {"weights": None, "balance": None, "lookahead_turns": 2, "policy_say": True, "council": False},
}


def ablate(config: BrainConfig, tactics: TacticStore, *, names: Sequence[str], sizes: Sequence[int], count: int, seed: int, log: Callable[[str], None] = print,
           bridge: SlaiBridge | None = None) -> list[dict[str, Any]]:
    """The changed player's score against the player as configured, per change and board. Below 0.5: what was changed is worth having."""
    rows = []
    for name in names:
        change = dict(CHANGES[name])
        deploys, remembers = change.pop("deploys", False), change.pop("remembers", True)
        changed = replace(config, **change)
        for size in sizes:
            rules = R.Rules(size=size)
            scores = pairs(lambda: Player(changed, tactics, deploys=deploys, remembers=remembers, bridge=bridge), lambda s: Player(config, tactics, deploys=deploys, bridge=bridge), rules, count, seed)
            row = {"change": name, "size": size, **summary(scores)}
            row["verdict"] = verdict(row)
            rows.append(row)
            log(f"{name:<22} {size:>2}x{size:<2}  score {row['score']:.3f}  95% {row['interval95']}  {row['verdict']}")
    return rows


# ---------------------------------------------------------------------------------------------------------------------- promote
def recheck(scores: dict[int, list[float]]) -> dict[str, Any]:
    """SLAI's Evaluation Agent recomputes the comparison from the raw pairs; it shares no code with this module. When it cannot, the answer says so."""
    bridge = SlaiBridge(enabled=("evaluation",)).start()
    try:
        rows = [(f"{size}-{k}", s) for size, row in scores.items() for k, s in enumerate(row)]
        loss = lambda xs: sum((1.0 - x) ** 2 for x in xs) / len(xs)                                      # noqa: E731
        out = bridge.independent_check("control", [{"block": b, "reference": [1.0], "candidate": [s], "baseline": [1.0 - s]} for b, s in rows],
                                       {"candidate_error": loss([s for _, s in rows]), "baseline_error": loss([1.0 - s for _, s in rows]), "cases": len(rows)}, budget_s=60.0)
    finally:
        bridge.close()
    interval = out.get("errorRatioInterval")
    out["confirms"] = bool(out["status"] == "checked" and interval and interval[1] < 1.0 and out.get("verdict") != "claim_mismatch")
    return out


def promote(config: BrainConfig, tactics: TacticStore, learning: Path, *, short_dir: Path | None = None, balance: float, style_bonus: float, sizes: Sequence[int], count: int, seed: int,
            check: Callable[[dict[int, list[float]]], dict[str, Any]] = recheck, log: Callable[[str], None] = print, bridge: SlaiBridge | None = None) -> dict[str, Any]:
    """The trained policy with a say against the same player without one, on every board, with seeds it was not trained on. Promoted only when the lower end of the
    interval is above one half on *every* board, testing left the policy unchanged, and the independent check confirms it. The record is written either way."""
    with tempfile.TemporaryDirectory(prefix="chronos-promote-", ignore_cleanup_errors=True) as tmp:
        copy = Path(tmp) / "learning"
        shutil.copytree(learning, copy)                                                                       # tested on a copy: the trained state is never touched
        name = policy_folder()
        kept, _ = checkpoint_folder(learning, name, short_dir)
        if kept.parent != learning and kept.is_dir():                                                         # its checkpoints are in the short folder (``checkpoints``)
            shutil.copytree(kept, copy / name, dirs_exist_ok=True)
        learner = ChronosLearner("evaluate", copy)
        try:
            tested = learner.parameter_hash()
            if not tested:
                raise RuntimeError(learner.error or "the learner is not available")
            step = learner.status()["head"]["trainingStep"]
            if not step:
                raise RuntimeError("the policy has not been trained yet: run a batch with --mode train first")
            told = replace(config, balance=balance, style_bonus=style_bonus, policy_say=True)
            silent = replace(config, policy_say=False)
            scores, boards = {}, {}
            for size in sizes:
                scores[size] = pairs(lambda: Player(told, tactics, learner=learner, bridge=bridge), lambda s: Player(silent, tactics, bridge=bridge), R.Rules(size=size), count, seed)
                boards[str(size)] = {**summary(scores[size]), "verdict": verdict(summary(scores[size]))}
                log(f"{size}x{size}: score with a say {boards[str(size)]['score']:.3f}, 95% {boards[str(size)]['interval95']}")
            unchanged = learner.parameter_hash() == tested
        finally:
            learner.close()
    independent = check(scores)
    record = {"schema": PROMOTION_SCHEMA, "rules": R.RULES_VERSION, "parameterHash": tested, "trainingStep": step, "balance": balance, "styleBonus": style_bonus,
              "score": round(sum(b["score"] for b in boards.values()) / len(boards), 4), "boards": boards, "seed": seed, "unchangedByTesting": unchanged, "independentCheck": independent}
    record["promoted"] = all(b["verdict"] == "stronger" for b in boards.values()) and unchanged and bool(independent.get("confirms"))
    atomic_write_json(learning / PROMOTION_FILE, record)
    return record


# ---------------------------------------------------------------------------------------------------------------------- command line
def main(argv: Sequence[str]) -> int:
    from .app import SLAI_FIELDS, brain_config, load_settings
    parser = argparse.ArgumentParser(prog="python -m applications.chronos.training", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, text in (("ablate", "what each choice in the player's make-up is worth"), ("promote", "test the trained policy and, if it plays better, give it a say")):
        p = sub.add_parser(name, help=text)
        p.add_argument("--config", help="settings file (default: the application's)")
        p.add_argument("--data-dir", help="promote: the data folder whose learner is tested (default: the application's); ablate: where the result is written")
        p.add_argument("--sizes", type=int, nargs="+", default=[9, 13], choices=R.SIZES)
        p.add_argument("--pairs", type=int, default=200 if name == "promote" else 100, help="matched pairs per board; 100 tell a difference of about 0.08 in the score")
        p.add_argument("--seed", type=int, default=9_000_000)
        if name == "ablate":
            p.add_argument("--changes", nargs="+", choices=sorted(CHANGES), default=list(CHANGES))
        else:
            p.add_argument("--policy", type=Path, help="the folder of the policy to test, e.g. <batch folder>/policy (default: the learning folder of --data-dir)")
            p.add_argument("--balance", type=float, default=0.6, help="share of the equilibrium mix while the policy has a say (with 1 it has none)")
            p.add_argument("--style-bonus", type=float, default=SLAI_FIELDS["style_bonus"].default)
    args = parser.parse_args(argv)
    if args.pairs < 2:
        parser.error("--pairs is at least 2: one pair has no interval")
    if args.command == "promote" and not 0.0 <= args.balance < 1.0:
        parser.error("--balance is from 0 up to, but not including, 1")
    if slai.activate(slai.find_slai_root()) is None:
        print("Run this from inside the SLAI folder.", file=sys.stderr)
        return 1
    settings = load_settings(args.config, args.data_dir)
    config = brain_config(settings.slai, think_ms=NO_CLOCK_MS, seed=1)
    with tempfile.TemporaryDirectory(prefix="chronos-trials-", ignore_cleanup_errors=True) as tmp:
        tactics = TacticStore(Path(tmp) / "knowledge.sqlite3", load_library(HERE / "data" / "tactics.json"))
        tactics.open()
        bridge = agents() if config.council else None
        try:
            if args.command == "ablate":
                rows = ablate(config, tactics, names=args.changes, sizes=args.sizes, count=args.pairs, seed=args.seed, bridge=bridge)
                if args.data_dir:
                    settings.data_dir.mkdir(parents=True, exist_ok=True)
                    shown = {k: v for k, v in asdict(config).items() if k not in ("deployments", "matchups")}
                    atomic_write_json(settings.data_dir / "ablation.json", {"schema": "chronos.ablation.v1", "rules": R.RULES_VERSION, "seed": args.seed, "player": shown, "rows": rows})
                return 0
            learning = args.policy or settings.data_dir / "learning"
            if not learning.is_dir():
                print(f"There is no trained policy in {learning}: run a batch with --mode train first.", file=sys.stderr)
                return 1
            record = promote(config, tactics, learning, short_dir=None if args.policy else settings.checkpoint_home(), balance=args.balance, style_bonus=args.style_bonus, sizes=args.sizes, count=args.pairs, seed=args.seed, bridge=bridge)
            print(json.dumps(record, indent=1))
            print(f"Promoted. The application gives this policy a say when {learning} is its learning folder and it is started again." if record["promoted"]
                  else "Not shown to be stronger on every board: the SLAI player goes on without it.")
            return 0
        except (RuntimeError, OSError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        finally:
            if bridge is not None:
                bridge.close()
            if tactics.repo is not None:
                tactics.repo.close()
