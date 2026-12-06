# Chronos on SLAI

This page says what the SLAI player does, which SLAI services it uses, how it learns, and how it tells you what really ran. It mirrors how GangUP integrates
SLAI (an external learner, a governed knowledge repository, guarded agents, honest stage reporting) and reuses `applications/tools` for everything that is not
about the game.

## Three ways to play

| Mode | Player 1 | Player 2 | What it is for |
| --- | --- | --- | --- |
| **Player v. SLAI** | you or SLAI (your choice) | the other | The real thing: SLAI reads you, searches and learns from the result. |
| **NPC v. SLAI** | SLAI or the NPC (your choice) | the other | Watch SLAI against a scripted opponent (Rookie, Regular, Veteran): step one turn, or play to the end. Good for seeing it adapt, and for training. |
| **Player v. NPC** | you or the NPC | the other | A game against a scripted opponent, without SLAI. |

## What the SLAI player does on a turn

The decision is one pipeline (`brain.py`). A turn is a simultaneous-move game, so there is no "best reply" to a plan that has not been written yet. The pipeline
therefore reads the position, the opponent's habits and its own learned policy, and plays a mix.

1. **Situation.** Facts and tags about the public board (points, exposure of each Strategos, who holds the centre, how open the opening is ...). Plans are never part of it.
2. **Knowledge.** Tactics whose conditions hold are retrieved from SLAI's **governed knowledge repository** (`assurance.KnowledgeRepository`, searched with the
   `ScopedLexicalRetriever`). Each tactic biases some styles of play. Seventeen validated tactics ship in `data/tactics.json`; seeding is idempotent, edited
   tactics get a new revision and removed ones are archived, never deleted.
3. **Planning.** SLAI's **Planning Agent** decomposes every style (core rush, core hold, hunt, guard, contest, trade, probe) as an HTN (`planning_types.Task`) whose
   preconditions are facts about the position. A style with no feasible decomposition is masked out.
4. **Opponent model.** Every revealed plan is read as a style and counted, with older turns fading. The model is kept per *kind* of opponent (a person, each NPC
   level) in the database, so it carries over between games. Its confidence rises when its forecasts come true.
5. **Search.** Candidate plans in every feasible style are resolved by the *real rules engine* against plans sampled from the opponent model, forming a matrix
   game. Each plan is scored by its expected value and by the security level of an approximate equilibrium mix (fictitious play). The weight λ of the equilibrium
   part falls as the model proves itself: unknown opponents get safe, unpredictable play; read opponents get exploited. The search is time-boxed (Settings →
   thinking time).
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

* **What the policy sees.** 27 features of the public position and opponent model (`FEATURES`), including both scoring-potential bounds and the first-lead condition.
  The opponent's *plan* is never a feature.
* **What it chooses.** One style of play, restricted by an action mask (the HTN-feasible styles).
* **Reward.** The result (+1 win, −1 loss, 0 draw) plus a small *potential-based* shaping term from the side's own position (so shaping cannot change which policy is best).
* **Identity.** `chronos.learning.v2` binds rule version, feature order and style definitions into the checkpoint fingerprint and directory. SLAI must forward that
  fingerprint; a dispatcher that drops it makes learning unavailable, with an explicit reason. Opponent data separately binds its schema and rule version.
* **Durability.** Successful finished games append one record to `episodes.jsonl`. A synchronous SQLite receipt claims a game before its policy update, preventing
  duplicate rewards even beyond the in-memory ledger window. A crash between claim and update leaves an explicit interrupted receipt: that episode is not paid again.
  This favours at-most-once credit; an interrupted update may be lost. Filesystem checkpoints still use SLAI's atomic, hash-verified checkpoint manager.

Modes (Settings, or the *Learning* box in the SLAI panel):

| Mode | Behaviour |
| --- | --- |
| **Off** | No new policy or opponent-learning records. The prior's best style and the search choose play. Existing compatible knowledge may be read. |
| **Evaluate** | Greedy answers from the restored checkpoint. The policy is frozen. Games are scored and kept. |
| **Train** | Sampled answers. Finished games update the policy after `learning_min_episodes` games, and it is checkpointed. |

A game you abandon (starting another one) is closed for learning, not counted. The panel shows policy id, training step, games finished, decisions recorded,
optimiser steps, whether parameters have actually changed, and checkpoints saved and restored, as separate facts: an acknowledgment is not an optimiser step.

Shaping uses `gamma * Phi(next) - Phi(current)` and sets terminal potential to zero for wins, losses and draws. Discounted shaping therefore telescopes to a
state-dependent constant instead of rewarding favourable-looking terminal losses. Repeated requests for one turn reuse its policy answer and do not duplicate
feedback. Executed style overrides continue to be marked through SLAI's existing off-policy credit guard.

## Search and adaptation refinements

Search first covers all feasible styles, then adds variants, immediate scoring/Strategos-strike candidates and low-material first-slot alternatives. Opponent
coverage includes deterministic full-length plans as well as model samples. When an opponent's entire legal plan space has at most 64 entries and at most two
pieces, it is enumerated completely. Otherwise predictions remain sampled, and a sampled win is not a proof of a forced win.

The choice retains mixed strategies, with a lower-tail value component. Plans that win in every tested column take priority; plans with sampled terminal losses
are excluded when an alternative has none. Bounded pair and resulting-position caches preserve exact rule resolution and avoid repeated work. Turn limits,
Sudden Death and resumed mutual choices use the same authoritative settlement as live matches.

Opponent confidence combines effective observation support with pre-update Brier skill relative to a uniform forecast. Surprising observations discount stale
counts faster. Repeated public opening plans are bounded to 64 positions, validated before sampling, and never dominate the distribution. A human, each NPC
level and SLAI keep separate profiles. Off mode stops model writes; repeated observation of an already-read record does not count it twice.

## Reproducible headless experiments

`training.py` is an orchestrator of the existing match, brain and external-learning service. It supports self-play, each NPC level, board-size and side balancing,
per-decision seeds, a staged opponent curriculum, isolated evaluation records, explicit checkpoint selection and resuming saved games. After interruption only new
decisions receive credit; live learner transitions are not reconstructed from the replay. Completed matches and durable receipts prevent duplicate terminal pay.
Already completed batch games are reused and report original measured decision times; resume timing is not a fresh latency benchmark.

Evaluate mode asserts the parameter hash stayed fixed. Training verifies a fresh frozen learner can restore its final checkpoint before reporting checkpoint
validation. `--reference-report` compares only matched frozen configurations and flags clear degradation, gain or an inconclusive result without automatic
promotion. Explicit rollback is available through `ChronosLearner.restore(version, checkpoint=True)` in train mode; it uses SLAI's verified restore and checkpoint
operations and refuses live episodes. Checkpoint selection/rollback still require verification on a machine that permits filesystem checkpoint operations.

`benchmarks.py` compares frozen old/new search under the **same current rules and NPCs**, with balanced sides, fixed work budgets, independent seeds and a paired
cluster bootstrap interval. Optional agents and learned-policy strength are separate experiments. Parameter changes and successful games establish functioning
training mechanics; only held-out comparisons can establish a playing-strength gain. See [IMPLEMENTATION.md](IMPLEMENTATION.md) for measured evidence and limits.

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
