/** The page around a match: header, two columns, the board (flat or 3D) and the timeline, redrawn whenever the state changes. The local game, a player's device and the hosting
 *  screen use this same shell and the same board; they differ in the state behind it (``App``, ``PlayerTable``, ``HostTable``) and in what their columns say. */
import { h } from "../../../tools/web/src/dom.js";
import { applyAppearance, normaliseAppearance } from "../../../tools/web/src/theme.js";
import { toast } from "../../../tools/web/src/ui.js";
import type { App } from "./app.js";
import { Board } from "./board.js";
import { Board3D } from "./board3d.js";
import { BoardModel } from "./board-model.js";
import { applyPlayerColors, pageTheme } from "./colors.js";
import { boardSwitches, redraw } from "./panels.js";
import { Timeline } from "./timeline.js";

export interface Parts {
  header: (root: HTMLElement) => void;
  left: (root: HTMLElement) => void;
  right: (root: HTMLElement) => void;
  /** What stands in front of the board (a lobby, or why there is nothing to see), or null. */
  cover?: () => HTMLElement | null;
  /** What stays at the bottom of a small screen while the rest scrolls, or null when there is nothing to do. */
  dock?: () => HTMLElement[] | null;
  /** Extra class of the page: "table" for a player's device, "hosting" for the shared screen. */
  kind?: string;
  labels: { left: string; right: string };
}
export interface Mounted { dispose(): void }

const systemLight = window.matchMedia("(prefers-color-scheme: light)");
let shownAppearance = "";
/** Theme, text size, motion and the players' colours, from the preferences of this device. */
export function dress(prefs: Record<string, unknown>, boardStyle: "dark" | "rulebook"): void {
  const next = normaliseAppearance({ theme: prefs["theme"] as never, scale: typeof prefs["scale"] === "number" ? prefs["scale"] : 1, motion: prefs["motion"] as never });
  const theme = pageTheme(next.theme, systemLight.matches);
  const key = JSON.stringify([next, boardStyle, theme]);
  if (key === shownAppearance) return;
  shownAppearance = key;
  applyAppearance(next, "soft");
  applyPlayerColors(boardStyle, theme);
}

/** Redrawing replaces buttons. If news arrives between pressing and letting go, the button under the finger would vanish and the click with it, so a panel that is being
 *  pressed is redrawn when the pointer is up again. Returns the guarded ``draw`` for the panel ``el``. */
export function steady(el: HTMLElement, draw: () => void): () => void {
  let held = false, late = false;
  el.addEventListener("pointerdown", () => {
    held = true;
    const up = new AbortController();
    const release = (): void => { up.abort(); window.setTimeout(() => { held = false; if (late) { late = false; draw(); } }, 0); };          // after the click event
    for (const name of ["pointerup", "pointercancel"]) window.addEventListener(name, release, { signal: up.signal, capture: true });
  });
  return () => { if (held) late = true; else draw(); };
}

export function mount(app: App, parts: Parts): Mounted {
  const root = document.getElementById("root");
  if (!root) throw new Error("Missing #root");
  const header = h("header", { class: "top glass" });
  const left = h("aside", { class: "col left glass", attrs: { "aria-label": parts.labels.left } });
  const right = h("aside", { class: "col right glass", attrs: { "aria-label": parts.labels.right } });
  const model = new BoardModel(app);
  const board = new Board(app, model);
  const board3d = new Board3D(app, model, { failed: (reason) => { app.view3dFailed = reason; toast(`The 3D board is not available (${reason}). Showing the flat board.`, { kind: "error" }); app.changed(); } });
  const timeline = new Timeline(app);
  const viewbar = h("div", { class: "viewbar-host" });
  const cover = h("div", { class: "cover", hidden: true });
  const stage = h("section", { class: "stage", attrs: { "aria-label": "Board" } }, viewbar, board.el, board3d.el, cover);
  const dock = h("section", { class: "dock glass", hidden: true, attrs: { "aria-label": "Send your turn" } });
  root.replaceChildren(h("div", { class: `app${parts.kind ? ` ${parts.kind}` : ""}` }, header, h("main", { class: "main" }, left, stage, right), timeline.el, parts.dock ? dock : null));

  let barShown = "";
  const drawHeader = steady(header, () => parts.header(header)), drawLeft = steady(left, () => parts.left(left)), drawRight = steady(right, () => parts.right(right));
  let front: HTMLElement | null = null;
  const drawCover = steady(cover, () => cover.replaceChildren(...(front ? [front] : [])));
  let docked: HTMLElement[] = [];
  const drawDock = steady(dock, () => redraw(dock, docked));
  const drawTimeline = steady(timeline.el, () => timeline.update());
  const render = (): void => {
    dress(app.prefs, app.boardStyle);
    drawHeader();
    drawLeft();
    drawRight();
    right.classList.toggle("hidden", app.sidebarHidden);
    const three = app.view === "3d";
    document.body.dataset["board"] = app.boardStyle;
    document.body.dataset["view"] = app.view;
    board.el.hidden = three;
    const barKey = `${app.view}/${app.boardStyle}/${app.webgl}`;
    if (barKey !== barShown) { barShown = barKey; viewbar.replaceChildren(boardSwitches(app, board3d)); }
    front = parts.cover?.() ?? null;
    cover.hidden = front === null;
    drawCover();
    const bar = parts.dock?.() ?? null;
    dock.hidden = bar === null;
    docked = bar ?? [];
    drawDock();
    board3d.update();
    if (!three) board.update();
    drawTimeline();
    document.body.classList.toggle("side-hidden", app.sidebarHidden);
  };
  const off = app.subscribe(render);
  systemLight.addEventListener("change", render);
  render();
  return { dispose: () => { off(); systemLight.removeEventListener("change", render); board3d.dispose(); model.dispose(); root.replaceChildren(); } };
}
