/** The flat board: tiles, pieces, planned and revealed moves as arrows, and the controls for planning (tap a piece then a tile, or drag a piece onto a tile with a mouse, pen or finger).
 *  The person always sits at the bottom, and the shared screen of a hosted match has Player 1 on the left (``viewTurn``). What is shown and what a click does live in ``board-model.ts``, which the 3D
 *  board shares; nothing here decides anything, and the server re-checks every plan. */
import { h, s } from "../../../tools/web/src/dom.js";
import { KINDS, KIND_SYMBOL, coreModifier, edgeLabels, fromDisplay, indexOf, tileOf, toDisplay, viewTurn } from "./logic.js";
export class Board {
    app;
    model;
    el;
    grid;
    units;
    overlay;
    top;
    bottom;
    left;
    right;
    cells = [];
    pieces = new Map();
    builtSize = 0;
    builtTurn = 0;
    drag = null;
    dragged = false; // the click that follows a drag is not a click
    focusAt = 0;
    constructor(app, model) {
        this.app = app;
        this.model = model;
        this.top = h("div", { class: "coords coords-top", attrs: { "aria-hidden": "true" } });
        this.bottom = h("div", { class: "coords coords-bottom", attrs: { "aria-hidden": "true" } });
        this.left = h("div", { class: "coords coords-left", attrs: { "aria-hidden": "true" } });
        this.right = h("div", { class: "coords coords-right", attrs: { "aria-hidden": "true" } });
        this.grid = h("div", { class: "grid", attrs: { role: "grid", "aria-label": "Board" } });
        this.units = h("div", { class: "units" });
        this.overlay = s("svg", { class: "overlay", attrs: { "aria-hidden": "true", preserveAspectRatio: "none" } });
        const frame = h("div", { class: "board-inner" }, this.grid, this.overlay, this.units);
        this.el = h("div", { class: "board-wrap" }, this.top, this.bottom, this.left, this.right, frame);
    }
    get turn() { return viewTurn(this.app.viewer, this.app.shared); }
    display(index) {
        const { row, col } = tileOf(this.app.size, index);
        return toDisplay(this.app.size, this.turn, row, col);
    }
    fromDisplay(row, col) {
        const t = fromDisplay(this.app.size, this.turn, row, col);
        return indexOf(this.app.size, t.row, t.col);
    }
    // ------------------------------------------------------------------------------------------------------------------------------------ building
    build() {
        const size = this.app.size;
        const model = this.model;
        this.builtSize = size;
        this.builtTurn = this.turn;
        this.grid.dataset["turn"] = String(this.turn);
        this.cells = [];
        this.pieces.clear();
        this.units.replaceChildren();
        this.grid.replaceChildren();
        this.el.style.setProperty("--n", String(size));
        this.overlay.setAttribute("viewBox", `0 0 ${size} ${size}`);
        this.overlay.replaceChildren(s("defs", {}, ...["p0", "p1", "hint"].map((k) => s("marker", { attrs: { id: `head-${k}`, viewBox: "0 0 6 6", refX: 5, refY: 3, markerWidth: 4, markerHeight: 4, orient: "auto-start-reverse" } }, s("path", { class: `head ${k}`, attrs: { d: "M0 0 L6 3 L0 6 z" } })))));
        for (let r = 0; r < size; r++) {
            const row = h("div", { class: "row-of-cells", attrs: { role: "row" } });
            for (let c = 0; c < size; c++) {
                const tile = this.fromDisplay(r, c);
                const mod = coreModifier(size, tile);
                const homeRow = tileOf(size, tile).row;
                const rows = this.app.match?.rules.deploymentRows ?? 1;
                const home = homeRow < rows ? ` home-0${homeRow === 0 ? " outer" : ""}` : homeRow >= size - rows ? ` home-1${homeRow === size - 1 ? " outer" : ""}` : "";
                const cell = h("button", {
                    class: `cell${(r + c) % 2 ? " alt" : ""}${mod ? " core" : ""}${mod === 2 ? " centre" : ""}${home}`, type: "button", tabIndex: -1,
                    attrs: { role: "gridcell" }, data: { tile: String(tile) },
                    on: {
                        click: () => model.tileClick(tile),
                        keydown: (event) => this.keyNav(event, r, c),
                        focus: () => { this.focusAt = r * size + c; },
                        contextmenu: (event) => { event.preventDefault(); model.unplan(tile); },
                    },
                });
                row.appendChild(cell);
                this.cells.push(cell);
            }
            this.grid.appendChild(row);
        }
        this.cells[this.focusAt < this.cells.length ? this.focusAt : 0]?.setAttribute("tabindex", "0");
        for (const el of [this.top, this.bottom])
            el.replaceChildren(...edgeLabels(size, this.turn, "col").map((t) => h("span", { text: t })));
        for (const el of [this.left, this.right])
            el.replaceChildren(...edgeLabels(size, this.turn, "row").map((t) => h("span", { text: t })));
    }
    pieceEl(piece) {
        let el = this.pieces.get(piece.id);
        if (el)
            return el;
        const model = this.model;
        const dot = h("span", { class: "dot", text: KIND_SYMBOL[piece.kind] });
        el = h("div", {
            class: `piece p${piece.side} ${piece.kind}`, data: { id: piece.id },
            on: {
                click: (event) => { event.stopPropagation(); if (this.dragged) {
                    this.dragged = false;
                    return;
                } const at = model.tiles.size ? [...model.tiles.entries()].find(([, p]) => p.id === piece.id)?.[0] : undefined; if (at !== undefined)
                    model.tileClick(at); },
                pointerdown: (event) => {
                    this.dragged = false;
                    if (event.button !== 0 || !event.isPrimary || !this.app.canInteract || this.app.viewer !== piece.side)
                        return;
                    event.currentTarget.setPointerCapture(event.pointerId);
                    this.drag = { id: piece.id, pointer: event.pointerId, x: event.clientX, y: event.clientY, moved: false };
                },
                pointermove: (event) => this.dragMove(event),
                pointerup: (event) => this.dragEnd(event, true),
                pointercancel: (event) => this.dragEnd(event, false),
                contextmenu: (event) => { event.preventDefault(); this.app.draft.remove(piece.id); this.app.changed(); },
            },
        }, h("span", { class: "ring" }, dot));
        this.units.appendChild(el);
        this.pieces.set(piece.id, el);
        return el;
    }
    /** Dragging uses pointer events, so it is the same for a mouse, a pen and a finger. */
    dragMove(event) {
        const d = this.drag;
        const el = d ? this.pieces.get(d.id) : undefined;
        if (!d || !el || event.pointerId !== d.pointer)
            return;
        const dx = event.clientX - d.x, dy = event.clientY - d.y;
        if (!d.moved) {
            if (Math.hypot(dx, dy) < 6)
                return;
            d.moved = true;
            el.classList.add("dragging");
            this.app.selected = d.id;
            this.refreshCells();
        }
        el.style.translate = `${dx}px ${dy}px`;
        const over = this.tileAt(event.clientX, event.clientY);
        for (const cell of this.cells)
            cell.classList.toggle("over", over !== null && Number(cell.dataset["tile"]) === over && this.model.droppable(over));
    }
    dragEnd(event, dropped) {
        const d = this.drag;
        if (!d || event.pointerId !== d.pointer)
            return;
        this.drag = null;
        if (!d.moved)
            return;
        this.dragged = true;
        window.setTimeout(() => { this.dragged = false; }, 0);
        const el = this.pieces.get(d.id);
        el?.classList.remove("dragging");
        el?.style.removeProperty("translate");
        for (const cell of this.cells)
            cell.classList.remove("over");
        const tile = dropped ? this.tileAt(event.clientX, event.clientY) : null;
        if (tile === null || !this.app.canInteract) {
            this.app.selected = null;
            this.app.changed();
            return;
        }
        this.model.drop(d.id, tile);
    }
    /** The tile under a point of the window. */
    tileAt(x, y) {
        const box = this.grid.getBoundingClientRect(), size = this.app.size;
        const row = Math.floor(((y - box.top) / box.height) * size), col = Math.floor(((x - box.left) / box.width) * size);
        return row >= 0 && col >= 0 && row < size && col < size ? this.fromDisplay(row, col) : null;
    }
    keyNav(event, r, c) {
        const size = this.app.size;
        const move = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] };
        const delta = move[event.key];
        if (delta) {
            event.preventDefault();
            const nr = Math.min(size - 1, Math.max(0, r + delta[0]));
            const nc = Math.min(size - 1, Math.max(0, c + delta[1]));
            const next = this.cells[nr * size + nc];
            if (next) {
                this.cells[this.focusAt]?.setAttribute("tabindex", "-1");
                next.setAttribute("tabindex", "0");
                next.focus();
            }
        }
        else if (event.key === "Delete" || event.key === "Backspace")
            this.model.unplan(this.fromDisplay(r, c));
    }
    // ------------------------------------------------------------------------------------------------------------------------------------ drawing
    /** Everything that depends on the current selection (tile highlights), cheap enough to call on its own. */
    refreshCells() {
        const marks = this.model.marks();
        for (const cell of this.cells) {
            const tile = Number(cell.dataset["tile"]);
            const m = marks.get(tile);
            cell.classList.toggle("reach", !!m?.reach);
            cell.classList.toggle("reach-enemy", !!m?.reach && !!m.enemy);
            cell.classList.toggle("reach-friend", !!m?.reach && !!m.friend);
            cell.classList.toggle("reach-far", !!m?.reach && !!m.far);
            cell.classList.toggle("dest", !!m?.dest);
            cell.classList.toggle("threat", !!m?.threat);
            cell.classList.toggle("from", !!m?.from);
            cell.classList.toggle("holder", !!m?.holder);
            if (m?.dest)
                cell.dataset["slot"] = String(m.dest);
            else
                delete cell.dataset["slot"];
            cell.setAttribute("aria-label", this.model.words(tile, m));
        }
    }
    update() {
        const app = this.app;
        if (!app.match) {
            this.el.classList.add("empty");
            return;
        }
        this.el.classList.remove("empty");
        if (this.builtSize !== app.size || this.builtTurn !== this.turn)
            this.build();
        const shown = this.model.sync();
        const selecting = app.canInteract;
        for (const piece of shown) {
            const el = this.pieceEl(piece);
            const gone = piece.tile < 0;
            el.classList.toggle("gone", gone);
            if (!gone) {
                const { row, col } = this.display(piece.tile);
                el.style.setProperty("--r", String(row));
                el.style.setProperty("--c", String(col));
            }
            if (el.dataset["kind"] !== piece.kind) { // an army being chosen changes what a piece is
                el.classList.remove(...KINDS);
                el.classList.add(piece.kind);
                el.dataset["kind"] = piece.kind;
                const dot = el.querySelector(".dot");
                if (dot)
                    dot.textContent = KIND_SYMBOL[piece.kind];
            }
            const own = app.viewer !== null && piece.side === app.viewer;
            const planned = own && app.canPlan && app.draft.has(piece.id);
            el.classList.toggle("own", own);
            el.classList.toggle("selected", app.selected === piece.id);
            el.classList.toggle("planned", planned);
            el.classList.toggle("pickable", selecting && own && !gone);
            el.setAttribute("aria-hidden", "true");
        }
        this.refreshCells();
        this.drawArrows(this.model.arrows());
    }
    drawArrows(arrows) {
        const defs = this.overlay.querySelector("defs");
        this.overlay.replaceChildren(...(defs ? [defs] : []));
        for (const a of arrows) {
            const f = this.display(a.from);
            const t = this.display(a.to);
            const x1 = f.col + 0.5, y1 = f.row + 0.5, x2 = t.col + 0.5, y2 = t.row + 0.5;
            const len = Math.hypot(x2 - x1, y2 - y1) || 1;
            const sx = x1 + ((x2 - x1) / len) * 0.3, sy = y1 + ((y2 - y1) / len) * 0.3;
            const ex = x2 - ((x2 - x1) / len) * 0.3, ey = y2 - ((y2 - y1) / len) * 0.3;
            const hint = a.state === "revealed";
            const kind = hint ? "hint" : `p${a.side}`;
            const failed = a.outcome && a.outcome !== "moved";
            this.overlay.appendChild(s("line", { class: `arrow-case ${a.state}`, attrs: { x1: sx, y1: sy, x2: ex, y2: ey } }));
            this.overlay.appendChild(s("line", { class: `arrow ${kind} ${a.state}${failed ? " failed" : ""}`, attrs: { x1: sx, y1: sy, x2: ex, y2: ey, "marker-end": `url(#head-${kind})` } }));
            const mx = (x1 + x2) / 2, my = (y1 + y2) / 2; // the slot number: on a disc for Player 1, on a square for Player 2
            this.overlay.appendChild(a.side === 0 || hint ? s("circle", { class: `slot-badge ${kind} ${a.state}`, attrs: { cx: mx, cy: my, r: 0.19 } })
                : s("rect", { class: `slot-badge ${kind} ${a.state}`, attrs: { x: mx - 0.17, y: my - 0.17, width: 0.34, height: 0.34 } }));
            const label = s("text", { class: `slot-label ${kind}`, attrs: { x: mx, y: my + 0.095, "text-anchor": "middle" } });
            label.textContent = String(a.slot + 1);
            this.overlay.appendChild(label);
        }
    }
}
