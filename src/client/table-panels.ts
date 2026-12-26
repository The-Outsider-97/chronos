/** The columns, header and dialogs of a multiplayer match, for a player's or spectator's device and (the shared parts) for the hosting screen. The board, the timeline, the
 *  deployment editor and the plan controls are the local game's own (``panels.ts``). */
import { h } from "../../../tools/web/src/dom.js";
import { openDialog, type DialogHandle } from "../../../tools/web/src/ui.js";
import { choiceDialog, outcomeTitle, resultRows } from "./dialogs.js";
import { deploymentCards, displaySettings, finishColumn, headerRow, panelButton, planCards, planDock, playerTag, redraw, statusCards } from "./panels.js";
import type { Parts } from "./shell.js";
import type { PlayerTable, Table } from "./table.js";
import { PAUSE_TEXT, banner, clock, configLines, seatKindText, seatName } from "./table-logic.js";
import type { Side } from "./types.js";

/** Elements that show a time left are updated on their own every second, without redrawing the page. */
export function countdown(until: () => number | null, before = ""): HTMLElement {
  const el = h("span", { class: "countdown" });
  const show = (): void => { const left = until(); el.textContent = left === null ? "" : `${before}${clock(left)}`; el.classList.toggle("short", left !== null && left < 15000); };
  show();
  const timer = window.setInterval(() => { if (el.isConnected) show(); else if (el.dataset["seen"]) window.clearInterval(timer); el.dataset["seen"] = "1"; }, 1000);
  return el;
}

export function tableHeader(table: Table, root: HTMLElement, buttons: Array<HTMLElement | null>): void {
  const m = table.match, pb = table.playback;
  const watching = pb ? `SLOT ${Math.max(1, pb.frame)} / ${pb.record.slots.length}` : null;
  const now = banner(table.room, table.you, table.online, watching, m?.board.turn ?? 1, m?.board.suddenDeath ?? false);
  if (table.stage === "complete" && !watching && m?.outcome) { now.turn = m.outcome.winner === null ? "DRAW" : `${seatName(table.room?.seats[m.outcome.winner], m.outcome.winner)} WINS`; now.side = m.outcome.winner; }
  headerRow(table, root, now, buttons, table.online && !watching && table.room?.deadline ? countdown(() => table.timeLeft()) : null);
}

/** Both seats with what everybody may know about them: who, whether they are here, and whether they have handed in their decision. Never what the decision is. */
export function seatRows(table: Table): HTMLElement {
  const room = table.room;
  if (!room) return h("div");
  const live = room.stage !== "lobby" && room.stage !== "complete";
  return h("ul", { class: "seatlist" }, ([0, 1] as Side[]).map((s) => {
    const seat = room.seats[s];
    const state = !seat.taken ? "empty" : seat.autopilot ? "computer is playing" : !seat.connected ? "away" : room.stage === "lobby" ? (seat.ready ? "ready" : "not ready")
      : ["deployment", "planning", "choice"].includes(room.stage) ? (seat.committed ? "locked in" : "deciding") : live ? "watching the turn" : "here";
    const good = seat.taken && seat.connected && (room.stage === "lobby" ? seat.ready : seat.committed || !live);
    return h("li", { class: `seat-row p${s}` }, playerTag(table, s, `P${s + 1} ${seatName(seat, s)}`), h("span", { class: `state${good ? " good" : !seat.taken || !seat.connected ? " bad" : ""}`, text: `${good ? "✓ " : ""}${state}` }));
  }));
}

export function newsCard(table: Table): HTMLElement {
  const lines = table.lines.slice(-8).reverse();
  return h("section", { class: "card flat" }, h("h3", { class: "cap-title", text: "What happened" }),
    lines.length ? h("ul", { class: "newslist" }, lines.map((l) => h("li", { class: l.side === null ? "" : `of-player p${l.side}` },
      h("time", { class: "muted", text: new Date(l.at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) }), h("span", { text: l.text })))) : h("p", { class: "small muted", text: "Nothing yet." }));
}

/** What is wrong right now, if anything: no connection, a pause. */
export function noticeCards(table: Table): HTMLElement[] {
  const out: HTMLElement[] = [];
  if (!table.online) out.push(h("div", { class: "notice warn", attrs: { role: "alert" } }, h("p", { class: "small", text: "The connection to the host was lost. Trying again. Your seat is kept, and what you have not sent yet stays on this device." })));
  if (table.room?.paused) out.push(h("div", { class: "notice warn", attrs: { role: "status" } }, h("p", { class: "small", text: PAUSE_TEXT[table.room.paused.reason] ?? "The match is paused." })));
  return out;
}
export function configCard(table: Table): HTMLElement | null {
  const room = table.room;
  return room ? h("section", { class: "card flat" }, h("h3", { class: "cap-title", text: "Match settings (set by the host)" }), h("ul", { class: "plain" }, configLines(room.config).map((t) => h("li", { text: t }))),
    h("p", { class: "small muted", text: `Player 1: ${seatKindText(room.config.seats[0])}. Player 2: ${seatKindText(room.config.seats[1])}.` })) : null;
}

/** The dialogs a table opens by itself. */
export function tableDialogs(table: Table, over: () => Array<{ label: string; kind?: "primary"; run: () => true }>): void {
  let choosing: DialogHandle<"continue" | "stop"> | null = null;
  table.onChoiceNeeded = () => { choosing?.close(); choosing = choiceDialog(table); };
  table.onChoiceOver = () => { const open = choosing; choosing = null; open?.close(); };
  table.onGameOver = () => {
    if (!table.match?.outcome) return;
    openDialog<boolean>({ title: outcomeTitle(table), eyebrow: "Match over", size: "narrow", noCancel: true, body: h("div", { css: { display: "grid", gap: ".7rem" } }, ...resultRows(table)),
      actions: [{ label: "Review", run: () => { table.setReview(Math.max(0, table.history.length - 1)); return true; } }, ...over()] });
  };
}

// ------------------------------------------------------------------------------------------------------------------------------------ a player's or spectator's device
export function playerParts(table: PlayerTable): Parts {
  tableDialogs(table, () => [{ label: "Close", kind: "primary", run: () => true }]);
  return {
    kind: "table", labels: { left: "Your army and orders", right: "Match settings and appearance" },
    header: (root) => tableHeader(table, root, [panelButton(table)]),
    left: (root) => playerColumn(table, root),
    right: (root) => { const kept = root.scrollTop; redraw(root, [configCard(table), h("section", { class: "card flat settings" }, h("h3", { class: "cap-title", text: "This device" }), displaySettings(table)), leaveCard(table)]); root.scrollTop = kept; },
    cover: () => playerCover(table),
    dock: () => table.viewer !== null && table.match && table.stage !== "deployment" && table.stage !== "complete" && table.match.phase !== "over" ? planDock(table) : null,
  };
}

function youCard(table: PlayerTable): HTMLElement {
  const you = table.you;
  const side = you?.seat ?? null;
  return h("section", { class: `card flat you${side === null ? "" : ` p${side}`}` }, h("h3", { class: "cap-title", text: side === null ? "You are watching" : "You" }),
    side === null ? h("p", { class: "small", text: `${you?.name ?? ""} (spectator). You see only what both sides have revealed.` }) : h("p", {}, playerTag(table, side, `Player ${side + 1} ${you?.name ?? ""}`)),
    h("p", { class: "small muted", text: `Room ${table.room?.pin ?? ""} · ${table.online ? "connected" : "no connection"}${table.room?.spectators ? ` · ${table.room.spectators} watching` : ""}` }), seatRows(table));
}

function playerColumn(table: PlayerTable, root: HTMLElement): void {
  const m = table.match;
  const blocks = [...noticeCards(table), youCard(table)];
  if (m && table.viewer !== null) {
    if (table.stage === "deployment") {
      if (m.deployment?.confirmed[table.viewer]) blocks.push(h("section", { class: "card flat" }, h("h3", { class: "cap-title", text: "Deployment confirmed" }), h("p", { class: "small", text: "Your army is locked in and stays hidden from the other player until the match reveals it." })));
      else blocks.push(...deploymentCards(table));
    } else if (table.stage !== "complete" && m.phase !== "over") {
      if (m.concealed?.length) blocks.push(h("p", { class: "small plan-feedback", text: "Blind first turn: you see only your own army. Move as if any tile near the enemy's home could be taken." }));
      blocks.push(...planCards(table, table.room?.config.advice === true));
    }
  }
  if (m) blocks.push(...statusCards(table));
  blocks.push(newsCard(table));
  finishColumn(table, root, blocks);
}

function playerCover(table: PlayerTable): HTMLElement | null {
  const room = table.room;
  if (room && table.match) {
    return table.viewer === null && table.stage === "deployment" ? h("div", { class: "card cover-card" }, h("h2", { text: "Secret deployment" }), h("p", { text: "Both players are arranging their armies in secret." }), seatRows(table))
      : table.viewer === null && !table.playing && table.match.concealed?.length ? h("div", { class: "card cover-card" }, h("h2", { text: "Blind first turn" }), h("p", { text: "The armies appear when the first turn is resolved." }), seatRows(table)) : null;
  }
  const you = table.you, side = you?.seat ?? null;
  return h("div", { class: "card cover-card" },
    h("h2", { text: side === null ? "You are in" : "You have a seat" }),
    side === null ? h("p", { text: you?.role === "spectator" ? "You will see the match when it starts." : "The host has not given you a seat yet." }) : h("p", { class: "big" }, playerTag(table, side, `Player ${side + 1} · ${you?.name ?? ""}`)),
    seatRows(table),
    side === null ? null : h("button", { class: `btn${you?.ready ? "" : " primary"} big`, type: "button", disabled: table.busy || !table.online, text: you?.ready ? "Not ready after all" : "I am ready", on: { click: () => void table.setReady(!you?.ready) } }),
    h("p", { class: "small muted", text: side !== null && you?.ready ? "The match starts when the host starts it." : side !== null ? "Look at the settings, then say that you are ready." : "Keep this page open." }));
}

function leaveCard(table: PlayerTable): HTMLElement {
  const playing = table.viewer !== null && !!table.match && table.match.phase !== "over";
  return h("section", { class: "card flat" }, h("button", { class: "btn danger", type: "button", text: "Leave this room", on: { click: () => {
    openDialog<boolean>({ title: "Leave this room?", size: "narrow", cancelLabel: "Stay", body: h("p", { text: playing ? "Your seat becomes empty and the match pauses. To come back you must join with the PIN again and the host must give you the seat." : "To come back you must join with the PIN again." }),
      actions: [{ label: "Leave", kind: "danger", run: () => { void table.leaveTable(); return true; } }] });
  } } }));
}
