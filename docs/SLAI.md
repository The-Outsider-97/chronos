# Chronos on SLAI

This page says what the SLAI player does, which SLAI services it uses, how it learns, and how it tells you what really ran. It mirrors how GangUP integrates
SLAI (an external learner, a governed knowledge repository, guarded agents, honest stage reporting) and reuses `applications/tools` for everything that is not
about the game.

## Supported modes

| Mode | Player 1 | Player 2 | What it is for |
| --- | --- | --- | --- |
| **Player v. SLAI** | you or SLAI (your choice) | the other | The real thing: SLAI reads you, searches and learns from the result. |
| **NPC v. SLAI** | SLAI or the NPC (your choice) | the other | Watch SLAI against a scripted opponent (Rookie, Regular, Veteran): step one turn, or play to the end. Good for seeing it adapt, and for training. |
| **Player v. NPC** | you or the NPC | the other | A game against a scripted opponent, without SLAI. |
| **SLAI v. SLAI** | SLAI | SLAI | Independent deployment and simultaneous self-play. |

## What the SLAI player does on a turn

The decision is one pipeline (`brain.py`). A turn is a simultaneous-move game, so there is no "best reply" to a plan that has not been written yet. The pipeline
therefore reads the position, the opponent's habits and its own learned policy, and plays a mix.

1. **Situation.** Facts and tags about the public board (points, exposure of each Strategos, who holds the centre, how open the opening is ...). Plans are never part of it.
2. **Knowledge.** Tactics whose conditions hold are retrieved from SLAI's **governed knowledge repository** (`assurance.KnowledgeRepository`, searched with the
   `ScopedLexicalRetriever`). Each tactic biases some styles of play. Sixteen validated tactics ship in `data/tactics.json`; seeding is idempotent, edited
   tactics get a new revision and removed ones are archived, never deleted.
3. **Planning.** SLAI's **Planning Agent** decomposes every style (core rush, core hold, hunt, guard, contest, trade, probe) as an HTN (`planning_types.Task`) whose
   preconditions are facts about the position. A style with no feasible decomposition is masked out.
4. **Opponent model.** Every revealed plan is read as a style and counted, with older turns fading. A plan that none of the styles explains is read as `probe`; that
   means "unexplained", not an intent ([CLASSIFIER_CALIBRATION.md](CLASSIFIER_CALIBRATION.md)). A saved model that fails validation (negative or non-finite counts, impossible
   rates, malformed openings) is never used: it is moved aside with the reason and a fresh model starts. The model is kept per *kind* of opponent (a person, each NPC
   level) and per rule configuration (moves per turn, delays: the stored key ends in the rules fingerprint) in the database, so it carries over between games. Its confidence rises when its forecasts come true.
5. **Search.** Candidate plans in every feasible style are resolved by the *real rules engine* against plans sampled from the opponent model, forming a matrix
   game. Each plan is scored by its expected value and by the security level of an approximate equilibrium mix (fictitious play). The weight λ of the equilibrium
   part falls as the model proves itself: unknown opponents get safe, unpredictable play; read opponents get exploited. The search is time-boxed (Settings →
   thinking time). The search is a *restricted* game: the candidates are evaluated against a finite set of opponent plans (one deterministic plan per style for
   coverage, the rest sampled from the model, or every legal plan when there are few), so its "safe value", "win" and "lose" figures are about those plans and the panel
   labels them so, together with an upper bound and the gap between it and the mix found. Every candidate belongs to a style the Planning stage allows, including the
   emergency tactics, which are relabelled (with a note) rather than slipped in.
6. **Learner.** SLAI's **external learner** (`src.agents.learning.external_dispatch`) chooses the style to commit to, on top of the search's value of each style
   and the tactics' bias. Its output is a bounded *residual*, so it refines the search and can never silently replace it.
7. **Guardrails.** The learner's choice may not be worse than the best plan found by more than `override_margin`; if it is, the best style plays and the answer says
   it overrode the learner. A plan that risks the Strategos gets a second opinion from SLAI's **Collaborative Agent** (`assess_risk`), bounded by a domain floor:
   the agent may veto a plan, never force one.
8. **Mixed play.** The plan is drawn from `(1 − λ) · softmax(value) + λ · equilibrium mix`, so a read opponent cannot simply predict it.
9. **After the turn.** The opponent's plan, now public, is classified and added to the model; the explanation of the decision is stored with the turn.

SLAI's **Evaluation Agent** (a periodic health forecast) and **Observability Agent** (batched latency and event telemetry) run in the background and never sit in
the path of a decision.

### Secrecy

* The server generates SLAI's plan only after yours is in, from the public board; the plan and its reasoning are stored only once the turn has been played.
* The brain is handed the match object but never reads the pending plans (a test spies on them).
* Advice (the "Ask SLAI for advice" button) uses the same pipeline for *your* seat with the learner switched off: nothing is learned from it, and it opens no learning episode.
* The secret continue/stop choice is held on the server and revealed only when both are in.

## How it learns

Learning is SLAI's own service, not a copy: a residual-softmax policy trained by REINFORCE, a transition store and hashed atomic checkpoints. Chronos owns only what is
specific to the game (`learner.py`):

* **What the policy sees.** 43 features of the public position and of the opponent model (`FEATURES`). The opponent's *plan* is never a feature.
* **What it chooses.** One style of play, restricted by an action mask (the HTN-feasible styles).
* **Reward.** The result (+1 win, −1 loss, 0 draw) plus a small *potential-based* shaping term from the side's own position (so shaping cannot change which policy is best).
* **Identity.** A fingerprint of the feature and style definitions is part of the checkpoint. Weights are never loaded under a schema that means something else.
* **Which games teach it.** Each decision is stamped with the *behaviour version* of the policy that made it (a hash of its parameters and temperature). A game is used
  for the gradient only if every one of its decisions was made by the policy that is current when the update runs; a game that overlapped an update is *stale*: it still
  informs the baseline but gives no gradient, and the counts of stale and unversioned games are reported. Decisions without a version are never credited.
* **Durability.** Every finished game is one idempotent line in `episodes.jsonl` (a game is paid once, even after a restart); checkpoints are restored on start.

Modes (Settings, or the *Learning* box in the SLAI panel):

| Mode | Behaviour |
| --- | --- |
| **Off** | Nothing is recorded; the prior's best style decides. |
| **Evaluate** | Greedy answers from the restored checkpoint. The policy is frozen. Games are scored and kept. |
| **Train** | Sampled answers. Finished games update the policy after `learning_min_episodes` games, and it is checkpointed. |

A game you abandon (starting another one) is closed for learning, not counted. The panel shows policy id, training step, games finished, decisions recorded,
optimiser steps, whether parameters have actually changed, and checkpoints saved and restored, as separate facts: an acknowledgment is not an optimiser step.

## Randomness, saves and telemetry

* **Reproducible play.** Every random choice of a scripted opponent or of SLAI's search is seeded from where it is made (seed, turn, side, purpose), never from how many
  choices came before it, so a game saved and restored continues exactly as an uninterrupted one would. Games saved before this carry the older stream and keep it.
* **Damaged saves.** A saved game is validated completely before it is rebuilt (exactly eighteen pieces, each on a distinct tile of the board, a consistent phase and
  outcome, and so on). One that fails is moved to a quarantine table with its reason, the next restorable game is restored, and the player is told; nothing is deleted.
* **Health is not telemetry.** The fallback rate behind the health forecast counts decisions that used a fallback, over a sliding window of 60, whether or not telemetry was
  delivered. The telemetry queue is bounded (256); when it overflows the oldest records are dropped and counted.

## Telling you what really ran

Every decision carries a *stages* list, and the SLAI panel shows it:

* **real**: the real SLAI agent or service answered (`knowledge: real (governed repository)`, `learner: real (train)`, `search: real (756 simulations, 28 opponent plans)`).
* **lite**: the documented plain-Python fallback ran instead, and why (`planning: lite (StageUnavailable: planning: unavailable)`).
* **off** / **not needed**: skipped by setting or by the situation (the risk opinion is only asked for when the Strategos is at risk).

Every call into an agent is guarded: time-boxed, one at a time per agent, behind a circuit breaker that opens after repeated failures and closes after a cool-down.
An agent that cannot load (for instance the Planning and Evaluation agents without PyTorch) is reported with its real error, and its stage falls back; it is never
shown as working. `python -m applications.chronos --check` lists the same facts before you start.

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

## Not verified in this build

* SLAI's **Planning** and **Evaluation** agents import PyTorch. The machine this was developed on does not have it, so the planning stage and the forecast were tested
  only against stand-ins with the same interface (`tests/support.py`: `FakePlanner`, `FakeRisk`). Everything that loads without PyTorch (the external learner, the
  governed knowledge repository, the Collaborative and Observability agents, the HTTP server and the web client) was run for real. On your machine `--check` and the
  SLAI panel say which stages are real.
* The Windows desktop run (launching from the folder with SLAI's own virtual environment, and a Tauri window if you add one) was not exercised here.

## Formations, budgets and temporal actions

The seven style actions are unchanged. The conditioned 43-feature schema includes the movement budget, delay eligibility, observed delay rate and both revealed formations. `chronos.learning.v3` fingerprints bind the feature/action and formation definitions; old models are kept separate. Opponent-model keys and evaluation caches bind the complete rule configuration. Batch experiment identities include movement limits, delays, formations and custom slots.

Blind formation selection receives no private match commitment. Search considers validated temporal candidates, including interceptions made possible when a crossed tile is vacated in an earlier slot. Delay candidates must improve their movement-only parent to remain eligible. The opponent model observes only revealed plans and learns delay and slot-kind frequencies.

`slai.lookahead_turns` enables a bounded simultaneous heuristic continuation (default 2). The solver retains its restricted matrix and mixed strategy; no MCTS, CMAB, PSRO, double-oracle or whole-game equilibrium guarantee is claimed. [Implementation, exact complexity and actual experiments](STRATEGIC_EXPANSION.md) document these boundaries.

Headless batches accept `--moves-per-turn 3|4|5|6`, `--tactical-delays`, `--max-delays 0|1`, `--formations` (named, custom or adaptive), and `--custom-slots` (nine portable slot indices). Self-play now uses the explicit `slai-slai` mode, including persistence validation. Example from the SLAI root:

```powershell
python -m applications.chronos.training --data-dir chronos-experiments --mode train --memory-policy --games 24 --moves-per-turn 6 --tactical-delays --formations classic central_concentration distributed_defence flank_reinforcement strategos_protection --opponents rookie regular veteran self
```

`--memory-policy` is an explicit in-memory mechanics experiment: it does not establish durable checkpoint restoration or held-out learned-policy improvement. For durable training, omit it and verify SLAI's checkpoint readiness first.
