# Balance of the armies and formations

A study made with version 3.6 (25 December 2026). **No rule was changed.** Both sides are played by the same SLAI player, so a difference between two armies is a difference in what they are worth to that player. People may
get other results, but the gaps are too large to be an artefact of one player: the scripted players of 3.2 ranked the armies in the same order.

## What was found

Every army (2 to 7 Scouts, no Cavalry) with every predefined formation, in random pairings, both seats. The number is the share of the points: 0.50 is even.

| Board | Games | 2 Scouts | 3 | 4 | 5 | 6 (Classic) | 7 | Seat of Player 1 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 9 × 9 | 900 | 0.30 | 0.39 | 0.45 | 0.55 | 0.59 | 0.72 | 0.49 |
| 11 × 11 | 900 | 0.20 | 0.29 | 0.47 | 0.55 | 0.66 | 0.83 | 0.50 |
| **13 × 13** | 900 | **0.12** | 0.25 | 0.50 | 0.61 | 0.70 | **0.82** | 0.51 |
| 15 × 15 | 480 | 0.11 | 0.23 | 0.59 | 0.61 | 0.69 | 0.78 | 0.49 |

* **More Scouts is better, on every board, and the more so the larger the board.** On 13 × 13 the gap between the best and the worst army is 0.70, on 9 × 9 it is 0.43. A Scout crosses two tiles, a Warden one. The race to the core
  is decided before a Warden arrives, and the longer the way, the more that matters.
* **The formation matters nearly as much.** The Classic formation is the weakest on average on every board (0.36 to 0.40). On 13 × 13 Flank Reinforcement is the strongest (0.62).
* **The Classic start loses.** SLAI with its best deployment scored 0.88 on 9 × 9 and 0.995 or more on the other boards against itself starting with the Classic army in the Classic formation.
* **On 13 × 13 the strong deployments beat each other in a circle.** Flank Reinforcement with 6 Scouts wins most often overall, but Flank Reinforcement with 7 beats it. That is healthy. The trouble is the distance between these and everything else.
* **With Cavalry**, two Cavalry and 7 Scouts are the strongest army on both boards that have it. The Classic army without Cavalry scored 0.01 (13 × 13) and 0.03 (15 × 15) against the ten strongest.
* **The two seats are even** (0.49 to 0.51). Version 3.5's player made 13 × 13 look unfair (0.56 for Player 1); that was the player, not the board, and is fixed.

## What would change it

Tried on 13 × 13 in a copy of the rules, 720 games each, with the player left as it is.

| Change | Armies, 2 to 7 Scouts | Gap between armies | Gap between formations |
| --- | --- | --- | --- |
| None | 0.14 0.20 0.51 0.61 0.70 0.83 | 0.69 | 0.28 |
| Wardens score 3 on the core instead of 2 | 0.16 0.21 0.49 0.61 0.69 0.84 | 0.68 | 0.23 |
| 7 points to win instead of 5 | 0.17 0.22 0.38 0.58 0.75 0.90 | 0.73 | 0.20 |
| 9 points to win | 0.17 0.23 0.39 0.57 0.75 0.89 | 0.72 | 0.26 |
| **Wardens may also step one tile diagonally** | 0.49 0.43 0.49 0.50 0.55 0.55 | **0.12** | 0.63 |
| Wardens score 3 *and* may step diagonally | 0.62 0.52 0.50 0.47 0.52 0.36 | 0.26 | 0.57 |
| Scouts move one tile straight instead of two | 0.42 0.50 0.49 0.55 0.46 0.59 | 0.17 | 0.68 |

The problem is speed, not value: more points for a Warden or a longer game change nothing, one diagonal step for the Warden evens the armies out almost completely. But then the formations drift apart, so that rule would need the
formations to be looked at again.

## Options

1. **Leave the rules as they are** and say in the deployment panel that armies with more Scouts are stronger. Nothing breaks.
2. **An "equal armies" switch for a match:** both sides field the same army and choose only the formation. No change to the pieces; it removes the largest gap and is the smallest change to the rules.
3. **A diagonal step for the Warden**, on 13 × 13 and 15 × 15 or everywhere. It is the only change tried that balances the armies. It needs rules v6 (older games keep v5), new measurements of the formations and of SLAI's
   evaluation and deployments, and trying it out with people.

These are measurements of computer play with a five-move turn and no delays. Repeat them with people before a rule is changed on their account.
