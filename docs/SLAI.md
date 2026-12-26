# Chronos on SLAI

This page says what the SLAI player does, which SLAI services it uses, how it learns, and how it tells you what really ran. It uses
SLAI's external learner, its governed knowledge repository and its agents behind guards and the Governance gate, reports honestly what ran, and reuses `applications/tools` for everything that is not
about the game.

## Supported modes

| Mode | Player 1 | Player 2 | What it is for |
| --- | --- | --- | --- |
| **Player v. SLAI** | you or SLAI (your choice) | the other | The real thing: SLAI searches, mixes its play and remembers how you play. |
| **NPC v. SLAI** | SLAI or the NPC (your choice) | the other | Watch SLAI against a scripted opponent (Rookie, Regular, Veteran): step one turn, or play to the end. |
| **Player v. NPC** | you or the NPC | the other | A game against a scripted opponent, without SLAI. |
| **SLAI v. SLAI** | SLAI | SLAI | Independent deployment and simultaneous self-play. |

## What the SLAI player does on a turn

A turn is a simultaneous-move game: there is no "best reply" to a plan that has not been written yet. What makes this player SLAI and not another scripted opponent is that SLAI's agents play it
together. The search lays the possibilities out and resolves them by the real rules; what the opponent will do, what the next turns are for, whom to believe, which risks to take and how fast to change
one's mind is decided by the agents. One decision (`brain.py`), in order:

| | Who | What it decides |
| --- | --- | --- |
| 1 | **Prediction Agent** (`foresight.py`) | What the opponent will do next. Its revealed plans, in this game and in earlier ones, are read as styles; the agent makes up to four forecasts of the next one: the recent intention (a hidden Markov model), what usually follows what (a hidden Markov model with the opponent's own transitions), what it did in the same situation, and from twenty turns on its long habit. They are blended by how well each has done against *this* opponent. |
| 2 | **Evaluation Agent** | How far that forecast is relied on: it scores the past forecasts independently against an even guess, and the cautious side of its interval becomes the *trust*, 0 to 1. |
| 3 | **Search** (`search.py`) | Candidate plans in every style and for every campaign, each resolved against opponent plans drawn from the forecast. Then the forecast is acted on: the best plans are changed move by move into **counter-plans** against what is expected, and the other side is searched for the **reply** that punishes them, so that a counter-plan which works only if the forecast is right is seen for what it is. |
| 4 | **Planning Agent** (`campaign.py`) | The campaign: storm the core, break their hold, advance under guard, hunt the Strategos, win the exchanges. Each is a sequence of steps with a fact it needs and a fact it brings about, held by the agent as a task network. It passes over campaigns that cannot be carried through and takes the most successful of the others: the search's view of its next move, and how it has turned out against this opponent before. A campaign lasts until it is done, impossible, or without progress for three turns. |
| 5 | **Learning** (`learner.py`) | The style SLAI's external learner would commit to, from its policy, the search's value of every style and the tactics that fit (SLAI's governed knowledge repository). |
| 6 | **Collaborative Agent** | Which plans risk the Strategos too much (its limit follows how often the Strategos has really fallen against this opponent), and which adviser leads the turn, from their real track records. |
| 7 | **The council** (`council.py`, `deliberation.py`) | Search, prediction, planning and learning each propose odds over the candidates. The plan is drawn from the weighted sum. |
| 8 | **Adaptive Agent**, after the turn | Every proposal is played out by the real rules against the plan the opponent *really* played, so every adviser is judged every turn. Better advice earns a larger share against this opponent. The agent sets how fast shares move, how long old evidence counts and how evenly the voices are kept, from whether the weighing has paid. |

**Observability Agent**: batched latency and event telemetry in the background; it never sits in the path of a decision.

The first shares are prediction 40 (up to 80 with full trust), search 25, planning 25 and learning 10, brought to a sum of one; the lead's is multiplied by 1.5. Nobody falls below a quarter of the first share. The
Prediction Agent also forecasts the opponent's **deployment** from its earlier ones, and SLAI then prefers the army and formation that measured best against it.

**What the agents are given.** Chronos hands every agent all it needs with each call and restores its state first (track records, success rates, tuning). So two games never mix, a game is repeatable, and
the agents' own bookkeeping cannot drift: the Collaborative Agent's risk model, for one, would count everything it lets pass as safe. What was learned about an opponent is kept in Chronos's own database, in
the opponent model (`council`). The Planning Agent is told to rank by success rate; its default route picks a ranker by measured speed, and that ranker answers one half for everything. Nothing is written into SLAI's
folders except Governance's own records.

**The position's value** is seven public facts (core points, being one step from winning, material, the centre, average distance to it, safety of the Strategoi, points within reach). Their weights were fitted to the
results of 1,600 played games (`data/evaluation.json`, `tuning.py`). The search is a *restricted* game: its "safe value", "win" and "lose" figures are about the sampled plans, and the panel labels them so.

**History.** Up to version 3.5 the Planning, Collaborative and Prediction Agents ran every turn without deciding anything: a mask equal to a lookup table, a veto that changed no game, a forecast nobody used.
Version 3.6 removed them for that reason. That was the wrong conclusion: what was missing was not a reason to have them but a job. Since 3.7 each has one.

### Settings of the player

In `configs/config.yaml`, section `slai`. The defaults are the measured ones; the last column restores how SLAI played up to version 3.5.

| Setting | Default | What it does | 3.5 |
| --- | --- | --- | --- |
| `council` | true | The agents decide together as above; `false`: the search's equilibrium mix alone, as in version 3.6 | false |
| `balance` | 1.0 | Without the council: share of the equilibrium mix in the final choice; −1 lets it follow the opponent model's confidence | −1 |
| `lookahead_turns` | 1 | 2 adds one guessed turn to every simulation | 2 |
| `evaluation` | learned | `learned` (`data/evaluation.json`) or `hand` | hand |
| `deployment` | strongest | `strongest` (`data/deployments.json`) or `estimated` | estimated |
| `promotion_required` | true | A policy starts with the larger share (25) only after `training promote` | false |

### Secrecy

* Forecasts are made from revealed turns only, and are scored after the plan they were about has been revealed. A decision leaves nothing behind until its turn has been played: forecast, campaign, lead and shares wait in
  memory with the plan, and are shown when it is.
* The server generates SLAI's plan only after yours is in, from the public board; the plan and its reasoning are stored only once the turn has been played.
* The brain is handed the match object but never reads the pending plans (a test spies on them).
* What SLAI thinks is shown when it is history. Its army and formation appear in the panel (`/api/slai`) once the first turn has been resolved, its reasoning about a turn once that turn is over; a turn
  that pauses for the secret choice is not over. In a multiplayer room this holds for the host as well.
* SLAI learns from what has been revealed only. When both Strategoi fall in the middle of a turn, the part of your plan that has not been played is not read.
* Advice (the "Ask SLAI for advice" button) uses the same pipeline for *your* seat without the learner: nothing is learned from it, it opens no learning episode, and nobody else sees it.
* The secret continue/stop choice is held on the server and revealed only when both are in.

## How it learns

Learning is SLAI's own service, not a copy: a residual-softmax policy trained by REINFORCE, a transition store and hashed atomic checkpoints. Chronos owns only what is
specific to the game (`learner.py`):

* **What the policy sees.** 51 features of the public position and of the opponent model (`FEATURES`). The opponent's *plan* is never a feature.
* **What it chooses.** One of the seven styles of play.
* **Reward.** The result (+1 win, −1 loss, 0 draw) plus a small *potential-based* shaping term from the side's own position (so shaping cannot change which policy is best).
* **Identity.** A fingerprint of the feature and style definitions is part of the checkpoint. Weights are never loaded under a schema that means something else. Version 3.6 changed it (`chronos.learning.v6`): the learned evaluation gives the prior another meaning. Older checkpoints stay on disk and are not loaded.
* **Which games teach it.** Each decision is stamped with the *behaviour version* of the policy that made it (a hash of its parameters and temperature). A game is used
  for the gradient only if every one of its decisions was made by the policy that is current when the update runs; a game that overlapped an update is *stale*: it still
  informs the baseline but gives no gradient, and the counts of stale and unversioned games are reported. Decisions without a version are never credited.
* **Plans that were not played.** If SLAI's answer in a multiplayer room comes too late, the learner is told which style was really played, and is not paid for its own.
* **Durability.** Every finished game is one idempotent line in `episodes.jsonl` (a game is paid once, even after a restart); checkpoints are restored on start. If the real
  path of the data folder is too long for Windows, they are kept in `%USERPROFILE%\.slai\chronos` (`checkpoints.py`). A save that fails is shown in the panel until one succeeds.

Modes (Settings, or the *Learning* box in the SLAI panel):

| Mode | Behaviour |
| --- | --- |
| **Off** | Nothing is recorded, about the opponent either: no forecasts, no track records. |
| **Evaluate** | Greedy answers from the restored checkpoint. The policy is frozen. Games are scored and kept. |
| **Train** (default) | Sampled answers. Finished games update the policy after `learning_min_episodes` games, and it is checkpointed. |

A game you abandon (starting another one) is closed for learning, not counted. The panel shows policy id, training step, games finished, decisions recorded,
optimiser steps, whether parameters have actually changed, and checkpoints saved and restored, as separate facts: an acknowledgment is not an optimiser step.

### How a policy gets a larger say

The policy is one of the council's advisers. It starts with a small share, which grows or shrinks with what its advice turns out to be worth, like everybody's. A trained policy is not a better policy because it was
trained: after 4,000 training games the style policy of version 3.5 scored 0.478 and 0.526 against the untrained one. So the larger first share waits until `python -m applications.chronos.training promote` has shown on
every tested board, on new seeds, that the player is stronger with it. The record (`promotion.json`) names the exact policy; one more training step and it has to be tested again. [EVALUATION.md](EVALUATION.md) has the procedure.

## Governance

Every call into an agent, and the use of the learner and of the knowledge repository, runs inside SLAI's task scope and asks SLAI's Governance gate (`bridge.Governed`), at most every five seconds
per service because each authorisation is recorded durably. When someone activates an emergency stop, or a severe violation is established, the agents, the learner and the repository are refused within
those seconds. The game goes on with plain stand-ins, the panel says so, and the learner does not learn from that game. The gate is installed when the first agent is built, by SLAI's own `AgentFactory`; one factory
builds them all, and `--check` imports the agents without building any.

In SLAI's *observe* mode (the default) the gate records and blocks only severe violations. The agents are registered: SLAI registers the
capabilities of every agent its factory knows when Governance starts. The gate still logs that it *would* block each of them, the learner and the repository, because it cannot establish what the request is about:

* without a signing key (`SLAI_GOVERNANCE_MASTER_KEY_FILE`, made and kept by the owner; SLAI's README says how) nobody has a verifiable identity (`GOV-ID-01`);
* a request that contains text is not provably free of personal data, so it counts as unclassified (`GOV-CLS-02`), which no capability allows (`GOV-CAP-13`). A key alone does not change this (measured);
* training needs a tenant and a registered data set (`GOV-GATE-LRN-01`).

So in *enforce* mode all of them are refused and the player goes on with plain stand-ins (measured). Leave the gate on *observe* to play against the real agents. Enforce mode would need a key, a person's signed statement about
what kind of data the requests hold, and a registered data set. Chronos does not dress its requests up as harmless to get past the gate.

## Randomness, saves and telemetry

* **Reproducible play.** Every random choice of a scripted opponent or of SLAI's search is seeded from where it is made (seed, turn, side, purpose), never from how many
  choices came before it, so a game saved and restored continues exactly as an uninterrupted one would. Games saved before this carry the older stream and keep it.
* **Damaged saves.** A saved game is validated completely before it is rebuilt (exactly eighteen pieces, each on a distinct tile of the board, a consistent phase and
  outcome, and so on). One that fails is moved to a quarantine table with its reason, the next restorable game is restored, and the player is told; nothing is deleted.
* **Health is not telemetry.** The fallback rate counts decisions that used a fallback, over a sliding window of 60, whether or not telemetry was
  delivered. The telemetry queue is bounded (256); when it overflows the oldest records are dropped and counted.

## Telling you what really ran

Every decision carries a *stages* list, and the SLAI panel shows it:

* **real**: the real SLAI service answered (`knowledge: real (governed repository)`, `prediction: real (3 forecasts)`, `search: real (960 simulations, 28 opponent plans)`).
* **lite**: the documented plain-Python fallback ran instead, and why (`prediction: lite (counting styles; blocked by Governance (GOV-EMG-15))`).
* **off**: skipped by a setting or refused, with the reason.

Every call into an agent is guarded: time-boxed, one at a time per agent, behind a circuit breaker that opens after repeated failures and closes after a cool-down.
An agent that cannot load is reported with its real error and never shown as working. `python -m applications.chronos --check` lists the same facts before you start.

## Reuse of `applications/tools`

| Concern | From `tools` |
| --- | --- |
| Server, routing, access token, marker header, errors, CSP | `server`, `errors` (`LocalServer`, `Router`, `ServerOptions`, `Identity`, `AppError` family) |
| Storage and preferences | `storage` (`Database`, `Migration`, `Prefs`/`Pref`, `default_data_dir`) |
| Configuration | `config` (`load_section`, `Field`) |
| Agents | `agents` (`AgentHub`, `AgentSpec`) |
| Start-up checks | `startup` (`Finding`, `check_*`) |
| Desktop / launch | `desktop` (`announce_error`, ready line) |
| Web client | `build-static.mjs`, `slai-ui.css`, the TS `createClient`, `dom`, `ui`, `theme`, `icons`, the shared start-up screen |

## Formations, budgets and temporal actions

The seven style actions are unchanged. The features include the movement budget, delay eligibility, observed delay rate and both revealed formations; fingerprints bind the feature, action and formation definitions, and old models are kept separate. Opponent-model keys and evaluation caches bind the complete rule configuration. Batch experiment identities include movement limits, delays, formations and custom slots.

Blind formation selection receives no private match commitment. Search considers validated temporal candidates, including interceptions made possible when a crossed tile is vacated in an earlier slot. Delay candidates must improve their movement-only parent to remain eligible. The opponent model observes only revealed plans and learns delay and slot-kind frequencies.

`slai.lookahead_turns` enables a bounded simultaneous heuristic continuation (default 1: the second turn was measured and weakens play). The solver retains its restricted matrix and mixed strategy; no MCTS, CMAB, PSRO, full double-oracle or whole-game equilibrium guarantee is claimed. [Implementation, exact complexity and actual experiments](STRATEGIC_EXPANSION.md) document these boundaries.

Headless batches accept `--moves-per-turn 3|4|5|6`, `--tactical-delays`, `--max-delays 0|1`, `--formations` (named, custom or adaptive), and `--custom-slots` (nine portable slot indices). Self-play now uses the explicit `slai-slai` mode, including persistence validation. Example from the SLAI root:

```powershell
python -m applications.chronos.training --data-dir chronos-experiments --mode train --memory-policy --games 24 --moves-per-turn 6 --tactical-delays --formations classic central_concentration distributed_defence flank_reinforcement strategos_protection --opponents rookie regular veteran self
```

`--memory-policy` is an explicit in-memory mechanics experiment: it does not establish durable checkpoint restoration or held-out learned-policy improvement. For durable training, omit it and verify SLAI's checkpoint readiness first.

## Armies and formations

The SLAI player chooses its army and predefined formation blind (`SlaiBrain.select_deployment`), from deployments that were measured against each other with the player itself
(`data/deployments.json`, below). Its own results against the same kind of opponent and rules are added to that measurement, which weighs as twenty games: an opponent that keeps beating the strongest
deployment meets the next best after about five games. Among equally strong deployments the pick is random.

With `deployment: estimated`, or on a board the file does not name, the older bandit chooses over every legal army and formation (30 without Cavalry, 90 with it): a one-turn heuristic, discounted away
from the Classic army, plus results. That heuristic is almost flat across armies and says next to nothing. The scripted army screen of 3.2 ([`army-screen.json`](army-screen.json)) had already shown that more Scouts score more.

Armies are keyed `"scouts/cavalry"` in the opponent model (`chronos.opponent.v6`; version 5 is still read, and its council record starts empty); the learner sees both armies' Cavalry shares, the board's capacity and whether the option is on. The search always adds, for every style, a variant that spends
one slot on the side's best-placed Cavalry (the exact simulation then judges it), and no evaluation counts a Cavalry as scoring. Measured cost: [CAVALRY_AND_BOARDS.md](CAVALRY_AND_BOARDS.md#evidence).

## What was measured

### Version 3.7: the council

Everything here ran with the real agents. The opponent is version 3.6, which is this player with `council: false`; matched pairs (one seed, both seats), 95 % intervals over pairs, seeds nothing was chosen on (11,000,000 and
12,000,000 and up), a C copy of the turn simulation. The learner was off, so its voice is not part of these numbers. Every opponent was a computer player.

| Board | Pairs | Score against 3.6, both start Classic |
| --- | --- | --- |
| 9 × 9 | 100 | 0.705 [0.642, 0.768] |
| 13 × 13 | 100 | 0.680 [0.611, 0.749] |
| 11 × 11 † | 50 | 0.735 [0.667, 0.803] |
| 15 × 15 † | 50 | 0.660 [0.579, 0.741] |

When both also choose their army on 13 × 13 †, the score is 0.567 [0.475, 0.658] over 60 pairs: the armies decide most of those games. † Measured one small change earlier (what a campaign may put forward); head to head, the two versions could not be told
apart (0.485 and 0.487, 100 pairs each).

**It learns its opponent.** Thirty series of six games on 9 × 9, everything remembered from game to game. Against version 3.6 the forecast named the style really played in 58 % of the turns of the first game and in
about 70 % of those of the fifth and sixth (an even guess: 14 %); its error fell from 0.76 to about 0.6 of an even guess, the Evaluation Agent's trust rose from 0.10 to 0.48, and the share of the Prediction Agent
from 48 % to 81 %. Score over the series: 0.744 [0.686, 0.803]; version 3.6 against itself 0.497. The Veteran is harder to read (about 36 % right) and was beaten anyway: 0.944, version 3.6: 0.894, a difference of 0.050 [−0.018, 0.118].

**What each agent is worth.** The player with one agent left out against the complete one, single games, about 97 pairs over 9 × 9 and 13 × 13. Below 0.5: the agent helps.

| Left out | Score | |
| --- | --- | --- |
| Prediction | 0.413 [0.345, 0.481] | clearly weaker without it |
| Collaborative | 0.469 [0.435, 0.503] | probably helps |
| Evaluation | 0.487 [0.453, 0.521] | not decided |
| Planning | 0.518 [0.459, 0.577] | not decided |
| Adaptive | 0.500 | the same results: in one game its tuning moves too little to change them |

In the series of six games none of the three that depend on memory (Prediction, Evaluation, Adaptive) could be told from zero on its own. These numbers say what an agent adds to the results so far. They are not the reason it is there.

**Shares.** Louder agents won: 40/25/25/10 (prediction, search, planning, learning) scored 0.555 [0.511, 0.599] on 9 × 9 against 25/45/20/10, and 0.510 on 13 × 13.

**Time.** median and 95th percentile of a decision on a two-core server: 0.22 and 0.33 s on 9 × 9, 0.24 and 0.32 s on 11 × 11, 0.27 and 0.36 s on 13 × 13, 0.39 and 0.51 s on 15 × 15, about twice version 3.6. The agents take some 20 milliseconds of it; the counter-plans take the rest. Loading them took 8 seconds there.

### Version 3.6

Version 3.6 against version 3.5, both complete, each running its own code on its own copy of the match; matched pairs (one seed, both seats), 95 % intervals over pairs, seeds that nothing was fitted or chosen on
(9,000,000 and up). The runs used a C copy of the turn simulation that gave bit-identical plans, values and whole searches to this Python code in every comparison made (77 searches, 4,100 simulations, 57,400 plans).

| Board | Pairs | Both start Classic | Each chooses its deployment |
| --- | --- | --- | --- |
| 9 × 9 | 200 | 0.770 [0.731, 0.809] | 0.876 [0.846, 0.906] |
| 11 × 11 | 100 | 0.782 [0.727, 0.838] | 0.970 [0.943, 0.997] |
| 13 × 13 | 200 | 0.811 [0.772, 0.850] | 0.938 [0.912, 0.963] |
| 15 × 15 | 100 | 0.730 [0.670, 0.790] | 0.955 [0.924, 0.986] |
| 13 × 13 with Cavalry | 80 | | 0.981 [0.960, 1.000] |
| 15 × 15 with Cavalry | 60 | | 0.992 [0.975, 1.000] |

With other settings, both Classic, 9 × 9 and 13 × 13 mixed, 120 pairs each: 3 moves 0.700 [0.643, 0.757], 4 moves 0.765 [0.708, 0.821], 6 moves 0.835 [0.790, 0.881], delays 0.787 [0.730, 0.845]. SLAI's Evaluation Agent
recomputed the 9 × 9 and 13 × 13 comparisons from the raw pairs and confirmed them.

Against scripted opponents that both versions met, 150 pairs per cell: the Veteran 0.69 → 0.88 (9 × 9) and 0.74 → 0.94 (13 × 13), and 0.98 and 1.00 when SLAI chooses its deployment; the Regular and an opponent that switches its whole aim every three turns
(`trials.Switcher`) were already beaten nearly always.

What each change is worth: the finished player against itself with that one change taken back, both Classic, 200 pairs. Below 0.5 means the change helps.

| Taken back | 9 × 9 | 13 × 13 |
| --- | --- | --- |
| The learned evaluation | 0.464 [0.418, 0.509] | 0.414 [0.372, 0.455] |
| The balanced mix alone | 0.435 [0.399, 0.471] | 0.352 [0.306, 0.399] |
| No guessed second turn | 0.522 [0.475, 0.570] | 0.403 [0.358, 0.447] |
| Both seats see the board from their own side | 0.441 [0.395, 0.487] | 0.394 [0.350, 0.437] |

On 9 × 9 the evaluation and the guessed second turn make no difference that 200 pairs can show. Leaving the second turn out also about halves the time a decision takes.
More opponent plans per search (56 and 112 instead of 28) showed no gain in a shorter run, so the search stayed as it was.

**The deployments** (`data/deployments.json`): 5,340 screening games over every legal army and formation, then 10,160 games between the best of each board. 7 Scouts in Strategos Protection on 9 × 9, 7 in Distributed Defence on 11 × 11, 6 in Flank Reinforcement on 13 × 13 and
15 × 15; with Cavalry, 7 Scouts and both Cavalry. SLAI with these scored 0.88 on 9 × 9 and 0.995 or more on the larger boards against itself starting Classic: the choice of army and formation decides more than anything SLAI does afterwards. [BALANCE.md](BALANCE.md) looks at what that says about the game.

**Speed** on a two-core server with the real agents, median and 95th percentile of a decision: 0.10 and 0.16 s on 9 × 9, 0.11 and 0.16 s on 11 × 11, 0.15 and 0.21 s on 13 × 13, 0.20 and 0.28 s on 15 × 15.

## Adapting and control

**Adapting.** `OpponentModel` keeps a CUSUM statistic of how surprising the opponent's styles are, and a calibration exponent fitted online. After a detected change 35 % of the old evidence is kept. The thresholds were
chosen on synthetic opponents, not on people. Measured against an opponent that changes its whole aim every three turns, the detector fired in none of 80 games and adapting won nothing: the balanced mix is what holds up against such an opponent.

**Control.** `BudgetGovernor` is an integral controller that lowers the search effort when decisions come close to the time box (floor 25 %, anti-windup, warm start across games); with `app.seed` set it is off, for repeatable play. Without the
guessed second turn a search takes a fraction of the time box and the governor has nothing to do on a normal computer. Its study ([`governor-study.json`](governor-study.json)) was made with version 3.2, under a time box tight enough to bite.

**Repeatable play.** The same seed gives the same game on the same version of Python. Python 3.12 adds decimals more precisely than 3.11, and that alone can change a move.

## Not verified

* Strength against people. Every opponent was a computer player.
* Windows, and SLAI's Governance in *enforce* mode beyond the refusals described above.
