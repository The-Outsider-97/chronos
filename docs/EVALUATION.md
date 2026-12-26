# Evaluating Chronos honestly

This page is the protocol for three questions: **what is each part of the SLAI player worth**, **does a trained policy play better than none** (F19), and **does the
whole release work from a clean checkout** (F20). The results for version 3.6 are in [SLAI.md](SLAI.md#what-was-measured).

## What is each part worth: `ablate`

```powershell
python -m applications.chronos.training ablate --sizes 9 13 --pairs 100 --data-dir tmp/ablation
```

The player as configured, with the real SLAI agents, meets the same player with one thing changed: no council, one agent left out, the hand-set evaluation, the share of the mix that follows the opponent model, one more guessed
turn, no opponent model, the estimated deployment, or everything as it was in version 3.5. Both are complete players with memories of their own. A score below ½ means
that what was changed is worth having. Search effort is fixed and no clock is used, so the numbers do not depend on the computer; 100 pairs on two boards take about half an hour per change.

Fix the seeds, the number of pairs and the smallest difference you care about before you look, and use seeds that nothing was fitted on (the default starts at 9,000,000;
below that, 7,000,000 to 8,999,999 were used to fit and choose what ships).

## What a game result is, statistically

Games in a batch come in **pairs**: games 2k and 2k+1 share board, seed and opponent and differ only in which side SLAI takes. Games are therefore not independent trials. All
intervals in a report are Student-t intervals over **pair scores** (win 1, draw ½, loss 0; mean of the pair), not over games. A comparison uses the **paired difference per
matched pair**. With fewer than 8 matched pairs nothing is classified as a gain or a degradation. The interval is a standard small-sample interval; its empirical coverage
on Chronos games has not been measured. (`applications/chronos/stats.py`.)

## Is the learned policy stronger? (F19)

The short way, which also decides whether the policy counts in the application:

```powershell
python -m applications.chronos.training --data-dir tmp/exp --mode train --games 400 --seed 1001
python -m applications.chronos.training promote --policy tmp/exp/policy --pairs 200
```

`promote` gives the trained policy its larger share in the council (without the council: `--balance 0.6 --style-bonus 0.07`) and plays it against the
same player without one, on a copy, with seeds it was not trained on. It is promoted only if the lower end of the 95 % interval is above ½ **on every board**, testing left
the policy unchanged, and SLAI's Evaluation Agent, recomputing the comparison from the raw pairs, confirms it. The answer is written to `promotion.json` beside the policy
and holds for exactly the policy with that parameter hash: one more training step, and it has to be tested again. Without a promotion the policy keeps its small first share. A training batch itself runs without the council, so that its result says something about the policy.

The long way compares two frozen batches game by game:

Two things must be true before the answer means anything: the games are **held out** (never used for training) and the two policies are compared on **identical** games.

1. **Train** into a data directory, with its own seeds:

   ```powershell
   python -m applications.chronos.training --data-dir tmp/exp --mode train --games 200 --seed 1001 --namespace train
   ```

2. **Plan the held-out sample size before looking at any result.** Run a small *pilot* of the paired evaluation below (say 16 games each) and read the standard deviation of the paired
   differences from its report (`comparison.pairedDifference.sd`). Then choose the smallest score difference you would care about and compute the pairs needed:

   ```powershell
   python -m applications.chronos.stats --sd 0.45 --margin 0.10        # prints pairs and games
   ```

   `0.45` is only an example. Use the pilot's number, and write down the sample size, the margin and the seeds before running the real evaluation. Do not extend the sample
   after seeing the result.

3. **Evaluate both policies frozen, on the same held-out games.** Use seeds that training did not use, the same sizes, opponents, search budget and the same `--namespace`
   family. The unlearned baseline is a fresh policy kept in memory; the candidate restores the trained checkpoint:

   ```powershell
   python -m applications.chronos.training --data-dir tmp/exp --mode evaluate --games 200 --seed 90210 --namespace base  --memory-policy
   python -m applications.chronos.training --data-dir tmp/exp --mode evaluate --games 200 --seed 90210 --namespace cand  --reference-report tmp/exp/evaluate-<baseRunId>.json
   ```

   (Each run writes `evaluate-<runId>.json` into the data directory and prints its `runId`; pass the baseline's file to `--reference-report`. Use `--checkpoint-version` to pin an
   exact checkpoint.)
   The comparison is refused unless the two reports are verified, state-bound evaluations of the same code, settings, rules, opponents and game seeds, and unless both policies
   stayed frozen. Opponent models are frozen by default in evaluation (`--opponent-adaptation frozen`); `session` lets them adapt in memory only and says so in the report.

4. **Read the result as it is.** `status` is `gain`, `degradation` or `inconclusive`, with the reason and the paired interval. `automaticPromotion` is always false: a gain is
   evidence to read, not an instruction to ship the checkpoint.

5. **Ablations that make the answer interpretable** (each its own matched evaluation against the same baseline): the same trained policy with `--opponent-adaptation session`; a
   policy trained for fewer games. A batch with a learner uses a balance of 0.6 unless `--balance` says otherwise; one with the learner `off` is the player of the application.

Side balance is built in (every pair plays both sides). Board size and opponent level are fixed by the configuration; run each size and level as its own matched family if a
result per setting is needed, because a mixed batch averages over them.

## Does the release work from a clean checkout? (F20)

A release is verified by running everything, on a machine that has what the application needs, and keeping the output. From the SLAI folder, inside SLAI's virtual environment:

```powershell
python -m applications.chronos --check
python -m unittest discover -s tests/learning -p "test_*.py"
python -m unittest discover -s applications/chronos/tests -t .
cd applications/chronos ; npm ci ; npm run typecheck ; npm test ; npm run build
```

Record the exact commit, the Python and Node versions, and the full output. The commands are expected to finish; split the Python suites by file if a runner has a time limit.
Failures caused by the environment (a data directory the account cannot write, a loopback port that is blocked, a missing optional package such as PyTorch) are to be
reported as environmental, with the evidence, and are different from failures of the product. `--check` reports the durable learning path and the schema binding
separately for that reason.

Not covered by any command above and therefore not verified by it: a real browser session and WebGL rendering. The agents load without PyTorch; SLAI's own safety modules, which
watch the door of an internet match, need it.

## Strategic expansion experiments

The current batch schema is `chronos.batch.v5`; movement limits, delay settings, formation inputs, the evaluation weights, the balance and the measured deployments participate in experiment identity. Reports of earlier schemas are not compared with new ones. [Strategic Expansion](STRATEGIC_EXPANSION.md) lists the executed factorial screen, controlled pinned-reference comparison and allocation probe. Archived earlier JSON results retain their original scope and are not measurements of the new features.
