# Chronos rules v2 and SLAI decision improvements

## Source revisions and scope

- Chronos maintained branch: `main`, commit `6830a1926130b5f27378d7afceee486b67da05921d2e1b9165236755c1ee18e6`.
- SLAI maintained release: `SLAI-v.2.5`, commit `4293132566181edb752987d7255c28f0599c701f`.
- The branch heads were checked again before publication and were unchanged.
- Direct Git transport was unavailable. All 98 Chronos files were retrieved through GitHub and checked against their Git SHA-256 blob hashes. SLAI source was
  matched to the pinned Git tree; unrelated missing assets and uninitialized application/model submodules were not represented as Chronos defects.
- Changes are published on review branches. Neither maintained branch was merged or overwritten.

SLAI's existing external dispatcher dropped `schema_fingerprint` from configuration and from its reuse digest. The companion fix is
[SLAI PR 126](https://github.com/The-Outsider-97/SLAI/pull/126), targeting `SLAI-v.2.5`; its final commit is `630ac87322ddd10b7d8c6ac02c507cf788f5337c`.
Apply that fix with this Chronos branch. Chronos explicitly disables learning, with an actionable error, if the dispatcher does not bind the fingerprint.

## Implemented

| Area | Final behavior and files |
| --- | --- |
| Strategos | `rules.py` gives it a separate eight-direction, one-tile reach table. Scout and Warden geometry is retained. Server validation, search, NPCs and threats share this authority. `src/client/logic.ts` mirrors the geometry for both 2D and 3D via `board-model.ts`. |
| Alternative victory | `maximum_core_points` matches surviving values to available core multipliers. Current material plus its largest value is the special case. `check_end` applies first-lead victory only after existing higher-priority endings. Ties continue; entered Sudden Death keeps its full-turn settlement. |
| Live/simulation parity | `finish_turn_outcome` is shared by `match.py` and `search.py`. Search now settles turn limits and existing Sudden Death; last-slot mutual continuation checks the resulting position even when no moves remain. |
| Records and UI | Boards, resolved slots and turn records carry scoring potential and alternative-condition state. Stable reason: `insufficient_scoring_potential`; outcome details include bounds and points. The UI explains activation without implementing a second victory engine. |
| Compatibility | `chronos.rules.v2` saves, `chronos.learning.v2` features/checkpoints, and `chronos.opponent.v2` models. Old completed games remain replayable; old active games return `rules_version` and require restart. Legacy replay does not apply current reachability to historical moves. |
| Search | Feasible-style coverage before noisy variants; full-length adversarial samples; immediate scoring/Strategos-strike candidates; low-material first-slot alternatives; complete opponent enumeration when its whole legal space is at most 64 plans with at most two pieces. Exact terminal resolution remains authoritative. |
| Selection and execution | Sampled terminal wins precede style/exploration preferences; sampled preventable terminal losses are excluded when a sampled-safe alternative exists. Lower-tail value contributes to mixed selection. Exposed Strategos escapes move earlier. Mandatory movement is preserved even if distinct destinations cannot be found. |
| Efficiency | Profiled scoring multipliers are cached per board. Simulation-pair and final-position caches are bounded to 4,096 entries each per search. Repeated observations and retried policy decisions do not create duplicate learning signals. |
| Learning | Both scoring bounds and first-lead state extend the policy from 24 to 27 features. Discount-correct potential shaping terminates at zero; terminal rewards remain exactly win +1, loss -1, draw 0. Existing executed-action credit guards are reused. Failed feedback aborts an incoherent episode. |
| Durable reward claims | Existing shared SQLite infrastructure claims an episode before its update. Claims survive ledger eviction and interruption. An interrupted update may be lost, but its terminal reward is never retried. This is at-most-once credit, not an atomic transaction spanning SQLite and policy checkpoints. |
| Opponent model | Confidence depends on effective evidence and pre-update Brier skill. Surprising behavior discounts stale counts faster. Repeated public openings are bounded, persisted, and validated before use. Human/NPC-level/SLAI profiles remain separate; Off stops new opponent-learning writes. |
| Headless workflow | `training.py` reuses Match, SlaiBrain, ChronosLearner and SLAI checkpoints for NPC batches, two-seat self-play, side/size/seed balancing, a staged curriculum, frozen evaluation, resume, checkpoint selection and explicit rollback. Completed batch games are not replayed for reward. Interrupted episodes credit only new decisions. |
| Evaluation workflow | `benchmarks.py` loads unchanged reference AI code with current rules for both variants. Matched frozen-report comparison flags degradation/gain/inconclusive results without automatic promotion. Expensive experiments stay outside the interactive turn path. |

No new external dependencies or model family were introduced. Existing Planning, Collaborative, Evaluation, Observability, governed knowledge and external-learning
interfaces are retained. The companion SLAI change is one configuration-allowlist entry plus a regression test.

## Playing-strength evidence

The final fixed-size experiment used seed base **731240**, **48 trials**, three board sizes, all three current NPC levels, both starting sides, **12 opponent plans**
and **3 candidates per style**, with no search truncation. It played **864 games per variant (1,728 total)**. Reference and updated AI used the same updated rules
and NPC implementation, frozen uniform opponent models, and no learned-policy or optional-agent advantage. Variant execution order was seeded and interleaved.

| Metric | Baseline search | Updated search |
| --- | ---: | ---: |
| Wins / losses / draws | 757 / 103 / 4 | 799 / 63 / 2 |
| Score, draw = half | 87.85% | 92.59% |
| Mean final core advantage | 3.186 | 3.303 |
| Strategos survival | 98.15% | 99.31% |
| Illegal plans | 0 | 0 |
| Mean decision latency | 26.28 ms | 25.84 ms |
| P95 decision latency | 36.88 ms | 34.65 ms |
| Simulations | 1,504,584 | 1,449,257 |
| Simulations/second | 10,555 | 10,654 |

The score gain was **4.745 percentage points**, with a **95% paired cluster-bootstrap interval of +2.431 to +7.002 points**. Bootstrap clusters keep all boards,
opponent levels, sides and variants for each seed together; 5,000 deterministic resamples are used. Rookie score remained 100%; Regular rose from 95.14% to
99.48%, and Veteran from 68.40% to 78.30%.

This supports a gain against these NPCs under these settings. It does not establish human playing strength, robustness to every unseen strategy, trained-policy
improvement or a general equilibrium guarantee. Matrix columns are approximate outside explicitly enumerated small endgames. A sampled zero-loss plan is not a
proof of safety against an unrepresented plan.

Development selection is disclosed in `benchmark-development-history.json`: the first revision scored 95/108 wins against 98/108 for the reference and was not
accepted as an improvement. Better full-turn opponent coverage and tactical candidates raised it to 100/108; a separate 216-game-per-variant check scored
202 versus 194 wins. The final 864-game-per-variant experiment then used fresh seeds and a fixed size, with no subsequent search tuning.

`benchmark-final.json` contains configuration, reference file hashes, grouped metrics and uncertainty estimates. Its companion `benchmark-final-records.json.gz`
contains every game result, seed, side, board, decision latency and simulation count. The archive hash is in the JSON summary.

## Learning and integration evidence

The explicit memory-only experiment in `learning-validation.json` ran **24 games**, including self-play, with three board sizes and all NPC levels. It recorded
**219 decisions**, **30 seat episodes**, **7 optimizer updates**, changed the parameter hash from `c279cbb94c656c2a` to `829476da54df2e15`, and generated no illegal
plans. It saved and restored **zero checkpoints**, as requested by `--memory-policy`. Its 20 wins and 4 losses mix NPC and self-play results and are not a strength
claim. Peak traced Python allocations were **6,937,832 bytes**; CPU time was **18.109 seconds**, wall time **20.623 seconds**. These are not total process RSS or
native-library memory measurements, and tracing adds latency.

Observed opponent Brier values after that experiment were 0.8636 (Rookie), 0.8407 (Regular), 0.7854 (Veteran), and 0.4487 (SLAI). These use heuristic style labels,
not ground-truth intent. The uniform seven-style Brier reference is approximately 0.8571. Forecast confidence remains low for weakly predicted opponents; these
results do not prove a broad opponent-model accuracy gain.

`agent-integration.json` records actual initialization of all four optional agents, a legal decision using real Planning and governed knowledge, and a real
Collaborative risk response. Separate explicitly synthetic contract checks exercised Evaluation and Observability. Evaluation answered successfully; Observability
answered with `status=degraded`, no pipeline errors, and a reported system incident. This is not reported as healthy integration. Timeout, breaker and fallback
behavior are covered by focused tests. UTF-8 console mode was needed to avoid the installed environment's cp1252 logging errors.

## Verification results and limits

Environment: Python 3.12.10, NumPy 2.4.4, Node 24.19.0, installed TypeScript compiler 6.0.3. The project lock specifies TypeScript 5.9.3.

| Check | Observed result |
| --- | --- |
| Focused rules, match, search, opponent, agents, governed knowledge, storage, learning-mechanics and schema-routing checks | **103 passed**; includes 15 revised-rule tests and all 512 surviving-material subsets. Some test groups overlap the counts below. |
| Shared external-learning regression plus schema-routing test | **23 passed**. |
| Dedicated 3D model suite | **19 passed**, in 109.087 seconds. |
| Client logic/camera tests compiled by the actual TypeScript compiler and run with Node | **23 passed**, including all 1,113 size/kind/tile geometry cases and 83 v2 replay turns; legacy replay also passed. |
| `npm run typecheck` | Passed using installed TypeScript 6.0.3 through its genuine command-line API; locked 5.9.3 could not be installed. |
| `npm run build` | Passed through the established shared build script; generated client JavaScript and build record included. |
| `npm ci --prefer-offline --no-audit --no-fund` | Failed: package registry DNS unavailable. |
| `npm test` | Could not run its `tsx` command because that dependency was unavailable. The same test sources passed via compiler plus Node as described above; this is not claimed as a passing `npm test`. |
| Chronos full unittest command | A complete run executed **125 tests**, with **2 failures and 3 errors**. Four failing/erroring learning paths depend on filesystem checkpoints denied by WinError 5; HTTP class setup was denied loopback sockets by WinError 10013, so that class's tests did not execute. |
| Later full Chronos repeats | Did not yield another complete result: one was interrupted; the diagnostic repeat ended during SGEO model validation without a unittest summary. They are not passing runs. Final focused checks passed after the later changes. |
| Full SLAI unittest discovery | Attempted and interrupted after stalling in Reader/JobEngine; no full regression pass or final failure count is claimed. |
| `python -m applications.chronos --check`, with `PYTHONUTF8=1` | **0 blocking problems, 0 warnings** after the client rebuild. This startup check does not exercise filesystem checkpoint restore or HTTP game execution. |

The four checkpoint-dependent full-run problems were `test_evaluate_mode_never_changes_the_policy`, `test_the_action_mask_is_obeyed`,
`test_the_real_learner_trains_checkpoints_and_restores`, and `test_games_run_through_every_stage_and_learn`. In-memory counterparts verify policy freezing,
legal masks/choices, updates, terminal credit and duplicate protection. Durable checkpoint save/restore, incompatible-checkpoint rejection and rollback remain
unverified in this environment. No shared path-security checks were weakened to make those tests pass.

Original test expectations were changed only where the new rules require it: the obsolete low-material non-terminal assertion, one hidden-plan fixture's
two-tile Strategos move, and the opponent-confidence assertion that previously depended only on observation volume.

## Reproduce

From a normal SLAI environment with the companion schema fix and this Chronos branch:

```powershell
python -m unittest discover -s applications/chronos/tests -t .
python -m unittest tests.learning.test_external_learning tests.learning.test_external_schema_routing

# In applications/chronos:
npm ci
npm run typecheck
npm test
npm run build

# From SLAI; use an unchanged checkout/copy of the pinned Chronos commit as the reference:
python -m applications.chronos.benchmarks --baseline-dir applications/chronos_baseline --output tmp/chronos-confirmation.json --seed 731240 --trials 48 --samples 12 --per-style 3

python -m applications.chronos.training --data-dir tmp/chronos-training --mode train --games 48 --curriculum
python -m applications.chronos.training --data-dir tmp/chronos-training --mode evaluate --games 48 --seed 811791 --namespace heldout
```

When inspecting archived records:

```python
import gzip, json
with gzip.open('applications/chronos/docs/benchmark-final-records.json.gz', 'rt') as stream:
    games = json.load(stream)
assert len(games['baseline']) == len(games['updated']) == 864
```

## Remaining release gates

1. Apply the SLAI schema-binding fix and rerun HTTP and durable-checkpoint tests on an unrestricted local development environment.
2. Run the exact locked npm toolchain and `npm test`; retain a current generated build.
3. Investigate Observability's degraded system report and complete broader SLAI regression independently of this small dispatcher change.
4. Evaluate durable trained checkpoints against frozen compatible policies, additional adversarial opponents and humans. Automatic checkpoint promotion is not implemented.
5. Add broader tactical-sequence learning or replay sampling only after held-out measurements show value. No new replay/training algorithm was added speculatively.

The implementation and measured search gain are delivered for review. Production readiness and durable learned-policy strength are not claimed.
