/** The game's own limits (``rules.py``): new matches have 3..6 execution slots (default five); historical saves retain 1..9. The timeline shows exactly as many slots as the active rules allow. */
export const MAX_SLOTS = 9;
export const DEFAULT_SLOTS = 5;
/** How many slots a turn has under ``rules``: its moves per turn as an integer in 1..MAX_SLOTS; anything unusable (missing, fractional, out of range) falls back to
 *  the default so the timeline never renders zero, negative or absurd slot counts. */
export function slotCount(rules) {
    const n = rules?.movesPerTurn;
    return typeof n === "number" && Number.isInteger(n) && n >= 1 && n <= MAX_SLOTS ? n : DEFAULT_SLOTS;
}
export const KIND_LABEL = { scout: "Scout", warden: "Warden", strategos: "Strategos", cavalry: "Cavalry" };
/** Strategos is "C" (the commander) as it always was; the Cavalry is "K". */
export const KIND_SYMBOL = { scout: "S", warden: "W", strategos: "C", cavalry: "K" };
/** Material (what the scoring-potential bound and the turn-limit tiebreak count) and core points (what a piece on the core scores). The Cavalry is worth 2 as material and 0 on the core. */
export const KIND_VALUE = { scout: 1, warden: 2, strategos: 3, cavalry: 2 };
export const SCORE_VALUE = { scout: 1, warden: 2, strategos: 3, cavalry: 0 };
export const KIND_REACH = {
    scout: "Moves up to 2 tiles in a straight line, or 1 diagonally.", warden: "Moves 1 tile, straight.", strategos: "Moves exactly 1 adjacent tile in any of 8 directions. Lose it and you lose the game.",
    cavalry: "Moves 1 to 3 tiles straight or 1 to 2 tiles diagonally, across friendly pieces but never across an enemy.",
};
/** The kinds in the order the server numbers them (``rules.py``: SCOUT, WARDEN, STRATEGOS, CAVALRY). */
export const KINDS = ["scout", "warden", "strategos", "cavalry"];
/** How far each kind goes: ``[straight, diagonal]`` (``KIND_RANGES`` in ``rules.py``). */
export const KIND_RANGE = { scout: [2, 1], warden: [1, 0], strategos: [1, 1], cavalry: [3, 2] };
/** The words of a score for a piece: "scores 2 (4 on the centre)" or, for the Cavalry, that it scores nothing and carries no centre multiplier. */
export function scoreText(kind) {
    const v = SCORE_VALUE[kind];
    return v === 0 ? "Worth 2 as material, but 0 core points and no centre multiplier: it blocks and contests the core without scoring it." : `On the core it scores ${v} (${v * 2} on the centre).`;
}
export const viewTurn = (viewer, shared = false) => shared ? 1 : viewer === 0 ? 2 : 0;
/** Where a tile is drawn (row 0 at the top) on a board turned ``turn`` quarter turns, and back. */
export function toDisplay(size, turn, row, col) {
    const n = size - 1;
    return turn === 0 ? { row, col } : turn === 1 ? { row: n - col, col: row } : turn === 2 ? { row: n - row, col: n - col } : { row: col, col: n - row };
}
export const fromDisplay = (size, turn, row, col) => toDisplay(size, ((4 - turn) % 4), row, col);
/** The coordinates written along an edge of the board as it is drawn: letters where columns run along it, numbers where rows do. */
export function edgeLabels(size, turn, edge) {
    return Array.from({ length: size }, (_, k) => {
        const t = edge === "col" ? fromDisplay(size, turn, 0, k) : fromDisplay(size, turn, k, 0);
        return (turn % 2 === 0) === (edge === "col") ? COLS[t.col] ?? "" : String(t.row + 1);
    });
}
export const tileOf = (size, index) => ({ row: Math.floor(index / size), col: index % size });
export const indexOf = (size, row, col) => row * size + col;
export const inside = (size, row, col) => row >= 0 && col >= 0 && row < size && col < size;
const COLS = "ABCDEFGHIJKLMNO";
/** "E5": column letter, then the row counted from Player 1's home row (the top of the board). */
export const tileName = (size, index) => { const t = tileOf(size, index); return `${COLS[t.col] ?? "?"}${t.row + 1}`; };
/** Tiles ``kind`` can be sent to from ``from``: along each straight line up to the kind's range, and along each diagonal up to its diagonal range. */
export function reachOf(size, kind, from) {
    const { row, col } = tileOf(size, from);
    const [straight, diagonal] = KIND_RANGE[kind];
    const out = [];
    const walk = (dr, dc, range) => {
        const crossed = [];
        for (let step = 1; step <= range; step++) {
            const r = row + dr * step;
            const c = col + dc * step;
            if (!inside(size, r, c))
                return;
            out.push({ to: indexOf(size, r, c), crossed: crossed.slice() });
            crossed.push(indexOf(size, r, c));
        }
    };
    for (const [dr, dc] of [[1, 0], [-1, 0], [0, 1], [0, -1]])
        walk(dr, dc, straight);
    for (const [dr, dc] of [[1, 1], [1, -1], [-1, 1], [-1, -1]])
        walk(dr, dc, diagonal);
    return out;
}
export function core(size) {
    const mid = Math.floor(size / 2);
    return { lo: mid - 1, hi: mid + 1, centre: mid };
}
export function coreModifier(size, index) {
    const { row, col } = tileOf(size, index);
    const { lo, hi, centre } = core(size);
    if (row < lo || row > hi || col < lo || col > hi)
        return 0;
    return row === centre && col === centre ? 2 : 1;
}
/** How many moves a plan must have, as the server states it for this side (every piece needs an order when fewer pieces than the configured slot limit remain). */
export function planProblem(plan, required) {
    const movements = plan.filter((m) => m.action !== "delay");
    const delays = plan.length - movements.length;
    if (delays > (required.maxDelays ?? 0))
        return "Tactical delays are disabled or exceed this match's delay allowance.";
    if (plan.at(-1)?.action === "delay")
        return "A delay must precede a movement order.";
    if (plan.length > (required.slots ?? required.max))
        return `A plan has at most ${required.slots ?? required.max} execution slots.`;
    if (new Set(movements.map((m) => m.piece)).size !== movements.length)
        return "A piece cannot move twice in one turn.";
    if (movements.length < required.min)
        return required.min === 1 ? "Plan at least one move." : `With ${required.min} pieces left every piece must move.`;
    if (movements.length > required.max)
        return `A plan has at most ${required.max} moves.`;
    return null;
}
export function rematchOf(m, prefs, swap) {
    const slaiSeat = m.seats.findIndex((s) => s.kind === "slai");
    const seated = m.mode === "npc-slai" ? (slaiSeat === 1 ? 1 : 0) : m.viewer ?? (prefs.side === 1 ? 1 : 0);
    const side = m.mode === "slai-slai" || !swap ? seated : seated === 0 ? 1 : 0;
    return { mode: m.mode, side, npcLevel: m.seats.find((s) => s.kind === "npc")?.level ?? prefs.npc_level, size: m.rules.size, movesPerTurn: m.rules.movesPerTurn, tacticalDelays: m.rules.tacticalDelays ?? false, cavalry: m.rules.cavalry ?? false };
}
/** The kind of one of a side's pieces ("A5", "B5" ...) in an army whose nine kinds are listed by piece number. */
export function armyKindOf(kinds, id) { return kinds[Number(id.slice(1)) - 1]; }
/** "nine" for the historical army, the number otherwise (messages keep their old wording on a nine-piece board). */
const countWord = (n) => (n === 9 ? "nine" : String(n));
/** A canonical identifier of ``side``'s piece number 1..``capacity`` ("A1", "B30"; never "A01", "A0" or "A31"). */
export function ownPieceNumber(id, side, capacity) {
    const m = /^([AB])(0|[1-9][0-9]?)$/.exec(id);
    if (!m || m[1] !== (side === 0 ? "A" : "B"))
        return null;
    const n = Number(m[2]);
    return n >= 1 && n <= capacity ? n : null;
}
/** Whether ``pieces`` deploy every one of ``side``'s pieces once, on distinct tiles of ``zone`` (which has as many tiles as the army has pieces). */
export function formationProblem(pieces, zone, size, side) {
    const n = zone.length;
    const word = countWord(n);
    if (pieces.length !== n || new Set(pieces.map((p) => p.piece)).size !== n)
        return `Deploy each of your ${word} pieces exactly once.`;
    if (pieces.some((p) => ownPieceNumber(p.piece, side, n) === null || p.action === "delay"))
        return `Use only your own ${word} pieces.`;
    if (pieces.some((p) => p.to.length !== 2 || !p.to.every(Number.isInteger) || !inside(size, p.to[0], p.to[1])))
        return "Use whole-number board coordinates.";
    const tiles = pieces.map((p) => indexOf(size, p.to[0], p.to[1]));
    if (new Set(tiles).size !== n || tiles.some((t) => !zone.includes(t)))
        return `Use distinct tiles of the highlighted home ${n > size ? "ranks" : "rank"}.`;
    return null;
}
export function repositionDeployment(pieces, piece, tile, zone, size, side) {
    const problem = formationProblem(pieces, zone, size, side);
    if (problem)
        throw new Error(problem);
    if (!zone.includes(tile))
        throw new Error(`Deploy inside the highlighted ${zone.length === 9 ? "nine-tile " : ""}home rank${zone.length > size ? "s" : ""}.`);
    const next = pieces.map((p) => ({ ...p, to: [...p.to] }));
    const moving = next.find((p) => p.piece === piece);
    if (!moving)
        throw new Error(`Select one of your ${countWord(zone.length)} pieces.`);
    const occupant = next.find((p) => indexOf(size, p.to[0], p.to[1]) === tile);
    if (occupant)
        occupant.to = [...moving.to];
    moving.to = [Math.floor(tile / size), tile % size];
    return next;
}
/** A plan being edited: moves are slots 1..n in order. Each piece moves at most once; clicking a planned piece again changes its move. */
export class PlanDraft {
    size;
    max;
    maxDelays;
    moves = [];
    constructor(size, max, maxDelays = 0) {
        this.size = size;
        this.max = max;
        this.maxDelays = maxDelays;
    }
    get length() { return this.moves.length; }
    get movementCount() { return this.moves.filter((m) => m.action !== "delay").length; }
    insertDelay(at = Math.max(0, this.length - 1)) {
        if (this.full() || this.maxDelays < 1 || this.moves.some((m) => m.action === "delay") || at < 0 || at >= this.length)
            return false;
        this.moves.splice(at, 0, { action: "delay", piece: "delay", to: [-1, -1] });
        return true;
    }
    indexOfPiece(piece) { return this.moves.findIndex((m) => m.piece === piece); }
    has(piece) { return this.indexOfPiece(piece) >= 0; }
    full() { return this.moves.length >= this.max; }
    /** Send ``piece`` to ``to``. A piece that already has a move keeps its slot; otherwise the move takes the next slot. Returns false when the plan is full. */
    set(piece, to) {
        const at = this.indexOfPiece(piece);
        const move = { piece, to: [tileOf(this.size, to).row, tileOf(this.size, to).col] };
        if (at >= 0) {
            this.moves[at] = move;
            return true;
        }
        if (this.full())
            return false;
        this.moves.push(move);
        return true;
    }
    remove(piece) { this.moves = this.moves.filter((m) => m.piece !== piece); }
    /** Move a planned piece one slot earlier (-1) or later (+1). */
    shift(piece, by) {
        const i = this.indexOfPiece(piece);
        const j = i + by;
        if (i < 0 || j < 0 || j >= this.moves.length)
            return;
        const a = this.moves[i];
        const b = this.moves[j];
        if (a && b) {
            this.moves[i] = b;
            this.moves[j] = a;
        }
    }
    clear() { this.moves = []; }
    load(moves) {
        if (moves.length > this.max || moves.filter((m) => m.action === "delay").length > this.maxDelays || moves.at(-1)?.action === "delay")
            return false;
        this.moves = moves.map((m) => ({ ...m, to: [...m.to] }));
        return true;
    }
    target(piece) {
        const m = this.moves[this.indexOfPiece(piece)];
        return m ? indexOf(this.size, m.to[0], m.to[1]) : null;
    }
}
/** A piece's place in ``Positions``: a side's pieces are ``capacity`` apart (nine on the historical boards, 11 / 13 / 30 on a full army). */
export const pieceIndex = (id, capacity = 9) => (id.startsWith("B") ? capacity : 0) + Number(id.slice(1)) - 1;
export const pieceId = (index, capacity = 9) => `${index < capacity ? "A" : "B"}${(index % capacity) + 1}`;
const capacityOf = (positions) => positions.length / 2;
/** The positions after one resolved slot, from the positions before it: a move that was made lands; every piece the slot eliminated goes. */
export function applySlot(before, slot) {
    const next = before.slice();
    const cap = capacityOf(before);
    for (const m of slot.moves)
        if (m.outcome === "moved" || m.outcome === "braced" || m.outcome === "clash")
            next[pieceIndex(m.piece, cap)] = m.to;
    for (const id of slot.eliminated)
        next[pieceIndex(id, cap)] = -1;
    return next;
}
/** Every position of a turn: the start, then after each slot. The last equals ``record.after`` unless a Sudden Death turn or a resignation follows. */
export function replay(record) {
    const frames = [record.before.slice()];
    for (const slot of record.slots)
        frames.push(applySlot(frames[frames.length - 1] ?? record.before, slot));
    return frames;
}
export function piecesFrom(match, positions) {
    const cap = capacityOf(positions);
    return match.board.pieces.map((p) => ({ ...p, tile: positions[pieceIndex(p.id, cap)] ?? -1 }));
}
export const SIDE_NAME = ["Player 1", "Player 2"];
export const OTHER = (side) => (side === 0 ? 1 : 0);
export const OUTCOME_TEXT = {
    moved: "moves to", void: "is already gone, move wasted", blocked: "cannot jump an enemy to", cancelled: "is cancelled, a friend is on", clash: "collides on",
    braced: "hits a braced enemy on", idle: "does not move",
};
export function describeMove(size, m) {
    if (m.outcome === "delay")
        return `${SIDE_NAME[m.side]} delays for this slot`;
    return `${SIDE_NAME[m.side]} ${m.piece} ${OUTCOME_TEXT[m.outcome] ?? m.outcome} ${tileName(size, m.to)}`;
}
/** How a game ended, in words. ``winPoints`` is the active rules' core-point target; without it (a list of games of mixed rules) the wording stays generic rather
 *  than naming a number that may not be true for that game. */
const REASON_TEXT = {
    insufficient_scoring_potential: () => "the scoring target became unattainable for at least one side: the first core-point lead won",
    strategos: () => "the Strategos was eliminated", core: (t) => (t ? `held the core with ${t} or more points` : "held the core with at least the target number of points"),
    tiebreak_centre: (t) => `both reached ${t ? `${t} points` : "the target"}: the centre decided`,
    tiebreak_fewest: (t) => `both reached ${t ? `${t} points` : "the target"}: fewer pieces used decided`, sudden_death: () => "Sudden Death", turn_limit: () => "turn limit, decided on core points, centre, then material",
    resigned: () => "the other side resigned", timeout: () => "the other side ran out of time", abandoned: () => "the other side left the match", terminated: () => "the host ended the match", annihilation: () => "the other side has no pieces left", wipeout: () => "no pieces left on either side",
    mutual_stop: () => "both Strategoi fell and both chose to stop", mutual_concede: () => "both Strategoi fell and the other side stopped", mutual_strategos: () => "both Strategoi fell in the same slot",
};
export function reasonText(reason, winPoints) {
    const text = REASON_TEXT[reason];
    if (!text)
        return reason.replace(/_/g, " ");
    return text(typeof winPoints === "number" && Number.isFinite(winPoints) && winPoints >= 1 ? String(Math.floor(winPoints)) : null);
}
