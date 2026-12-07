# Chronos: Clash of Wills

A simultaneous-move strategy game on a 9 × 9 board (11 × 11 and 13 × 13 also available), rewritten on the current SLAI. Both sides secretly plan up to five moves
(`moves_per_turn`, 1 to 9); the moves then play out slot by slot, so pieces can clash, block and swap. Win by eliminating the enemy **Strategos**, holding **five core
points** (`win_points`), or taking the first core-point lead once either side's remaining scoring potential is below the target. Tied points keep play going. The client
shows as many slots as the active rules allow and names the active target in its result texts.

* **Player v. SLAI**: you against a player that searches, mixes its play and can learn from completed games when **Train** is enabled.
* **NPC v. SLAI**: watch SLAI take on a Rookie, Regular or Veteran, a turn at a time or to the end.
* **Player v. NPC**: you against a scripted opponent.

It runs on your computer only (127.0.0.1): a Python backend on the shared SLAI server (`applications/tools`), a strict-TypeScript client on the shared UI kit, and the
SLAI player built on SLAI's own services (the external learner, the governed knowledge repository, and the Planning, Collaborative, Evaluation and Observability agents).

## Start it

From the SLAI folder, inside SLAI's virtual environment:

```powershell
python -m applications.chronos --check     # says exactly what is missing, and how to fix it
python -m applications.chronos             # starts the game and opens your browser (port 8772)
```

Options: `--port`, `--data-dir`, `--no-browser`, `--config`, `--slai-root`, `--dev` (rebuild the web client first when it is out of date), `--build`, and the desktop
program's `--ready-line`, `--port-fallback`, `--exit-on-stdin-close`. `python applications/chronos/run_chronos.py` starts it too. Your games, what SLAI has learned about
opponents, its learning checkpoints and your settings are kept in `%LOCALAPPDATA%\SLAI\Chronos` (or `$XDG_DATA_HOME/slai/chronos`). Settings that are not personal
choices (turn limit, search size, ports) are in `configs/config.yaml`.

The web client is built with `npm install` then `npm run build` in this folder (or start with `--dev`, which builds it when it is missing or out of date).

## Playing

The **Strategos moves exactly one adjacent tile in any of eight directions**. Scouts retain their two-tile straight/one-tile diagonal movement; Wardens retain their
one-tile straight movement. Rules are versioned as `chronos.rules.v2`: completed older games remain replayable; unfinished older games must be restarted. Old learning
weights and opponent observations are isolated from the revised semantics.

* **Plan.** Click one of your pieces: the tiles it can reach light up (dashed tiles are two steps away and are blocked by an enemy in between; a yellow dot means one of
  your own pieces is there and the move would be cancelled). Click a tile, or drag the piece onto it. Moves take the slots in order; use the arrows on a slot to reorder, the
  cross to remove, or right-click a planned piece. **Lock in plan** sends it.
* **The turn.** SLAI or the NPC plans after you do, and the turn plays back slot by slot with both plans revealed as arrows. `Skip playback` jumps to the end; use the arrows under
  the board to review earlier turns.
* **Both Strategoi fall.** A dialog asks you to *continue* or *stop*, in secret. See [docs/RULES.md](docs/RULES.md).
* **Ask SLAI for advice** shows what it would play in your seat and why. It uses only the public board and learns nothing from it.
* **The SLAI panel** shows, after each of its turns: the style it chose, the tactics it consulted, how it reads you, what the search weighed, and a list of what actually ran
  (real or fallback). It also shows the learning state and the SLAI agents' health.
* Settings: board view and style, letters on the pieces, theme and text size, SLAI's thinking time, playback speed, learning mode (Off / Evaluate / Train), a switch to show the tiles the enemy threatens, and a button to
  forget what SLAI has learned about opponents.

## The board: 2D or 3D, Dark or Rulebook

The switches above the board (also under Settings) choose how the same game is drawn. Nothing about the rules or the controls changes.

* **2D / 3D.** 2D is the flat board. 3D draws the `.sgeo` models on a board tilted 30 degrees with its far edge raised: you sit at the near edge and the opponent's pieces
  stand on the high far edge (in both views your own home row is at the bottom, whichever side you play). 3D needs WebGL 2; without it, or if the models cannot be loaded, the
  page stays in 2D and says so.
* **Dark / Rulebook.** *Dark* is the charcoal board of the flat view (blue-tinted core, glowing centre, gold ring on the Strategos). *Rulebook* follows the printed sheet: white
  tiles in a pale frame, black home rows, a red 3x3 core with a dark-red centre, and black lathe-turned pieces with a blue (Player 1) or white (Player 2) dish, a red base ring and
  curved fins: one on a Scout, two on a Warden, a three-point crown on a Strategos. The style applies to the 2D and the 3D board.
* **3D controls.** Click a piece, then a tile, or drag a piece onto a tile, exactly as in 2D. Right-click a planned piece to take its move back. Turn the view by dragging with the
  right or middle button (or by dragging the empty board); scroll to zoom; `Reset view` (or `0`) goes back to the start view. With the board focused, the arrow keys move a
  cursor, `Enter` selects or plans, `Delete` takes a move back, `+` and `-` zoom.
* **Letters.** Each piece carries S (Scout), W (Warden) or C (Strategos), in both views; switch them off under Settings.

The models are the files in `assets/models/` (`chronos_board_<style>_<9|11|13>.sgeo`, `chronos_pieces_<style>.sgeo`, `chronos_setup_<style>.sgeo`, SLAI Geometry packages in
millimetres, +Z up). They are generated by `models3d.py`; `python -m applications.chronos.models3d --build` rewrites them and `--check` says whether they are what the code builds
now. `model3d.py` reads them (or builds a missing one in memory) and the server sends the browser flattened triangle packs from `/api/models`. Open the `.sgeo` files in any SLAI
geometry tool: every tile is a named box (`A1` ... ) carrying `chronos:*` metadata (row, column, class).

## Rules and SLAI

* [docs/RULES.md](docs/RULES.md): the rules as implemented, and every place where the printed sheet was unclear and what was decided.
* [docs/SLAI.md](docs/SLAI.md): how the SLAI player decides and learns, what is reused from SLAI, and how it reports what really ran.
* [docs/IMPLEMENTATION.md](docs/IMPLEMENTATION.md): what the audit found, what was changed, what is verified and what is not.
* [docs/EVALUATION.md](docs/EVALUATION.md): the protocol for the two open questions (is the learned policy stronger; does a clean release verify), with the tooling for each.
* [docs/CLASSIFIER_CALIBRATION.md](docs/CLASSIFIER_CALIBRATION.md): what the plan classifier's `probe` reading means and what its calibration does and does not show.

Headless training and frozen evaluation reuse the live match, brain, learning service and checkpoint manager. Use an isolated output directory:

```powershell
python -m applications.chronos.training --data-dir tmp/chronos-experiment --mode train --games 48 --curriculum
python -m applications.chronos.training --data-dir tmp/chronos-experiment --mode evaluate --games 48 --seed 811791 --namespace heldout
```

Evaluation is frozen by default: the policy **and** the opponent models stay as they were (`--opponent-adaptation frozen`); `session` lets the opponent models adapt in
memory only; `persist` is for training. Each `--namespace` and mode keeps its own opponent-model store, so runs cannot influence one another. Scores are reported with an
interval over matched **pairs**, and `--reference-report` compares two matched frozen evaluations by their paired difference (nothing is classified below 8 pairs). Plan a
sample size first with `python -m applications.chronos.stats --sd <pilot sd> --margin <difference worth detecting>`.

SLAI's external-learning dispatcher must forward `schema_fingerprint` to `ExternalLearningConfig`. Chronos refuses to enable learning if that binding is absent,
and reports the reason while search remains functional. `--memory-policy` explicitly runs a disposable experiment without checkpoint persistence; it does not validate
durable training. Self-play uses two SLAI seats in the headless runner; the interactive game modes are unchanged.

## Layout

| Path | What it holds |
| --- | --- |
| `rules.py` | The one authority on what a move, a clash and a win are. |
| `match.py` | A game: phases, secret plans and choices, turn records, saving. |
| `heur.py`, `npc.py` | Styles of play, plan building, evaluation; the scripted opponents. |
| `opponent.py`, `search.py` | The opponent model; the matrix-game search. |
| `brain.py`, `bridge.py`, `learner.py`, `knowledge.py` | The SLAI player and its connections to SLAI. |
| `app.py`, `routes.py`, `store.py`, `preferences.py`, `startup.py` | Server, API, storage (a saved game or opponent model that cannot be restored is moved aside, never deleted), settings, `--check`. |
| `seeds.py`, `stats.py`, `training.py`, `benchmarks.py`, `calibrate_classifier.py` | Per-decision random streams, matched-pair statistics, headless training and frozen evaluation, the archived search benchmark, the classifier calibration. |
| `models3d.py`, `model3d.py`, `assets/models/` | The board and pieces as `.sgeo` (generator, loader/flattener, the files). |
| `data/tactics.json` | The governed tactics library. |
| `src/client/` | The strict-TypeScript web client (`chronos.css`, `index.html`). `board.ts` is the flat board, `board3d.ts` + `scene3d.ts` + `camera3d.ts` the WebGL one; `board-model.ts` is the logic both share. |
| `tests/`, `tests_ts/` | Python tests (rules, match, SLAI player, the HTTP API, storage, statistics, the audit regressions, the 3D models) and the client's logic, camera and wording tests. |

## Tests

```powershell
python -m unittest discover -s applications/chronos/tests -t .      # from the SLAI folder
npm run typecheck ; npm test                                          # in applications/chronos
```
