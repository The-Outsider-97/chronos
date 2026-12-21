import { KIND_LABEL, OTHER, coreModifier, indexOf, pieceIndex, piecesFrom, reachOf, replay, tileName } from "./logic.js";
export class BoardModel {
    app;
    tiles = new Map();
    unhook = new AbortController();
    constructor(app) {
        this.app = app;
        document.addEventListener("keydown", (event) => { if (event.key === "Escape" && this.app.selected) {
            this.app.selected = null;
            this.app.changed();
        } }, { signal: this.unhook.signal });
    }
    dispose() { this.unhook.abort(); }
    // ------------------------------------------------------------------------------------------------------------------------------------ what is shown
    /** Positions on screen: a turn being played back, a past turn being reviewed, or the live board. */
    shownPieces() {
        const app = this.app;
        const m = app.match;
        if (!m)
            return [];
        if (m.phase === "deployment")
            return m.board.pieces.map((p) => {
                const placement = app.formationPieces.find((f) => f.piece === p.id);
                const mine = p.side === m.viewer; // the army being chosen is shown for the viewer's pieces only; the other side is hidden
                return placement ? { ...p, kind: mine ? app.deploymentKind(p) : p.kind, tile: indexOf(app.size, placement.to[0], placement.to[1]) } : mine ? { ...p, kind: app.deploymentKind(p) } : p;
            });
        if (app.playback)
            return piecesFrom(m, app.playback.frames[app.playback.frame] ?? app.playback.record.before);
        if (app.reviewing !== null) {
            const rec = app.history[app.reviewing];
            if (rec)
                return piecesFrom(m, rec.after);
        }
        return m.board.pieces;
    }
    /** Re-read what is shown; call before drawing. */
    sync() {
        const shown = this.shownPieces();
        this.tiles = new Map(shown.filter((p) => p.tile >= 0).map((p) => [p.tile, p]));
        return shown;
    }
    arrows() {
        const app = this.app;
        const m = app.match;
        if (!m)
            return [];
        const size = m.rules.size;
        const out = [];
        const toTile = (mv) => indexOf(size, mv.to[0], mv.to[1]);
        const locked = app.reviewing === null && !app.playback ? app.lockedPlan : null;
        if ((app.canPlan || locked) && app.viewer !== null) {
            const own = m.board.pieces;
            (locked ?? app.draft.moves).forEach((mv, i) => { const p = own.find((q) => q.id === mv.piece); if (p)
                out.push({ side: app.viewer, from: p.tile, to: toTile(mv), slot: i, state: "planned" }); });
            if (app.canPlan && app.advice && app.prefBool("show_reasoning") && app.draft.length === 0) {
                app.advice.plan.forEach((mv, i) => { const p = own.find((q) => q.id === mv.piece); if (p)
                    out.push({ side: app.viewer, from: p.tile, to: toTile(mv), slot: i, state: "revealed" }); });
            }
            return out;
        }
        const record = app.playback?.record ?? (app.reviewing !== null ? app.history[app.reviewing] : app.lastRecord);
        if (!record)
            return out;
        const upto = app.playback ? app.playback.frame : record.slots.length;
        const frames = replay(record);
        record.slots.forEach((slot, k) => {
            for (const mv of slot.moves) {
                if (mv.outcome === "delay")
                    continue;
                const from = mv.from ?? frames[k]?.[pieceIndex(mv.piece, app.match?.rules.capacity ?? 9)] ?? -1;
                if (from < 0)
                    continue;
                out.push({ side: mv.side, from, to: mv.to, slot: k, outcome: mv.outcome, state: k + 1 === upto && app.playback ? "now" : k < upto ? "done" : "planned" });
            }
        });
        return out.filter((a) => a.state !== "planned" || !app.playback);
    }
    // ------------------------------------------------------------------------------------------------------------------------------------ interaction
    mine(piece) { return !!piece && this.app.viewer !== null && piece.side === this.app.viewer; }
    selectedPiece() { return this.app.selected ? [...this.tiles.values()].find((p) => p.id === this.app.selected) : undefined; }
    /** The tiles the selected piece can be sent to, each with the tiles a longer move crosses (empty for a one-tile move). */
    reachSet() {
        const sel = this.selectedPiece();
        const out = new Map();
        if (!sel || sel.tile < 0)
            return out;
        if (this.app.canDeploy) {
            for (const tile of this.app.formationCatalog?.zone ?? [])
                out.set(tile, []);
            return out;
        }
        for (const r of reachOf(this.app.size, sel.kind, sel.tile))
            out.set(r.to, r.crossed);
        return out;
    }
    droppable(tile) { return this.app.canInteract && this.reachSet().has(tile); }
    /** A piece let go on a tile: planned if it can go there, otherwise the selection is dropped. */
    drop(id, tile) {
        this.app.selected = id;
        if (!this.droppable(tile)) {
            this.app.selected = null;
            this.app.changed();
            return;
        }
        this.commit(id, tile);
    }
    commit(id, tile) {
        if (this.app.canDeploy) {
            this.app.repositionFormation(id, tile);
            return;
        }
        if (!this.app.draft.set(id, tile)) {
            this.app.fail(new Error(`A plan has at most ${this.app.match?.rules.movesPerTurn ?? this.app.boot.rules.movesPerTurn} moves. Remove one first.`));
            return;
        }
        this.app.selected = null;
        this.app.changed();
    }
    /** Pick the piece on a tile as the one to move, or send the selected piece there. */
    tileClick(tile) {
        const app = this.app;
        if (!app.canInteract)
            return;
        const occupant = this.tiles.get(tile);
        if (app.selected && this.reachSet().has(tile)) {
            this.commit(app.selected, tile);
            return;
        }
        if (app.canDeploy && app.selected) {
            app.fail(new Error("Choose a tile in the highlighted home rank."));
            return;
        }
        if (this.mine(occupant)) {
            app.selected = app.selected === occupant.id ? null : occupant.id;
            app.changed();
            return;
        }
        if (app.selected) {
            app.selected = null;
            app.changed();
        }
    }
    /** Take back the planned move of the piece on a tile. */
    unplan(tile) {
        const occupant = this.tiles.get(tile);
        if (this.app.canPlan && this.mine(occupant) && this.app.draft.has(occupant.id)) {
            this.app.draft.remove(occupant.id);
            this.app.changed();
        }
    }
    // ------------------------------------------------------------------------------------------------------------------------------------ marks
    /** The marks for every tile that has one, from the selection, the plan and (when asked for) the tiles the enemy threatens. */
    marks() {
        const app = this.app;
        const out = new Map();
        const at = (tile) => {
            let m = out.get(tile);
            if (!m) {
                m = { reach: false, enemy: false, friend: false, far: false, dest: 0, threat: false, from: false, holder: false };
                out.set(tile, m);
            }
            return m;
        };
        const reach = app.canDeploy ? new Map((app.formationCatalog?.zone ?? []).map((tile) => [tile, []])) : app.canPlan ? this.reachSet() : new Map();
        for (const [tile, crossed] of reach) {
            const occupant = this.tiles.get(tile);
            const enemy = !!occupant && app.viewer !== null && occupant.side !== app.viewer;
            const m = at(tile);
            m.reach = true;
            m.enemy = enemy;
            m.friend = !!occupant && !enemy;
            m.far = crossed.length > 0;
        }
        if (app.canPlan)
            app.draft.moves.forEach((mv, i) => { if (mv.action !== "delay")
                at(indexOf(app.size, mv.to[0], mv.to[1])).dest = i + 1; });
        if (app.prefBool("show_threats") && app.viewer !== null) {
            for (const p of this.tiles.values())
                if (p.side === OTHER(app.viewer))
                    for (const r of reachOf(app.size, p.kind, p.tile))
                        at(r.to).threat = true;
        }
        const sel = this.selectedPiece();
        if (sel)
            at(sel.tile).from = true;
        const m = app.match;
        if (m && m.board.centreHolder !== null && !app.playback && app.reviewing === null)
            at(indexOf(app.size, Math.floor(app.size / 2), Math.floor(app.size / 2))).holder = true;
        return out;
    }
    /** What a screen reader hears for a tile. */
    words(tile, marks) {
        const app = this.app;
        const mod = coreModifier(app.size, tile);
        const occupant = this.tiles.get(tile);
        const words = [tileName(app.size, tile), mod === 2 ? "centre of the core, worth double" : mod === 1 ? "core" : ""];
        if (occupant)
            words.push(`${app.viewer === null ? `Player ${occupant.side + 1}'s` : occupant.side === app.viewer ? "your" : "enemy"} ${KIND_LABEL[occupant.kind]} ${occupant.id}`);
        if (marks?.dest)
            words.push(`planned move ${marks.dest}`);
        if (marks?.reach)
            words.push("reachable");
        return words.filter(Boolean).join(", ");
    }
}
