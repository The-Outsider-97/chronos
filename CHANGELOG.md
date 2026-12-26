# Changelog

## 3.7.2 — Lock in plan stays in reach

- On a player's phone or tablet, **Lock in plan** is now fixed to the bottom of the screen during a hosted match, with how far the plan is beside it. No more scrolling down to send a turn. The same bar says that you are locked in, and offers the secret choice when it is due. Clear, Insert Delay and Resign stay in the plan card; on a wide screen nothing changes.
- On those screens messages appear at the top, so that they do not cover your own pieces.

## 3.7.1 — What SLAI learns is saved on Windows

- **Fixed: the style policy could not be saved with Python from the Microsoft Store.** That Python keeps `%LOCALAPPDATA%` in a package folder with a very long real path. With the names SLAI's checkpoint store adds, the paths went over the 260 characters Windows allows, so every save failed (`WinError 206`) and the policy started from nothing at each start. Chronos now measures the path beforehand and, only when it is too long, keeps the policy's checkpoints in `%USERPROFILE%\.slai\chronos`. Everything else stays where it was: games, settings, and what the agents remember about opponents, which was never affected.
- A save that fails is shown in the SLAI panel, *Save now* no longer reports success when nothing was saved, and `--check` tests the folder that is really used.
- A data directory chosen with `--data-dir` is respected: if its path is too long, Chronos says so and writes nothing elsewhere.

## 3.7.0 — SLAI's agents play

Rules (v5), saved games, replays and the style policy are unchanged. Opponent models are saved as `chronos.opponent.v6`; version 5 is still read, so nothing that was learned is lost, but version 3.6 cannot read a model saved by 3.7. An unfinished game continues. How it works and what was measured: [docs/SLAI.md](docs/SLAI.md).

- **The agents are back, each with something to decide.** Version 3.6 had taken the Planning, Collaborative and Prediction Agents out because they changed no result. They changed none because nothing depended on them. Now:
  - the **Prediction Agent** forecasts the opponent's next move from its habits, patterns and situation; the search prepares for that, and builds counter-plans against it. It also forecasts the deployment;
  - the **Evaluation Agent** scores those forecasts independently, which sets how far they are trusted;
  - the **Planning Agent** chooses a campaign over several turns, and gives it up when it fails;
  - **SLAI's learner** proposes the style its policy believes in, and learns from every finished game again (the default learning mode is *Train*);
  - the **Collaborative Agent** appoints the adviser that leads the turn and stops plans that risk the Strategos too much;
  - the **Adaptive Agent** (new in Chronos) tunes how fast the player changes its mind about whom to believe.
- **Everybody is judged every turn.** When a turn is revealed, what each adviser proposed is played out against what the opponent really did. Who was right counts for more next time, per opponent, and that is remembered between games.
- **Stronger as well.** 0.705 [0.642, 0.768] of the points against version 3.6 on 9 × 9 and 0.680 [0.611, 0.749] on 13 × 13. Without the Prediction Agent the player is clearly weaker (0.413 [0.345, 0.481]). For the Planning, Evaluation and Adaptive Agents no effect on the results is shown yet.
- **The SLAI panel** shows who decided: every adviser's share, what it argued for and what that turned out to be worth, the forecast against what was really played, the campaign and its current step, and the tuning.
- **Secrets.** A forecast uses revealed turns only. Forecast, campaign and shares are shown with the turn they belong to, never before, and a decision that is not played leaves no trace.
- `slai.council: false` plays as version 3.6 did. `training ablate` can leave out one agent at a time; measurements run with the real agents and refuse to start without them.
- Starting takes longer again, because five more agents are loaded. Playing needs PyTorch for the Adaptive Agent; whatever cannot be loaded is replaced by something plain and named in the panel.

## 3.6.0 — A stronger SLAI player, under Governance, that keeps its secrets

Rules (v5), saved games, replays and learned opponent models are unchanged. The style policy's schema is now `chronos.learning.v6`: older checkpoints stay on disk and are not loaded. Batch reports are `chronos.batch.v5`. An unfinished game continues; SLAI may choose other moves than before. How it was measured, and what was not: [docs/SLAI.md](docs/SLAI.md#what-was-measured).

- **Stronger.** Against version 3.5 it scores 0.88 to 0.97 of the points when each chooses its army, and 0.73 to 0.81 when both start with the Classic one (four boards, every 95 % interval above 0.66). What makes the difference: an evaluation fitted to the results of played games, the balanced mix alone deciding, no guessed second turn, and the strongest army and formation of every board. Each has a setting that restores the old way.
- **Player 2 was weaker for no reason.** Between equally good moves the plan builder took the higher tile number: forward for Player 1, backward for Player 2. Both now see the board from their own side. The scripted opponents are unaffected.
- **Faster.** A decision takes about 0.1 second on 9 × 9 and 0.2 on 15 × 15, about half of what it was.
- **Governance.** `--check` built the agents before the application did, without SLAI's factory, so the Governance gate was missing and an emergency stop did nothing. The gate is there now, every use of an agent, the learner or the knowledge repository asks it, and a stop takes effect within about five seconds. SLAI then plays on by search alone.
- **Secrets.** The SLAI panel (`/api/slai`), which the host of a multiplayer room can read, showed SLAI's army before you deployed and its style before the turn. It now shows them once they are history. SLAI no longer reads the part of your plan that was never played when a turn stops for the secret choice.
- **Late answers.** A plan that SLAI delivers after its time is up is no longer credited to the learner.
- **Learning.** The default is *Evaluate*. A trained policy has a say only after `training promote` has shown, on new seeds and every tested board, that it helps. New: `training ablate`, which measures what each part of the player is worth.
- **Removed.** The Planning, Collaborative and Prediction Agents' stages and the health forecast: measured, they changed no result, and two of them wrote into SLAI's own folders on every turn. Chronos no longer needs PyTorch to play. (SLAI's safety modules, which watch the door of an internet match, still do.)
- **Balance study**, without any change to the rules: [docs/BALANCE.md](docs/BALANCE.md).
- **CI** tests against a pinned commit of SLAI and against its development branch.

## 3.5.0 — Players from afar, and SLAI's watch over the door

Rules, saved games, the database and learned models are unchanged. Details, limits and evidence: [docs/MULTIPLAYER.md](docs/MULTIPLAYER.md).

- **Players from afar.** The host can open an encrypted way in from the internet through Cloudflare's `cloudflared` (no account, no router change; Chronos never downloads it and checks a file placed in its data folder). Joining from there needs the host's complete link, the PIN and the host's approval.
- **A separate listener** on 127.0.0.1 for what the tunnel brings, with limits per visitor and no administrative routes.
- **SLAI protection.** SLAI's Cyber Safety and Adaptive Security modules judge refused requests and chosen names; attackers are shut out for a while and strange names are marked for the host. It only adds strictness, never sees plans, and says so when it is not available.

## 3.4.0 — Multiplayer on the local network, player colours, and the turned host board

The rules (v5), saved games and learned models are unchanged; the database gains a `rooms` table. Details, limits and evidence: [docs/MULTIPLAYER.md](docs/MULTIPLAYER.md).

- **Hosting.** A *Multiplayer* dialog with every match setting, seats for players, SLAI or scripted opponents, optional time limits and explicit policies for lateness and absence; a lobby with a PIN, address, QR code and network check; approval, seating, pause, forfeit, rematch and recovery after an interruption.
- **Joining** in any modern browser on the network, by address or QR code. A player's page is the same board, timeline and formation editor, laid out for phones and tablets.
- **Secrecy and security.** A second server with its own routes on one network address, open only while a room is; answers filtered per recipient; seats bound to an HttpOnly session; idempotent, turn-bound commands; rate limits. The administrative server stays on 127.0.0.1.
- **Player colours** come from one definition (`colors.ts`) for names, scores, timeline, log, arrows, home edges and victory: Player 1 blue, Player 2 white (previously red in several places, also in the 3D board). Player 1's marks are round and Player 2's square.
- **Board orientation** is one presentation transform for 2D, 3D, labels, picking and keyboard; the shared screen shows Player 1 on the left.
- **Dragging** uses pointer events, so it works with a finger. 3D has zoom buttons.
- **Fixed on the way.** A redraw between pressing and releasing a button could swallow the click; redrawing no longer takes the keyboard focus; the two-rank home area of 15 × 15 is outlined at its outer edge only; the browser test matches the current interface again and covers 15 × 15.

## 3.3.0 — The 15 × 15 board, full-size armies, and the optional Cavalry

Rules **v5**. Games saved under v2, v3 and v4 keep their rules, fingerprints and replays exactly; learned opponent models, learner checkpoints and caches of 3.2 are not reused (the rule fingerprint changed). Full details and evidence: [docs/CAVALRY_AND_BOARDS.md](docs/CAVALRY_AND_BOARDS.md).

- **Four boards.** 9 × 9, 11 × 11, 13 × 13 and **15 × 15**. New matches field a full army: 9, 11, 13 and 30 pieces per side (the 15 × 15 board has two home ranks per side). The core stays 3 × 3 with a double centre. The historical nine-piece army of 11 × 11 and 13 × 13 is kept for old games (`Rules.legacy`).
- **Cavalry (optional, 13 × 13 and 15 × 15, off by default).** 0–2 per side, chosen as part of the private army. It moves 1–3 tiles straight or 1–2 diagonally, across friends but never across an enemy (every crossed tile is read at the start of the slot, so a departing enemy still blocks). It is worth 2 as material and **0 on the core**, has no centre multiplier, can occupy, cross and contest the core and the centre, never holds the centre for the tiebreak, and does not count towards the fewest-pieces tiebreak or the scoring-potential bound.
- **Identifiers** A1–A30 / B1–B30, canonical only (a trailing newline, a leading zero or a letter case is rejected). Piece indexes are `side × capacity + n`, so a nine-piece game is unchanged.
- **Reach is a path.** `reach` returns `(destination, crossed tiles)`; every caller (validation, resolution, search, heuristics, client) uses the same path.
- **Formations** work on every board and army (a predefined formation is a rule, not a table); the legacy 9 × 9 layouts are preserved. Distributed Defence now spreads the Wardens evenly along the rank, which makes it distinct from Flank Reinforcement on wide boards.
- **SLAI.** Capacity-aware deployment bandit (army pairs × five formations, a bounded prior), learner schema `chronos.learning.v5` (51 features), opponent model `chronos.opponent.v5`, a Cavalry-inclusive candidate path in the search, evaluation that never counts a Cavalry as scoring.
- **Interface.** Four boards, a Cavalry option in *New game* (disabled and cleared on boards without it), army pickers that follow the board, a thirty-piece two-rank deployment editor, the Cavalry symbol (K), its tooltip text, and dashed destinations for every move that crosses a tile. 3D: a 15 × 15 board and a Cavalry piece.
- **Tests and benchmarks.** 59 new Python tests and 12 new client tests; `benchmarks --boards` (stratified by board and Cavalry, with uncertainty) and `--search-probe --sizes 9 11 13 15`. Existing tests were re-pinned to the nine-piece semantics (`capacity=9`), not weakened.
- **Fixed on the way.** `piece_from_id` accepted an identifier with a trailing newline.
- **Known risk, not tuned away.** Against the scripted players, two Cavalry in place of two Wardens score about 0.3 higher (docs/board-expansion-screen.json). See the document for what that does and does not show.

## 3.2.0 — Armies, play again, and the SLAI loops (learning, predicting, adapting, control, evaluation)

Rules **v4**. Learned opponent models, learner checkpoints and caches of 3.1 are not reused (the rule fingerprint changed); games saved by 3.1 continue as Classic armies.

- **Armies.** Each side privately chooses 2–7 Scouts (the rest Wardens, one Strategos) with its formation; Classic (6/2/1) is unchanged. Piece identifiers are unchanged. New rule checks, deployment privacy, storage (`chronos.formation.v2`; v1 reads as Classic), routes (`scouts` in the deployment and save bodies; the formation catalogue is keyed by army) and an army picker in the deployment panel.
- **Play again.** The game-over dialog offers *Play again* (same mode, seat, level, size, slots and delays) and *Play again, swap sides*, besides *New game*. The last army you used is pre-selected.
- **Learning.** The SLAI player chooses its army and formation as a bandit over 30 arms from its own results against each kind of opponent and rule configuration (prior: a one-turn heuristic matrix, discounted for non-Classic armies; plus an upper-confidence bonus). Learner schema v4 (47 features: army shares, change pressure, calibration). Headless batches take `--armies`.
- **Predicting.** A new `prediction` stage: the real Prediction Agent forecasts each seat's points margin two turns ahead as an advisory *shadow*, reconciles it with the outcome, and reports its error against "nothing changes". It never steers a move.
- **Adapting.** The opponent model detects a change of habit (CUSUM on surprise) and lets old evidence go; its forecast is calibrated online. Schema `chronos.opponent.v4`.
- **Control.** A native integral controller (`control.py`) keeps the search inside its time box by scaling effort, with anti-windup and a floor; off for seeded (repeatable) play.
- **Evaluation.** Forecasts and the controller's benefit are re-checked from raw cases by the Evaluation Agent (`independent_comparison`) when it is available, and reported as *not checked* otherwise.
- **Benchmarks.** `benchmarks --armies` (round robin of all armies) and `benchmarks --governor` (fixed versus governed search, paired). Results in `docs/army-screen.json` and `docs/governor-study.json`; read the limits in `docs/SLAI.md`.

## 3.1.0 — Strategic setup and temporal plans

- Added five distinct predefined opening formations and a portable Custom editor
  with save/load/update/rename and explicit private deployment commitments.
- Extended the existing movement limit to new-match choices 3/4/5/6 (default 5),
  preserving historical 1–9-slot v2 saves through explicit migration.
- Added optional one-slot tactical delays, disabled by default, with authoritative
  validation, deterministic resolution, timeline editing, logs and replay.
- Extended SLAI formation choice, temporal candidate generation, opponent modelling,
  conditioned learning schema, bounded search budgets and configurable heuristic
  second-turn continuation. Added explicit SLAI–SLAI self-play configuration.
- Bound action, learning, opponent and experiment identities to the new contracts.
- Hid live deterministic AI seeds and restricted full export to completed games;
  unfinished games continue to save privately. Fixed CRLF ledger rotation.
- Added functional/property/regression tests, browser verification workflow,
  reproducible factorial and controlled search benchmarks. See
  [implementation and evidence](docs/STRATEGIC_EXPANSION.md) for verified results
  and unresolved verification and balance limits.
- Fixed a crash after any turn in which a player used a tactical delay against SLAI (the opponent reader rejected the `delay` entry as a piece; regression test added).
- Integration fixes after merging: opponent models stay keyed per kind of opponent *and*
  rule configuration, while the panel and the explanation show the readable kind
  plus a short rule-set tag; the stored-model test expects the new key form; a
  reordered opponent sample is kept only while it is still a legal plan; the
  rules error for bad delay settings now names the delay settings; `.e2e-artifacts/`
  is ignored by git.
