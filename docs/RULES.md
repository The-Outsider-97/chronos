# Chronos: the rules, as implemented

The rules authority is one module, `rules.py`. The server, the NPC, the SLAI player's search and the tests all ask it; nothing else re-implements a rule.
The source is the printed *R3D Chronos* sheet. Where the sheet is silent, contradicts itself or has a typo, this page says what Chronos does and why.
`tests/test_rules.py` and `tests/test_match.py` pin every point below.

## The game in one page

* **Board.** 9 × 9 (11 × 11 and 13 × 13 are kept as variants). Player 1 starts on row 1 (top), Player 2 on the last row.
* **Core.** The middle 3 × 3 tiles. Its middle tile is the **centre** and counts double. On every board size the core stays 3 × 3.
* **Pieces.** Nine per side, in this order along the home row: Scout, Scout, Scout, Warden, **Strategos**, Warden, Scout, Scout, Scout.
  On the larger boards the extra home-row tiles are left empty, so the Strategos and Wardens stay in the middle.
* **Value.** Strategos 3, Warden 2, Scout 1. A piece on the core scores its value; on the centre, double. The sheet's examples (a Strategos on the centre is 6,
  a Strategos and a Warden on the core 5, a Warden on the centre and one on the core 6, a Strategos and two Scouts 5, two Wardens and a Scout 5) are a test.
* **Moving.** A Strategos moves exactly one adjacent tile, straight or diagonally (eight directions). It cannot jump or move two tiles.
  A Scout moves up to two tiles straight, or one tile diagonally. A Warden moves one tile straight.
* **A turn.** Both sides write a plan in secret: **1 to 5 moves, never the same piece twice**. With fewer than five pieces left, **every remaining piece must move**.
  Plans are then played **slot by slot**: slot *k* reveals and resolves the *k*-th move of both plans at the same moment.
* **Winning.** Eliminate the enemy Strategos, hold **5 or more core points**, or take the first core-point lead when either side cannot mathematically reach five.

## How a slot resolves

For each side's move in the slot, in this order:

1. **Void.** The piece is already gone (it was eliminated earlier in the turn): the move is spent and nothing happens.
2. **Blocked.** A two-tile move whose middle tile holds an *enemy* is invalid (it still counts as a move). Jumping over a friend is allowed. One-tile and diagonal
   moves cross nothing.
3. **Cancelled.** The destination holds one of the mover's own pieces *at that moment*: the move is cancelled (it still counts), so there is no friendly
   elimination. If the first piece has since left, the destination is free and the move goes ahead.
4. Otherwise the piece moves.

Then, for the moves that went ahead:

* **Clash.** Both sides moving to the same tile in the same slot eliminate both pieces.
* **Braced.** A piece that lands on an enemy that is *not moving in this slot* eliminates both. An enemy that moves away in the same slot is not hit.
* **Swap.** Two pieces may exchange tiles in one slot; they pass through each other.

A piece that moved in an earlier slot is, in later slots, simply a piece standing where it landed.

## Ending the game

Checked **after every slot**, in this order:

1. **Strategos eliminated:** its owner loses. This is the sheet's "Strategos exception": a Strategos that moves onto any enemy loses, and a Strategos hit by a
   braced enemy loses. The enemy piece that did it is eliminated too, but the game is already decided.
2. **Both Strategoi eliminated in the same slot:** each player secretly chooses *continue* or *stop* (see below).
3. **No pieces:** a side with none left loses; if neither side has any, it is a draw (the sheet's "Mutual Wipeout").
4. **Five core points.** One side at 5 or more wins. If **both** reach 5 or more in the same slot:
   * the side **holding the centre** wins;
   * otherwise the side that got its points with **fewer pieces on the core** wins (a Strategos and a Warden beat five Scouts);
   * otherwise **Sudden Death**: the rest of the turn is not played, one more full turn is, and whoever has more core points after it wins (level is a draw).
5. **Insufficient scoring potential.** If neither side has reached five and at least one side's maximum remaining scoring potential is below five, the side currently
   leading on core points wins immediately. A tie continues until the first lead; having more material alone does not win under this rule.
6. **Turn limit** (added, see below). An already-entered Sudden Death round keeps its full-turn settlement; the alternative condition does not interrupt it.

### Maximum remaining scoring potential

`rules.maximum_core_points` assigns the highest surviving piece values to the highest available scoring multipliers, ignoring access, enemies and current occupancy.
This is an optimistic upper bound: if even this value is below the target, reaching the target is impossible. A difficult route or an occupied core is not evidence
of mathematical impossibility. For the present nine-piece army and nine core tiles, the bound is surviving material plus the highest surviving value.

| Surviving material | Maximum | Five attainable in principle? |
| --- | ---: | --- |
| One Strategos | 6 | Yes |
| Two Wardens | 6 | Yes |
| One Warden | 4 | No |
| One Warden and one Scout | 5 | Yes |

The first-lead condition is checked after every simultaneous slot, after Strategos, mutual-choice, annihilation and normal core-win decisions. If both sides have
equal core points, no winner is invented. Existing turn-limit adjudication still handles a standoff. API boards, slot records and turn records expose
`scoringPotential` and `alternativeVictory`; wins use the stable reason `insufficient_scoring_potential` and include the scores and bounds in their detail text.

### Rule compatibility

New matches and saves carry `chronos.rules.v2`. Old completed records are replayed from their recorded slot outcomes, without revalidating historical moves against
new geometry. Unversioned or older unfinished games cannot resume under changed rules and return `rules_version`; a new match is required. Old checkpoints and
opponent models cannot silently enter the revised rule environment.

### The secret choice after both Strategoi fall

| Player 1 | Player 2 | Result |
| --- | --- | --- |
| continue | continue | The game goes on without Strategoi. From now on a mutual wipe-out is an unbreakable draw. |
| stop | stop | Draw. |
| continue | stop | Player 1 wins: the one who continued wins, the other conceded. |
| stop | continue | Player 2 wins. |

Both choices are made in secret and revealed together. The server never reports one side's choice before both are in.

## Where the sheet was unclear, and what Chronos does

| The sheet | Problem | Chronos |
| --- | --- | --- |
| Table of *o* (continue) and *x* (stop) with the labels "Tie, Keep going, Win A, Win B" | The labels do not line up with the columns: read literally, *both continue* is a tie and *both stop* means keep going, which contradicts the Mutual Wipeout text ("they both secretly choose Continue ... a draw" only after everything is destroyed). | The table above: both continue plays on, both stop is a draw, one stopping hands the win to the one who continued. |
| "**>5 pieces left**" | Typo: the text under it speaks of fewer than five pieces. | **Fewer than five pieces:** every remaining piece must move. |
| "players who moved the Strategos to the tile loses" | Only covers a Strategos that moves. | A dead Strategos loses, whoever moved. This is the rule the sheet's examples need, and it makes a stationary ("braced") Strategos vulnerable too. |
| "No friendly elimination ... does not apply if the move happens after the opponent has moved to the same tile" | Which move is "first"? | Evaluated at resolution, slot by slot: a friend standing on the tile at that moment cancels the move; an enemy there is just a target. |
| "Jumping over the enemy is not allowed ... the contrary is acceptable" | Which moves can jump? | Only two-tile straight moves have a middle tile. An enemy there blocks; a friend does not. |
| "Core control with 5 or more points" | When is it checked? | After every slot, so that a turn does not keep going once it is decided. |
| "Fewest number of pieces" | Fewest used or fewest alive? | Fewest pieces **on the core** that make up the points. |
| "Sudden Death: play one more turn, whoever scores the most points on that final turn wins" | Points on the turn, or at its end? | Core points at the end of the full extra turn; level is a draw. |
| (nothing) | A standoff never ends: two careful players can shuffle forever. | **Turn limit** (default 40, `max_turns` in `configs/config.yaml`): decided by core points, then the centre, then material (the value of the pieces left); level on everything is a draw. |
| (nothing) | A plan of zero moves. | A plan has at least one move. |
| (nothing) | Plans that name a dead piece. | Not allowed in a plan; but a piece that is eliminated *during* the turn leaves its later move void (it still occupies its slot). |

## Interface details that follow from the rules

* A person's plan is checked twice: the client only offers moves in reach, and the server validates every plan again and answers with the broken rule's code.
* Plans are secret. The server holds a person's plan only until the SLAI or NPC side has planned, then plays the turn at once; a plan is never stored,
  never sent to the other side, and never part of a saved game until it is part of a played turn.
* The computer side's plan is generated **after** the person has submitted theirs, and it reads only the public board.
* A turn that pauses for the secret choice is one record that is extended when the choices arrive; the client replays only the new slots.
