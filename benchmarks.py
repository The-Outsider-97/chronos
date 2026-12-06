"""Paired, frozen search comparison on the current authoritative rules.

The reference directory is an unchanged checkout of an earlier Chronos revision.
Only its rules import is rebound to current rules so movement changes do not
confound playing strength. No reference code is imported by live gameplay.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import importlib.util
import json
import random
import statistics
import sys
import time
from pathlib import Path
from typing import Any

from . import heur, opponent, rules as R, search
from .match import Match
from .npc import Npc
from .training import decision_seed, summarize


def load_reference(directory: Path) -> tuple[Any, Any, Any]:
    name = 'applications.chronos_reference'
    spec = importlib.util.spec_from_file_location(name, directory / '__init__.py', submodule_search_locations=[str(directory)])
    if spec is None or spec.loader is None:
        raise ValueError('baseline must be a Chronos source directory')
    package = importlib.util.module_from_spec(spec)
    sys.modules[name] = package
    spec.loader.exec_module(package)
    sys.modules[name+'.rules'] = R
    return tuple(importlib.import_module(name+'.'+module) for module in ('heur', 'opponent', 'search'))


def play(modules: tuple[Any, Any, Any], *, side: int, level: str, size: int, seed: int, samples: int, per_style: int, max_turns: int) -> dict[str, Any]:
    h, o, s = modules
    match = Match(f'bench-{size}-{level}-{seed}-{side}', 'npc-slai', R.Rules(size=size, max_turns=max_turns),
                  [{'kind': 'slai' if seat == side else 'npc', 'level': level} for seat in (0, 1)])
    npc, model = Npc(level, seed), o.OpponentModel('frozen')
    lat, sims = [], 0
    while not match.over:
        if match.phase == 'choice':
            for seat in (0, 1):
                if match.needs_choice(seat):
                    match.submit_choice(seat, R.CONTINUE)
            continue
        rng = random.Random(decision_seed(seed, 0, match.turn, side))
        t0 = time.perf_counter()
        result = s.run_search(match.state, side, model, h.STYLES, rng, samples=samples, per_style=per_style, time_limit_s=60)
        if result.truncated:
            raise RuntimeError('a fixed-work benchmark was truncated by wall time')
        preferred = max(result.candidates, key=lambda c: c.mean).style
        candidate, _ = s.choose(result, rng, confidence=model.confidence(), chosen_style=preferred, style_bonus=.07, temperature=.06)
        lat.append((time.perf_counter()-t0)*1000)
        sims += result.sims
        npc.rng.seed(decision_seed(seed, 0, match.turn, 1-side))
        plans = [[], []]
        plans[side], plans[1-side] = candidate.plan, npc.plan(match.state, 1-side)
        for seat in (0, 1):
            R.validate_plan(match.state, seat, plans[seat])
            match.submit_plan(seat, plans[seat])
        match.resolve()
    points = match.state.core_points()
    return {'size': size, 'opponent': level, 'seed': seed, 'side': side, 'turns': len(match.history),
            'result': 'draw' if match.outcome.winner is None else 'win' if match.outcome.winner == side else 'loss',
            'reason': match.outcome.reason, 'coreAdvantage': points[side]-points[1-side],
            'strategosAlive': int(match.state.strategos_alive(side)), 'decisionMs': lat,
            'simulations': sims, 'searchMs': sum(lat), 'illegalPlans': 0, 'agentUsage': {}}


def paired_interval(records: dict[str, list[dict[str, Any]]], seed: int) -> list[float]:
    """Cluster bootstrap by seed, keeping all boards, opponents, sides and variants together."""
    groups: dict[tuple[Any, ...], dict[str, list[float]]] = {}
    for variant, games in records.items():
        for game in games:
            key = (game['seed'],)
            groups.setdefault(key, {}).setdefault(variant, []).append({'win': 1.0, 'draw': .5, 'loss': 0.0}[game['result']])
    differences = [statistics.mean(g['updated'])-statistics.mean(g['baseline']) for g in groups.values()]
    rng = random.Random(seed)
    samples = sorted(statistics.mean(rng.choices(differences, k=len(differences))) for _ in range(5000))
    return [samples[125], samples[4874]]


def compare(directory: Path, *, trials: int = 4, sizes: tuple[int, ...] = R.SIZES, levels: tuple[str, ...] = ('rookie', 'regular', 'veteran'),
            seed: int = 20261301, samples: int = 12, per_style: int = 3, max_turns: int = 40) -> dict[str, Any]:
    if trials < 1:
        raise ValueError('trials must be positive')
    reference = load_reference(directory)
    variants = {'baseline': reference, 'updated': (heur, opponent, search)}
    records: dict[str, list[dict[str, Any]]] = {name: [] for name in variants}
    cpu_start = time.process_time()
    for size in sizes:
        for modules in variants.values():
            modules[0].Ctx(R.State.initial(R.Rules(size=size)), 0)
        for level in levels:
            for trial in range(trials):
                for side in (0, 1):
                    order = list(variants)
                    random.Random(decision_seed(seed, trial, size, side)).shuffle(order)
                    for name in order:
                        records[name].append(play(variants[name], side=side, level=level, size=size, seed=seed+trial,
                                                  samples=samples, per_style=per_style, max_turns=max_turns))
    summary = {name: summarize(games) for name, games in records.items()}
    by_level = {level: {name: summarize([g for g in games if g['opponent'] == level]) for name, games in records.items()} for level in levels}
    return {'rules': R.RULES_VERSION, 'scope': 'frozen search only, uniform opponent model, current NPCs and rules for both variants',
            'config': {'trials': trials, 'sizes': sizes, 'levels': levels, 'seed': seed, 'samples': samples, 'perStyle': per_style, 'maxTurns': max_turns},
            'baselineFiles': {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in directory.glob('*.py')},
            'summary': summary, 'byOpponent': by_level, 'scoreDifference': summary['updated']['score']-summary['baseline']['score'],
            'pairedScoreDifference95': paired_interval(records, seed), 'bootstrapCluster': 'seed, with all boards, opponents and sides together',
            'cpuSeconds': time.process_time()-cpu_start, 'records': records,
            'limits': ['Finite paired games cannot establish general playing strength.',
                       'Policy learning and optional agent performance are measured separately.',
                       'Search candidates and opponent coverage change; simulation counts are reported, not assumed equal.']}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline-dir', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--trials', type=int, default=4)
    parser.add_argument('--seed', type=int, default=20261301)
    parser.add_argument('--sizes', type=int, nargs='+', default=list(R.SIZES))
    parser.add_argument('--levels', nargs='+', choices=('rookie', 'regular', 'veteran'), default=['rookie', 'regular', 'veteran'])
    parser.add_argument('--samples', type=int, default=12)
    parser.add_argument('--per-style', type=int, default=3)
    parser.add_argument('--max-turns', type=int, default=40)
    args = parser.parse_args(argv)
    report = compare(args.baseline_dir, trials=args.trials, sizes=tuple(args.sizes), levels=tuple(args.levels), seed=args.seed,
                     samples=args.samples, per_style=args.per_style, max_turns=args.max_turns)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2)+'\n', encoding='utf-8')
    print(json.dumps({k: report[k] for k in ('summary', 'scoreDifference', 'pairedScoreDifference95', 'cpuSeconds')}, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
