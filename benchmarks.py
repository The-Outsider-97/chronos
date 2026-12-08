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
import itertools
import collections
import gzip
import math
import tracemalloc
import sys
import time
from pathlib import Path
from typing import Any

from . import heur, opponent, rules as R, search, stats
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


def play(modules: tuple[Any, Any, Any], *, side: int, level: str, size: int, seed: int, samples: int, per_style: int, max_turns: int,
         candidate_limit: int = 32) -> dict[str, Any]:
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
        # A controlled experimental adapter caps the candidate factory identically in both pinned
        # versions. Live gameplay never monkeypatches a planner. Reordering is disabled in BOTH
        # arms so each decision has the same root-matrix ceiling (candidate_limit x samples).
        factory = s.make_candidates
        s.make_candidates = lambda *a, **kw: factory(*a, **kw)[:candidate_limit]
        try:
            result = s.run_search(match.state, side, model, h.STYLES, rng, samples=samples, per_style=per_style, time_limit_s=60, reorder_top=0)
        finally:
            s.make_candidates = factory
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
    return stats.bootstrap_interval(differences, seed)


def compare(directory: Path, *, trials: int = 4, sizes: tuple[int, ...] = R.SIZES, levels: tuple[str, ...] = ('rookie', 'regular', 'veteran'),
            seed: int = 20261301, samples: int = 12, per_style: int = 3, max_turns: int = 40, candidate_limit: int = 32) -> dict[str, Any]:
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
                                                  samples=samples, per_style=per_style, max_turns=max_turns, candidate_limit=candidate_limit))
    summary = {name: summarize(games) for name, games in records.items()}
    by_level = {level: {name: summarize([g for g in games if g['opponent'] == level]) for name, games in records.items()} for level in levels}
    return {'rules': R.RULES_VERSION, 'scope': 'frozen search only, uniform opponent model, current NPCs and rules for both variants',
            'config': {'trials': trials, 'sizes': sizes, 'levels': levels, 'seed': seed, 'samples': samples, 'perStyle': per_style, 'maxTurns': max_turns,
                       'candidateLimit': candidate_limit, 'reorderTop': 0, 'lookaheadTurns': 1, 'rootMatrixBudget': candidate_limit*samples},
            'baselineFiles': {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in directory.glob('*.py')},
            'summary': summary, 'byOpponent': by_level, 'scoreDifference': summary['updated']['score']-summary['baseline']['score'],
            'pairedScoreDifference95': paired_interval(records, seed), 'bootstrapCluster': 'seed, with all boards, opponents and sides together',
            'cpuSeconds': time.process_time()-cpu_start, 'records': records,
            'limits': ['Finite paired games cannot establish general playing strength.',
                       'Policy learning and optional agent performance are measured separately.',
                       'Both variants have the same maximum root-matrix budget; actual work can be lower after deduplication.',
                       'Finite seed samples cannot establish improved general intelligence.']}


def classic_equivalence(directory: Path, *, trials: int = 128, seed: int = 20261207) -> dict[str, Any]:
    """Differential execution against the actual pinned, unmodified v2 rules (no import rebinding)."""
    path = directory / 'rules.py'
    name = 'chronos_pinned_classic_rules'
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ValueError('baseline rules could not be loaded')
    old = importlib.util.module_from_spec(spec)
    sys.modules[name] = old
    spec.loader.exec_module(old)
    digest, slots, turns = hashlib.sha256(), 0, 0
    for size, trial in itertools.product(R.SIZES, range(trials)):
        rules = R.Rules(size=size)
        a, b = R.State.initial(rules), old.State.initial(old.Rules(size=size))
        rng = random.Random(f'{seed}:{size}:{trial}')
        for _ in range(rules.max_turns + 1):
            plans = [heur.random_plan(a, side, rng) for side in (0, 1)]
            ra, rb = R.resolve_turn(a, plans), old.resolve_turn(b, plans)
            if ra.outcome and ra.outcome.kind == 'mutual':
                a.strategoi_gone = b.strategoi_gone = True
                ca, cb = R.resolve_turn(a, plans, start_slot=ra.next_slot), old.resolve_turn(b, plans, start_slot=rb.next_slot)
                ra.slots += ca.slots; rb.slots += cb.slots
                ra.outcome, rb.outcome = ca.outcome, cb.outcome
            ea = R.finish_turn_outcome(a, ra.outcome, was_sudden_death=a.sudden_death)
            eb = old.finish_turn_outcome(b, rb.outcome, was_sudden_death=b.sudden_death)
            left = (a.pos, a.core_points(), ra.slots, ea.view() if ea else None)
            right = (b.pos, b.core_points(), rb.slots, eb.view() if eb else None)
            if left != right:
                raise AssertionError(f'Classic regression at board {size}, seed {trial}, turn {a.turn}')
            digest.update(json.dumps(left, sort_keys=True).encode())
            slots += len(ra.slots); turns += 1
            if ea is not None:
                break
            a.turn += 1; b.turn += 1
    return {'games': trials * len(R.SIZES), 'turns': turns, 'slots': slots, 'mismatches': 0, 'traceHash': digest.hexdigest(),
            'baselineRulesSha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'scope': 'Classic formation, five slots, delays disabled; identical validated submitted plans, scoring, elimination, slot logs and outcomes'}


def exact_successors(state: R.State, limit: int = 10000) -> dict[str, Any]:
    """Enumerate all plan pairs only when both full spaces and their product fit the cap."""
    counts = [R.plan_complexity(state, s)['legalPlans'] for s in (0, 1)]
    pairs = math.prod(counts)
    if pairs > limit:
        return {'submittedPairs': str(pairs), 'distinctSuccessors': None, 'reason': 'complete pair space exceeds enumeration budget'}
    plans = [search.small_plan_space(state, s, limit) for s in (0, 1)]
    if any(p is None for p in plans):
        return {'submittedPairs': str(pairs), 'distinctSuccessors': None, 'reason': 'complete plans are not enumerated for this material configuration'}
    successors, fully_executed = set(), 0
    for pair in itertools.product(*plans):
        after = state.copy()
        result = R.resolve_turn(after, pair)
        end = result.outcome
        if end and end.kind == 'mutual':
            after.strategoi_gone = True
            result = R.resolve_turn(after, pair, start_slot=result.next_slot)
            end = result.outcome
        end = R.finish_turn_outcome(after, end, was_sudden_death=state.sudden_death)
        if end is None:
            after.turn += 1
        successors.add((after.key(), after.turn, after.strategoi_gone, after.sudden_death, None if end is None else (end.kind, end.winner, end.reason)))
        fully_executed += int(all(move['outcome'] in ('moved', 'delay') for slot in result.slots for move in slot['moves']))
    return {'submittedPairs': str(pairs), 'fullyExecutedPairs': fully_executed, 'distinctSuccessors': len(successors), 'complete': True}


def _formation_game(rules: R.Rules, own: str, foe: str, side: int, seed: int, style: str) -> dict[str, Any]:
    """Scripted factorial balance screen, not an estimate of optimal-play formation strength."""
    match = Match('formation-screen', 'npc-slai', rules,
                  [{'kind': 'slai' if s == side else 'npc', 'level': 'regular'} for s in (0, 1)], seed=seed)
    match.begin_deployment()
    for s in (0, 1):
        match.submit_formation(s, R.formation_tiles(rules, s, own if s == side else foe))
    first_core, delays, effective, plans_seen, states = None, 0, 0, set(), set()
    raw_branching, latency, cancelled, movements = [], [], 0, 0
    while not match.over:
        if match.phase == 'choice':
            for s in (0, 1):
                if match.needs_choice(s):
                    match.submit_choice(s, R.CONTINUE)
            continue
        before = match.state.copy()
        plans = []
        for s in (0, 1):
            role = int(s != side)
            rng = random.Random(f'{seed}:{match.turn}:{role}')
            ctx = heur.Ctx(before, s)
            t0 = time.perf_counter()
            plan = heur.build_plan(ctx, 'core_rush' if role == 0 else style, rng, moves=rules.moves_per_turn)
            # A deliberately simple temporal exploration policy for this balance screen.
            # Search quality and delay efficacy are evaluated by the separate search benchmark/tests.
            if rules.tactical_delays and rng.random() < .25:
                base = heur.build_plan(ctx, 'core_rush' if role == 0 else style, rng, moves=rules.moves_per_turn-1)
                variants = R.delay_variants(before, s, base)
                if variants:
                    plan = rng.choice(variants)
            if role == 0:
                latency.append((time.perf_counter()-t0)*1000)
                raw_branching.append(R.plan_complexity(before, s)['legalPlans'])
            plans.append(plan)
        if R.DELAY in plans[side]:
            delays += 1
            actual = search.simulate(before, side, plans[side], plans[1-side])[0]
            without = search.simulate(before, side, R.movement_orders(plans[side]), plans[1-side])[0]
            effective += int(actual > without + 1e-9)
        plans_seen.add(tuple(plans[side]))
        for s in (0, 1):
            match.submit_plan(s, plans[s])
        record = match.resolve()
        movements += sum(len(R.movement_orders(plan)) for plan in plans)
        cancelled += sum(m['outcome'] in ('cancelled', 'blocked', 'void') for slot in record['slots'] for m in slot['moves'])
        states.add(match.state.key())
        if first_core is None and any(match.state.core_points()):
            first_core = record['turn']
    end = match.outcome
    return {'size': rules.size, 'slots': rules.moves_per_turn, 'delays': rules.tactical_delays, 'ownFormation': own, 'foeFormation': foe,
            'side': side, 'seed': seed, 'opponent': style, 'result': 'draw' if end.winner is None else 'win' if end.winner == side else 'loss',
            'reason': end.reason, 'turns': len(match.history), 'firstCoreTurn': first_core, 'strategosAlive': int(match.state.strategos_alive(side)),
            'delayTurns': delays, 'positiveDelayCounterfactuals': effective, 'uniquePlans': len(plans_seen), 'observedSuccessors': len(states),
            'rawBranchingMedian': statistics.median(raw_branching), 'cancelledOrders': cancelled, 'submittedMovements': movements,
            'decisionMs': statistics.fmean(latency), 'traceHash': hashlib.sha256(json.dumps(match.history, sort_keys=True).encode()).hexdigest()}


def _screen_summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    by_seed: dict[int, list[float]] = {}
    for r in records:
        by_seed.setdefault(r['seed'], []).append(stats.game_score(r))
    return {'games': len(records), 'score': statistics.fmean(stats.game_score(r) for r in records),
            'score95': stats.t_interval([statistics.fmean(v) for v in by_seed.values()]),
            'drawRate': statistics.fmean(r['result'] == 'draw' for r in records),
            'meanTurns': statistics.fmean(r['turns'] for r in records),
            'firstCoreTurn': statistics.fmean(r['firstCoreTurn'] for r in records if r['firstCoreTurn'] is not None) if any(r['firstCoreTurn'] is not None for r in records) else None,
            'strategosSurvival': statistics.fmean(r['strategosAlive'] for r in records),
            'delayTurns': sum(r['delayTurns'] for r in records), 'positiveDelayCounterfactuals': sum(r['positiveDelayCounterfactuals'] for r in records),
            'decisionMs': statistics.fmean(r['decisionMs'] for r in records),
            'cancelledOrderRate': sum(r['cancelledOrders'] for r in records)/max(1, sum(r['submittedMovements'] for r in records)),
            'reasons': dict(collections.Counter(r['reason'] for r in records))}


def expansion_screen(*, trials: int = 4, sizes: tuple[int, ...] = R.SIZES, seed: int = 20261207, max_turns: int = 40,
                     output: Path | None = None) -> dict[str, Any]:
    """Full formation-pair x board x limit x delay factorial, paired by side and seed.

    Includes explicit independent-feature contrasts against Classic/5/no-delay before
    reporting combined effects. Confidence intervals cluster ALL cells by seed.
    """
    if trials < 2 or not sizes or any(s not in R.SIZES for s in sizes):
        raise ValueError('use at least two seeds and supported board sizes')
    R.Rules(max_turns=max_turns)
    records, complexity = [], []
    started = time.perf_counter()
    # Independent effects are generated first; the rest of the full factorial follows.
    cells = list(itertools.product(R.FORMATION_NAMES[:-1], R.FORMATION_NAMES[:-1], sizes, R.MATCH_MOVE_LIMITS, (False, True)))
    cells.sort(key=lambda c: (int(c[1] != 'classic') + int(c[0] != 'classic') + int(c[3] != 5) + int(c[4]), c))
    for index, (own, foe, size, limit, delays) in enumerate(cells):
        rules = R.Rules(size=size, moves_per_turn=limit, tactical_delays=delays, max_turns=max_turns)
        state = R.State.initial(rules, [R.formation_tiles(rules, 0, own), R.formation_tiles(rules, 1, foe)])
        a, b = [R.plan_complexity(state, s) for s in (0, 1)]
        complexity.append({'size': size, 'slots': limit, 'delays': delays, 'ownFormation': own, 'foeFormation': foe,
                           'orders': [a['individualOrders'], b['individualOrders']], 'legalPlans': [str(a['legalPlans']), str(b['legalPlans'])],
                           'simultaneousPairs': str(a['legalPlans'] * b['legalPlans']), 'delayPlans': [str(a['delayPlans']), str(b['delayPlans'])]})
        for trial, side in itertools.product(range(trials), (0, 1)):
            records.append(_formation_game(rules, own, foe, side, seed+trial, ('core_rush', 'hunt', 'guard', 'contest')[trial % 4]))
        if (index+1) % 50 == 0:
            print(f'Formation screen: {index+1}/{len(cells)} cells, {len(records)} completed games', flush=True)
    # Do not inflate independent sample size by treating boards/sides/configurations as independent seeds.
    contrasts = {}
    baseline = [r for r in records if r['ownFormation'] == r['foeFormation'] == 'classic' and r['slots'] == 5 and not r['delays']]
    selectors = {**{f'formation:{key}': (key, 5, False) for key in R.FORMATION_NAMES[1:-1]},
                 **{f'slots:{limit}': ('classic', limit, False) for limit in R.MATCH_MOVE_LIMITS if limit != 5},
                 'delay:enabled': ('classic', 5, True)}
    for label, (formation, limit, delays) in selectors.items():
        subset = [r for r in records if r['ownFormation'] == formation and r['foeFormation'] == 'classic' and r['slots'] == limit and r['delays'] == delays]
        differences = [statistics.fmean(stats.game_score(r) for r in subset if r['seed'] == s) -
                       statistics.fmean(stats.game_score(r) for r in baseline if r['seed'] == s) for s in range(seed, seed+trials)]
        contrasts[label] = {'summary': _screen_summary(subset), 'pairedScoreDifference': stats.t_interval(differences),
                            'status': 'inconclusive' if trials < stats.MIN_CLUSTERS else 'screening evidence only'}
    low_material = []
    for delays in (False, True):
        pos = [-1]*18; pos[0], pos[9] = 0, 80
        state = R.State(R.Rules(tactical_delays=delays), pos, strategoi_gone=True)
        low_material.append({'delays': delays, 'state': pos, **exact_successors(state)})
    report = {'schema': 'chronos.expansion.screen.v1', 'rules': R.RULES_VERSION, 'actionSchema': R.ACTION_SCHEMA,
              'config': {'trials': trials, 'seed': seed, 'sizes': sizes, 'maxTurns': max_turns, 'policy': 'scripted core rush versus core rush/hunt/guard/contest; 25% eligible delay exploration'},
              'summary': _screen_summary(records), 'classicControl': _screen_summary(baseline), 'independentContrasts': contrasts,
              'byFormation': {f: _screen_summary([r for r in records if r['ownFormation'] == f]) for f in R.FORMATION_NAMES[:-1]},
              'bySide': {str(s): _screen_summary([r for r in records if r['side'] == s]) for s in (0, 1)},
              'formationMatchups': {f'{a}/{b}': _screen_summary([r for r in records if r['ownFormation'] == a and r['foeFormation'] == b])
                                    for a, b in itertools.product(R.FORMATION_NAMES[:-1], repeat=2)},
              'openingComplexity': complexity, 'exactLowMaterialSuccessors': low_material,
              'wallSeconds': time.perf_counter()-started, 'recordHash': hashlib.sha256(json.dumps(records, sort_keys=True).encode()).hexdigest(),
              'limits': ['Scripted policy balance screen, not optimal play or human strategic depth.',
                         'Confidence intervals cluster by seed; few seeds cannot establish balance or dominant formations.',
                         'Temporal exploration is deliberately simple; positive one-turn heuristic counterfactuals are not causal win-rate effects.',
                         'Exact submitted-plan counts include blocked/cancelled orders; successor counts are exact only for the two listed low-material fixtures.',
                         'Latency is scripted plan generation; SLAI search latency is measured separately.']}
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        archive = output.with_name(output.stem+'-records.jsonl.gz')
        with archive.open('wb') as file:
            with gzip.GzipFile(fileobj=file, mode='wb', mtime=0) as zipped:
                for record in records:
                    zipped.write((json.dumps(record, sort_keys=True)+'\n').encode())
        report['recordsFile'] = archive.name
        report['recordsSha256'] = hashlib.sha256(archive.read_bytes()).hexdigest()
        output.write_text(json.dumps(report, indent=2)+'\n', encoding='utf-8')
    return report


def expansion_search_probe(*, seed: int = 20261207, samples: int = 6, candidate_limit: int = 32) -> dict[str, Any]:
    """Fixed matrix ceilings, all board/slot/delay combinations and all predefined deployments.

    Allocation tracing is explicitly enabled for every case; these latencies must
    not be presented as uninstrumented interactive latency.
    """
    records = []
    for size, limit, delays, formation in itertools.product(R.SIZES, R.MATCH_MOVE_LIMITS, (False, True), R.FORMATION_NAMES[:-1]):
        rules = R.Rules(size=size, moves_per_turn=limit, tactical_delays=delays)
        state = R.State.initial(rules, [R.formation_tiles(rules, 0, formation), R.formation_tiles(rules, 1, 'classic')])
        heur.Ctx(state, 0)  # warm geometry identically before measuring each case
        tracing = tracemalloc.is_tracing()
        if not tracing:
            tracemalloc.start()
        tracemalloc.reset_peak()
        t0 = time.perf_counter()
        result = search.run_search(state, 0, opponent.OpponentModel('frozen'), heur.STYLES, random.Random(seed), per_style=2,
                                   samples=samples, time_limit_s=60, reorder_top=0, lookahead_turns=2, candidate_limit=candidate_limit)
        elapsed = (time.perf_counter()-t0)*1000
        peak = tracemalloc.get_traced_memory()[1]
        if not tracing:
            tracemalloc.stop()
        if result.truncated:
            raise RuntimeError('fixed-work search probe was truncated')
        selected, _ = search.choose(result, random.Random(seed), confidence=0, chosen_style=None, style_bonus=0)
        R.validate_plan(state, 0, selected.plan)
        records.append({'size': size, 'slots': limit, 'delays': delays, 'formation': formation, 'candidatePlans': len(result.candidates),
                        'opponentPlans': result.samples, 'rootSimulations': result.sims, 'evaluations': result.evaluations, 'cacheHits': result.cache_hits,
                        'instrumentedMs': elapsed, 'peakPythonBytes': peak, 'restrictedGap': result.gap, 'selectedDelay': R.DELAY in selected.plan})
    latencies = sorted(r['instrumentedMs'] for r in records)
    return {'schema': 'chronos.expansion.search-probe.v1', 'cases': len(records), 'candidateLimit': candidate_limit, 'samples': samples, 'lookaheadTurns': 2,
            'latencyMs': {'median': statistics.median(latencies), 'p95': latencies[math.ceil(.95*len(latencies))-1], 'max': max(latencies)},
            'peakPythonBytes': max(r['peakPythonBytes'] for r in records), 'records': records,
            'limits': ['All cases are opening positions; the interception unit test covers a meaningful mid-game delay.',
                       'Two-turn bounded heuristic continuations do not establish equilibrium convergence.',
                       'Python allocation tracing adds latency; native allocations and total process RSS are not included.',
                       'Restricted-matrix primal-dual gaps are not full-game exploitability.']}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline-dir', type=Path)
    parser.add_argument('--expansion', action='store_true', help='full formation/slot/delay factorial screening experiment')
    parser.add_argument('--search-probe', action='store_true', help='fixed-budget search/memory probe across all new configurations')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--trials', type=int, default=4)
    parser.add_argument('--seed', type=int, default=20261301)
    parser.add_argument('--sizes', type=int, nargs='+', default=list(R.SIZES))
    parser.add_argument('--levels', nargs='+', choices=('rookie', 'regular', 'veteran'), default=['rookie', 'regular', 'veteran'])
    parser.add_argument('--samples', type=int, default=12)
    parser.add_argument('--per-style', type=int, default=3)
    parser.add_argument('--max-turns', type=int, default=40)
    parser.add_argument('--candidate-limit', type=int, default=32)
    args = parser.parse_args(argv)
    if args.search_probe:
        report = expansion_search_probe(seed=args.seed, samples=args.samples, candidate_limit=args.candidate_limit)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2)+'\n', encoding='utf-8')
        print(json.dumps({k: report[k] for k in ('cases', 'latencyMs', 'peakPythonBytes')}, indent=2))
        return 0
    if args.expansion:
        report = expansion_screen(trials=args.trials, sizes=tuple(args.sizes), seed=args.seed, max_turns=args.max_turns, output=args.output)
        print(json.dumps({'summary': report['summary'], 'wallSeconds': report['wallSeconds']}, indent=2))
        return 0
    if args.baseline_dir is None:
        parser.error('--baseline-dir is required for the search comparison')
    report = compare(args.baseline_dir, trials=args.trials, sizes=tuple(args.sizes), levels=tuple(args.levels), seed=args.seed,
                     samples=args.samples, per_style=args.per_style, max_turns=args.max_turns, candidate_limit=args.candidate_limit)
    report['classicEquivalence'] = classic_equivalence(args.baseline_dir)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2)+'\n', encoding='utf-8')
    print(json.dumps({k: report[k] for k in ('summary', 'scoreDifference', 'pairedScoreDifference95', 'cpuSeconds')}, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
