"""Headless batches using the live Match, SlaiBrain and SLAI external learner.

Run outside the interactive server. No training algorithm or alternate rules live here.
Each decision has a seed derived from (batch seed, game, turn, seat); the game store is
also the resume journal. A resumed learner credits only decisions made after restart.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import statistics
import time
import tracemalloc
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ..tools import slai
from . import rules as R
from .brain import BrainConfig, ModelBook, SlaiBrain
from .bridge import SlaiBridge
from .knowledge import TacticStore, load_library
from .learner import ChronosLearner, schema_fingerprint
from .match import Match
from .npc import Npc
from .store import Store


@dataclass(frozen=True)
class BatchConfig:
    games: int = 24
    seed: int = 20261206
    sizes: tuple[int, ...] = (9, 11, 13)
    opponents: tuple[str, ...] = ('rookie', 'regular', 'veteran', 'self')
    mode: str = 'evaluate'
    samples: int = 12
    per_style: int = 3
    think_ms: int = 1000
    max_turns: int = 40
    curriculum: bool = False
    memory_policy: bool = False
    namespace: str = 'default'
    checkpoint_version: str | None = None

    def validate(self) -> None:
        if self.games < 1 or self.mode not in ('off', 'evaluate', 'train'):
            raise ValueError('games must be positive; mode is off, evaluate or train')
        if not self.sizes or any(s not in R.SIZES for s in self.sizes):
            raise ValueError('board sizes must be 9, 11 or 13')
        if not self.opponents or any(o not in ('rookie', 'regular', 'veteran', 'self') for o in self.opponents):
            raise ValueError('opponents are rookie, regular, veteran or self')
        if self.samples < 1 or self.per_style < 1 or self.think_ms < 1:
            raise ValueError('search budgets must be positive')
        R.Rules(max_turns=self.max_turns)


def decision_seed(seed: int, game: int, turn: int, side: int) -> int:
    raw = f'{seed}:{game}:{turn}:{side}'.encode()
    return int.from_bytes(hashlib.sha256(raw).digest()[:8], 'big')


def score_interval(wins: int, draws: int, games: int) -> list[float]:
    """Approximate Wilson interval for score (draw = half a point), not a strength guarantee."""
    if not games:
        return [0.0, 1.0]
    p, z = (wins + draws * .5) / games, 1.96
    denom = 1 + z*z/games
    centre = (p + z*z/(2*games)) / denom
    half = z * math.sqrt(p*(1-p)/games + z*z/(4*games*games)) / denom
    return [max(0.0, centre-half), min(1.0, centre+half)]


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(records)
    wins = sum(r['result'] == 'win' for r in records)
    draws = sum(r['result'] == 'draw' for r in records)
    lat = sorted(v for r in records for v in r['decisionMs'])
    sims = sum(r['simulations'] for r in records)
    search_ms = sum(r['searchMs'] for r in records)
    return {'games': n, 'wins': wins, 'losses': n-wins-draws, 'draws': draws,
            'score': (wins + .5*draws)/n if n else 0.0, 'score95': score_interval(wins, draws, n),
            'coreAdvantage': statistics.mean(r['coreAdvantage'] for r in records) if n else 0.0,
            'strategosSurvival': statistics.mean(r['strategosAlive'] for r in records) if n else 0.0,
            'illegalPlans': sum(r.get('illegalPlans', 0) for r in records), 'decisions': len(lat),
            'decisionMeanMs': statistics.mean(lat) if lat else 0.0, 'decisionP95Ms': lat[max(0, math.ceil(.95*len(lat))-1)] if lat else 0.0,
            'simulations': sims, 'simulationsPerSecond': sims/(search_ms/1000) if search_ms else 0.0,
            'agentUsage': {stage: sum(r['agentUsage'].get(stage, 0) for r in records)
                           for stage in sorted({s for r in records for s in r['agentUsage']})}}


def run_batch(config: BatchConfig, directory: Path, *, brain: SlaiBrain | None = None) -> dict[str, Any]:
    config.validate()
    slai.activate(slai.find_slai_root())
    directory.mkdir(parents=True, exist_ok=True)
    manifest = {'config': asdict(config), 'rules': R.RULES_VERSION, 'learningFingerprint': schema_fingerprint()}
    run_id = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()[:16]
    store = Store(directory / config.mode)
    owns_brain = brain is None
    if brain is None:
        bridge = SlaiBridge(enabled=())
        learner = ChronosLearner(config.mode, None if config.memory_policy or config.mode == 'off' else directory / 'policy', seed=config.seed)
        if config.mode != 'off' and not learner.active():
            store.close()
            bridge.close()
            raise RuntimeError(learner.error or 'the actual SLAI learning service is unavailable')
        if config.checkpoint_version:
            restored = learner.restore(config.checkpoint_version)
            if restored.get('status') != 'ok':
                store.close()
                bridge.close()
                raise RuntimeError(f'checkpoint selection failed: {restored}')
        brain = SlaiBrain(bridge, learner, TacticStore(directory / config.mode / 'knowledge.sqlite3', load_library(Path(__file__).parent / 'data/tactics.json')),
                          ModelBook(store.load_model, store.save_model),
                          BrainConfig(think_ms=config.think_ms, samples=config.samples, per_style=config.per_style), seed=config.seed)
    records: list[dict[str, Any]] = []
    initial_hash = brain.learner.status().get('head', {}).get('parameterHash')
    cpu_start = time.process_time()
    wall_start = time.perf_counter()
    already_tracing = tracemalloc.is_tracing()
    if not already_tracing:
        tracemalloc.start()
    try:
        # Game pairs share board, seed and opponent, with the SLAI starting side reversed.
        for game in range(config.games):
            pair = game // 2
            side = game % 2
            size = config.sizes[(pair // len(config.opponents)) % len(config.sizes)]
            opponent = config.opponents[min(len(config.opponents)-1, pair*len(config.opponents)//max(1, math.ceil(config.games/2)))] if config.curriculum else config.opponents[pair % len(config.opponents)]
            match_id = f'batch-{run_id}-{game}'
            old = store.load_match(match_id)
            if old is not None and old.over:
                saved = next((d['batchResult'] for d in old.decisions if 'batchResult' in d), None)
                if saved is not None:
                    records.append(saved)
                    continue
            seats = [{'kind': 'slai'}, {'kind': 'slai'}]
            if opponent != 'self':
                seats[1-side] = {'kind': 'npc', 'level': opponent}
            match = old or Match(match_id, 'npc-slai', R.Rules(size=size, max_turns=config.max_turns), seats, seed=config.seed+pair)
            npc = Npc(opponent if opponent != 'self' else 'veteran', config.seed+pair)
            lat, simulations, search_ms, stages, truncated_searches = [], 0, 0.0, {}, 0
            while not match.over:
                if match.phase == 'choice':
                    for seat in (0, 1):
                        if match.needs_choice(seat):
                            match.submit_choice(seat, R.CONTINUE)
                    store.save_match(match)
                    continue
                plans = []
                for seat in (0, 1):
                    seed = decision_seed(config.seed, pair, match.turn, seat)
                    if match.kind(seat) == 'slai':
                        brain.rng.seed(seed)
                        plan, why = brain.decide_plan(match, seat)
                        lat.append(why['ms'])
                        simulations += why['search']['simulations']
                        search_ms += why['ms']
                        truncated_searches += int(why['search']['truncated'])
                        for stage, how in why['stages'].items():
                            key = f'{stage}:{"real" if how.startswith("real") else "fallback" if how.startswith(("lite", "unavailable", "prior")) else "off"}'
                            stages[key] = stages.get(key, 0) + 1
                    else:
                        npc.rng.seed(seed)
                        plan = npc.plan(match.state, seat)
                    R.validate_plan(match.state, seat, plan)
                    plans.append(plan)
                for seat in (0, 1):
                    match.submit_plan(seat, plans[seat])
                record = match.resolve()
                brain.observe(match, record)
                store.save_match(match)
            # Save the finished match before rewarding; durable learner claims prevent a second reward
            # if a process stops between policy update, checkpoint and this batch's result write.
            store.save_match(match)
            learning = brain.finish(match)
            points = match.state.core_points()
            result = {'game': game, 'id': match_id, 'side': side, 'size': size, 'opponent': opponent,
                      'result': 'draw' if match.outcome.winner is None else 'win' if match.outcome.winner == side else 'loss',
                      'reason': match.outcome.reason, 'turns': len(match.history), 'coreAdvantage': points[side]-points[1-side],
                      'strategosAlive': int(match.state.strategos_alive(side)), 'decisionMs': lat,
                      'simulations': simulations, 'searchMs': search_ms, 'agentUsage': stages, 'learning': learning,
                      'illegalPlans': 0, 'resumedPartialEpisode': old is not None, 'truncatedSearches': truncated_searches}
            match.decisions.append({'batchResult': result})
            store.save_match(match)
            records.append(result)
        brain.learner.flush()
        final_hash = brain.learner.status().get('head', {}).get('parameterHash')
        if config.mode == 'evaluate' and final_hash != initial_hash:
            raise RuntimeError('frozen evaluation changed policy parameters')
        report = {**manifest, 'runId': run_id, 'summary': summarize(records), 'records': records,
                  'policyBefore': initial_hash, 'policyAfter': final_hash, 'learning': brain.learner.status(),
                  'cpuSeconds': time.process_time()-cpu_start, 'wallSeconds': time.perf_counter()-wall_start,
                  'pythonPeakBytes': tracemalloc.get_traced_memory()[1],
                  'opponentModels': {k: m.view() for k, m in brain.book.models.items()},
                  'limits': ['Finite sampled opponent plans do not prove a forced win.',
                             'Self-play results measure mechanics and training, not strength against held-out opponents.',
                             'Python allocation tracing adds overhead; latency comparisons need identical instrumentation.']}
        if config.mode == 'train' and not config.memory_policy and owns_brain:
            restored = ChronosLearner('evaluate', directory / 'policy', seed=config.seed)
            try:
                report['checkpointValidated'] = restored.active() and restored.status()['head']['parameterHash'] == final_hash
                if not report['checkpointValidated']:
                    raise RuntimeError(f'checkpoint validation failed: {restored.error}')
            finally:
                restored.close()
        output = directory / f'{config.mode}-{run_id}.json'
        output.write_text(json.dumps(report, indent=2, default=str)+'\n', encoding='utf-8')
        return report
    finally:
        if not already_tracing:
            tracemalloc.stop()
        if owns_brain:
            brain.learner.close()
            if brain.tactics.repo is not None:
                brain.tactics.repo.close()
            brain.bridge.close()
        store.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', type=Path, required=True, help='isolated simulation output and policy directory')
    parser.add_argument('--mode', choices=('off', 'evaluate', 'train'), default='evaluate')
    parser.add_argument('--games', type=int, default=24)
    parser.add_argument('--seed', type=int, default=20261206)
    parser.add_argument('--sizes', type=int, nargs='+', default=list(R.SIZES))
    parser.add_argument('--opponents', nargs='+', choices=('rookie', 'regular', 'veteran', 'self'), default=['rookie', 'regular', 'veteran', 'self'])
    parser.add_argument('--samples', type=int, default=12)
    parser.add_argument('--per-style', type=int, default=3)
    parser.add_argument('--think-ms', type=int, default=1000)
    parser.add_argument('--max-turns', type=int, default=40)
    parser.add_argument('--curriculum', action='store_true')
    parser.add_argument('--memory-policy', action='store_true', help='explicitly disable durable checkpoints for a mechanics experiment')
    parser.add_argument('--namespace', default='default', help='separates held-out evaluation runs from training and prior seeds')
    parser.add_argument('--checkpoint-version', help='explicit verified SLAI checkpoint to evaluate or continue training')
    parser.add_argument('--reference-report', type=Path, help='matched frozen evaluation to compare against')
    args = vars(parser.parse_args(argv))
    directory = args.pop('data_dir')
    reference = args.pop('reference_report')
    args['sizes'], args['opponents'] = tuple(args['sizes']), tuple(args['opponents'])
    try:
        report = run_batch(BatchConfig(**args), directory)
        if reference:
            baseline = json.loads(reference.read_text(encoding='utf-8'))
            report['comparison'] = compare_evaluations(baseline, report)
            (directory / f'{args["mode"]}-{report["runId"]}.json').write_text(json.dumps(report, indent=2, default=str)+'\n', encoding='utf-8')
    except (ValueError, RuntimeError) as exc:
        parser.exit(1, str(exc)+'\n')
    print(json.dumps({'runId': report['runId'], **report['summary']}, indent=2))
    return 0


def compare_evaluations(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    """Flag clear degradation only between matched frozen experiments; never promote on training wins."""
    keys = ('games', 'seed', 'sizes', 'opponents', 'samples', 'per_style', 'think_ms', 'max_turns', 'curriculum')
    if baseline.get('rules') != candidate.get('rules') or any(
        json.dumps(baseline['config'].get(k)) != json.dumps(candidate['config'].get(k)) for k in keys
    ) or any(r['config']['mode'] != 'evaluate' for r in (baseline, candidate)):
        raise ValueError('comparison requires matched frozen evaluations under the same rules')
    old, new = baseline['summary'], candidate['summary']
    return {'status': 'degradation' if new['score95'][1] < old['score95'][0] else
            'gain' if new['score95'][0] > old['score95'][1] else 'inconclusive',
            'scoreDifference': new['score']-old['score'], 'automaticPromotion': False,
            'rollback': 'Use ChronosLearner.restore(version, checkpoint=True) in train mode to record an explicit verified rollback.'}


if __name__ == '__main__':
    raise SystemExit(main())
