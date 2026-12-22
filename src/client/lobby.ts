/** Hosting: the dialog with the match settings and the lobby (PIN, address, QR code, who may come in), and the administration beside the shared board. Everything here goes to
 *  the local server; none of it exists on the address the players use. */
import { h, labelled, s } from "../../../tools/web/src/dom.js";
import { confirmDialog, copyText, openDialog, toast, type DialogHandle } from "../../../tools/web/src/ui.js";
import { ApiError, rooms } from "./api.js";
import type { App } from "./app.js";
import { displaySettings, finishColumn, panelButton, playerTag, redraw, statusCards } from "./panels.js";
import { steady, type Parts } from "./shell.js";
import { configCard, countdown, newsCard, noticeCards, seatRows, tableDialogs, tableHeader } from "./table-panels.js";
import { secondsText, seatName } from "./table-logic.js";
import { HostTable } from "./table.js";
import type { Bootstrap, InternetView, NetworkAddress, NetworkView, Overview, Person, RoomConfig, SeatConfig, SentinelView, Side, SyncAnswer } from "./types.js";

const TIMES = [0, 30, 60, 90, 120, 180, 300, 600];
const GRACES = [15, 30, 60, 120, 300];
const TIMEOUTS: Record<string, string> = { wait: "Keep waiting", assist: "The computer decides that once", forfeit: "The late player loses" };
const LEAVES: Record<string, string> = { pause: "Pause the match", forfeit: "The absent player loses", takeover: "The computer plays until they return" };
const say = (error: unknown): string => error instanceof ApiError ? error.friendly : error instanceof Error ? error.message : String(error);

const button = (text: string, run: () => void, kind = "", more: { disabled?: boolean; title?: string } = {}): HTMLButtonElement =>
  h("button", { class: `btn${kind ? ` ${kind}` : ""}`, type: "button", text, disabled: more.disabled ?? false, attrs: { title: more.title }, on: { click: run } });
function choose(options: Array<[string, string]>, current: string): HTMLSelectElement {
  return h("select", { class: "input" }, options.map(([value, text]) => h("option", { value, text, selected: value === current })));
}
const tick = (label: string, on: boolean, hint = ""): { box: HTMLInputElement; row: HTMLElement } => {
  const box = h("input", { type: "checkbox", checked: on });
  return { box, row: h("label", { class: "switch" }, box, h("span", { text: label }), hint ? h("small", { class: "muted", text: hint }) : null) };
};

// ------------------------------------------------------------------------------------------------------------------------------------ the settings form
interface Form { el: HTMLElement; value: () => Partial<RoomConfig> }
function configForm(boot: Bootstrap, c: RoomConfig): Form {
  const size = choose(boot.boards.map((b) => [String(b.size), `${b.size} × ${b.size} (${b.capacity} pieces each)`]), String(c.rules.size));
  const slots = choose((boot.rules.movementLimits ?? [3, 4, 5, 6]).map((n) => [String(n), `${n} slots`]), String(c.rules.movesPerTurn));
  const delays = tick("Tactical delays", c.rules.tacticalDelays, "One empty slot before a later movement.");
  const cavalry = tick("Cavalry", c.rules.cavalry, "13 × 13 and 15 × 15 boards only.");
  const onBoard = (): void => { const ok = boot.boards.find((b) => String(b.size) === size.value)?.cavalry === true; cavalry.box.disabled = !ok; if (!ok) cavalry.box.checked = false; };
  size.addEventListener("change", onBoard);
  onBoard();
  const points = h("input", { class: "input", type: "number", min: "1", max: "40", value: String(c.rules.winPoints) });
  const turns = h("input", { class: "input", type: "number", min: "4", max: "400", value: String(c.rules.maxTurns) });
  const who: Array<[string, string]> = [["player", "A player"], ...(boot.slai.available ? [["slai", "SLAI"] as [string, string]] : []), ...boot.npcLevels.map((l): [string, string] => [`npc:${l.key}`, `Scripted: ${l.label}`])];
  const seats = c.seats.map((seat) => choose(who, seat.kind === "npc" ? `npc:${seat.level ?? "veteran"}` : seat.kind)) as [HTMLSelectElement, HTMLSelectElement];
  const times = (now: number, list = TIMES): Array<[string, string]> => [...new Set([...list, now])].sort((a, b) => a - b).map((n) => [String(n), n === 0 ? "No limit" : secondsText(n)]);
  const deployment = choose(times(c.timers.deployment), String(c.timers.deployment)), planning = choose(times(c.timers.planning), String(c.timers.planning)), choice = choose(times(c.timers.choice), String(c.timers.choice));
  const late = choose(Object.entries(TIMEOUTS), c.onTimeout), grace = choose(times(c.graceSeconds, GRACES), String(c.graceSeconds)), away = choose(Object.entries(LEAVES), c.onDisconnect);
  const spectators = tick("Spectators may join", c.spectators, "They see only what both sides have revealed.");
  const advice = tick("Players may ask SLAI for advice", c.advice, boot.slai.available ? "Off by default between people." : "SLAI is not available here.");
  if (!boot.slai.available) advice.box.disabled = true;
  const seatOf = (value: string): SeatConfig => value.startsWith("npc:") ? { kind: "npc", level: value.slice(4) } : { kind: value as "player" | "slai" };
  return {
    el: h("div", { class: "config-form" },
      h("fieldset", {}, h("legend", { text: "Match" }), h("div", { class: "form-grid" }, labelled("Board size", size), labelled("Movement slots per turn", slots)), delays.row, cavalry.row),
      h("fieldset", {}, h("legend", { text: "Seats" }), h("div", { class: "form-grid" }, labelled("Player 1", seats[0]), labelled("Player 2", seats[1])), spectators.row),
      h("fieldset", {}, h("legend", { text: "Time limits" }), h("div", { class: "form-grid" }, labelled("Deployment", deployment), labelled("Planning a turn", planning), labelled("Secret choice", choice), labelled("When time is up", late))),
      h("details", {}, h("summary", { text: "More rules: victory, absent players, advice" }),
        h("div", { class: "form-grid" }, labelled("Core points to win", points), labelled("Turn limit", turns), labelled("A player may be away for", grace), labelled("After that", away)), advice.row)),
    value: () => ({
      rules: { size: Number(size.value), movesPerTurn: Number(slots.value), tacticalDelays: delays.box.checked, cavalry: cavalry.box.checked, winPoints: Number(points.value), maxTurns: Number(turns.value) },
      seats: [seatOf(seats[0].value), seatOf(seats[1].value)], timers: { deployment: Number(deployment.value), planning: Number(planning.value), choice: Number(choice.value) },
      onTimeout: late.value as RoomConfig["onTimeout"], graceSeconds: Number(grace.value), onDisconnect: away.value as RoomConfig["onDisconnect"], spectators: spectators.box.checked, advice: advice.box.checked,
    }),
  };
}

const addressText = (a: NetworkAddress): string => `${a.address} (${a.interface || "network"}${a.kind === "virtual" ? ", virtual: usually not reachable" : a.kind === "wireless" ? ", Wi-Fi" : ""}${a.default ? ", recommended" : ""})`;

// ------------------------------------------------------------------------------------------------------------------------------------ the dialog
/** Everything about hosting starts here: settings, then the lobby in the same dialog. ``hosted`` receives the room once it is open. */
export async function multiplayerDialog(app: App, hosted: (table: HostTable, first: SyncAnswer) => void): Promise<void> {
  let overview: Overview;
  try { overview = await rooms.overview(); } catch (error) { app.fail(error); return; }
  const error = h("p", { class: "gate-note error", attrs: { role: "alert" } });
  const form = configForm(app.boot, overview.defaults);
  const addresses = overview.network?.addresses ?? [];
  const inUse = overview.network?.open ? overview.network.address : undefined;
  const address = choose(addresses.map((a) => [a.address, addressText(a)]), inUse ?? addresses[0]?.address ?? "");
  address.disabled = !!inUse;
  const attempt = async (work: () => Promise<SyncAnswer>): Promise<true | undefined> => {
    error.textContent = "";
    try {
      const first = await work();
      if (!first.admin) throw new Error("The room could not be opened.");
      const table = new HostTable(first.admin.id, app.boot, app.prefs);
      window.setTimeout(() => { hosted(table, first); }, 0);
      return true;
    } catch (problem) { error.textContent = say(problem); error.scrollIntoView({ block: "nearest" }); return undefined; }
  };
  let dialog: DialogHandle<boolean> | null = null;
  const enter = (work: () => Promise<SyncAnswer>) => (): void => { void attempt(work).then((done) => { if (done) dialog?.close(true); }); };
  const saved = [
    ...overview.rooms.map((r) => ({ id: r.id, text: `Open now: ${r.size} × ${r.size}, ${r.stage}${r.names.length ? `, ${r.names.join(" and ")}` : ""}`, go: "Return to it", work: () => rooms.recover(r.id) })),
    ...overview.recoverable.map((r) => ({ id: r.id, text: `Interrupted ${new Date(r.updated * 1000).toLocaleString()}: ${r.names.join(" and ") || "no players"}${r.size ? `, ${r.size} × ${r.size}` : ""}, ${r.stage ?? "unknown stage"}`, go: "Continue", work: () => rooms.recover(r.id, address.value || undefined) })),
  ];
  const list = h("ul", { class: "newslist" }, saved.map((r) => { const row: HTMLElement = h("li", { class: "saved-room" }, h("span", { class: "grow", text: r.text }), button(r.go, enter(r.work), "small"),
    button("End", () => { void rooms.end(r.id).then(() => row.remove()).catch((e: unknown) => { error.textContent = say(e); }); }, "small danger")); return row; }));
  dialog = openDialog<boolean>({
    title: "Host a multiplayer match", eyebrow: "Multiplayer", size: "wide", focus: () => form.el.querySelector("select"),
    body: h("div", { class: "host-dialog" },
      h("p", { class: "small", text: "Players join in the browser of their own phone, tablet or computer: on the same network, or from afar when you allow it in the lobby. They need no installation and no account. This screen becomes the shared battlefield." }),
      saved.length ? h("fieldset", {}, h("legend", { text: "Rooms" }), list) : null, form.el,
      h("fieldset", {}, h("legend", { text: "Network" }), addresses.length ? labelled("Address other devices use", address, { hint: "Chronos listens on this address only while a room is open." })
        : h("p", { class: "gate-note error", text: "This computer has no network connection other devices could use. Connect to Wi-Fi or a cable network and open this dialog again." }),
        h("p", { class: "small muted", text: "Traffic on the local network is not encrypted unless a certificate is configured. Host only on a network you trust." })), error),
    actions: [{ label: "Open the lobby", kind: "primary", run: () => attempt(() => rooms.create({ ...form.value(), ...(address.value ? { address: address.value } : {}) })) }],
  });
}

function settingsDialog(table: HostTable): void {
  const config = table.room?.config;
  if (!config) return;
  const form = configForm(table.boot, config);
  const error = h("p", { class: "gate-note error", attrs: { role: "alert" } });
  openDialog<boolean>({ title: "Match settings", eyebrow: "Multiplayer", size: "wide", body: h("div", { class: "host-dialog" }, form.el, h("p", { class: "small muted", text: "After a change every player has to say again that they are ready. The settings are fixed once the match starts." }), error),
    actions: [{ label: "Save", kind: "primary", run: async () => { try { await table.configure(form.value()); return true; } catch (problem) { error.textContent = say(problem); return undefined; } } }] });
}

/** The lobby as a dialog over the shared board; it follows the room and closes when the match starts. */
export function lobbyDialog(table: HostTable): void {
  const body = h("div", { class: "host-dialog" });
  const draw = steady(body, () => { if (table.stage !== "lobby" || !table.room) { dialog.close(); return; } redraw(body, [h("div", { class: "lobby" }, h("div", { class: "lobby-side" }, inviteCard(table), farCard(table)), h("div", { class: "lobby-side" }, peopleCard(table), startCard(table)))]); });
  const dialog = openDialog<boolean>({ title: "Match lobby", eyebrow: "Multiplayer", size: "wide", body, noCancel: true });
  const off = table.subscribe(draw);
  void dialog.result.then(off);
  draw();
}

// ------------------------------------------------------------------------------------------------------------------------------------ cards
/** The code as one path; the quiet zone of four modules that readers need is part of the picture. */
export function qrPicture(rows: string[], label: string): SVGSVGElement {
  const n = rows.length + 8;
  let d = "";
  rows.forEach((row, y) => { for (const run of row.matchAll(/1+/g)) d += `M${(run.index ?? 0) + 4} ${y + 4}h${run[0].length}v1h-${run[0].length}z`; });
  return s("svg", { class: "qr", attrs: { viewBox: `0 0 ${n} ${n}`, role: "img", "aria-label": label, "shape-rendering": "crispEdges" } }, s("rect", { attrs: { width: n, height: n, fill: "#ffffff" } }), s("path", { attrs: { d, fill: "#000000" } }));
}

function networkLines(net: NetworkView | null | undefined): HTMLElement {
  if (!net?.open) return h("p", { class: "gate-note error", text: "The network connection for players is closed." });
  const state = net.stillThere === false ? ["bad", "This computer no longer has that address: the network changed. End the room and continue it on the new address."]
    : net.answers === null || net.answers === undefined ? ["", "Checking the address ..."] : net.answers ? ["good", "The address answers on this computer."] : ["bad", "The address does not answer, not even here. Another program or the firewall blocks it."];
  return h("div", {},
    h("p", { class: "small" }, h("span", { class: `state ${state[0]}`, text: state[1] ?? "" })),
    h("p", { class: "small" }, h("span", { class: `state${net.visitors ? " good" : ""}`, text: net.visitors ? `✓ ${net.visitors} other device${net.visitors === 1 ? " has" : "s have"} reached it.` : "No other device has reached it yet." })),
    h("p", { class: "small muted", text: net.encrypted ? "The connection is encrypted." : "Not encrypted: others on this network could read the traffic." }),
    h("details", {}, h("summary", { text: "A device cannot connect?" }), h("ul", { class: "plain" }, [
      "Put the device on the same Wi-Fi or network as this computer. A guest network or mobile data does not work.",
      "Type the address exactly, with http:// and the number after the colon.",
      `If Windows asked about the firewall, allow Python on private networks. Otherwise allow incoming TCP port ${net.port ?? ""} for private networks in the firewall settings, and check that this network is set to private.`,
      "Some routers keep wireless devices apart (client isolation, AP isolation). Switch that off or use another network.",
      "A VPN on either device can hide the local network. Pause it while you play.",
    ].map((t) => h("li", { text: t })))));
}

const copyButton = (label: string, text: string, done: string): HTMLButtonElement =>
  button(label, () => { void copyText(text).then((ok) => toast(ok ? done : "Copying is not possible here.", { kind: ok ? "ok" : "error" })); }, "small");

function askInternet(table: HostTable): void {
  openDialog<boolean>({ title: "Let players join from afar?", eyebrow: "Multiplayer", body: h("div", { class: "host-dialog" },
    h("p", { text: "Chronos starts Cloudflare's program cloudflared, which opens an encrypted way from the internet to this room. You get a link to send to your players. They still need the PIN, and you still decide who gets a seat." }),
    h("ul", { class: "plain small" }, ["Only the players' page can be reached, not your saved games, settings or files.", "Cloudflare passes the traffic on and could technically read it. It gives no guarantee that the connection stays up.",
      "The link changes each time. It stops working when you close this way in, make a new PIN or close the room."].map((t) => h("li", { text: t })))),
    actions: [{ label: "Open it", kind: "primary", run: () => { void table.internet(true); return true; } }] });
}

/** The way in for players who are not on this network. */
function farCard(table: HostTable): HTMLElement {
  const far: InternetView = table.admin?.network?.internet ?? { state: "off", url: null, reason: null };
  const close = button("Close it", () => { void table.internet(false); }, "small danger", { disabled: table.busy, title: "The link stops working. Players from afar lose the connection." });
  const says = (kind: string, text: string): HTMLElement => h("p", { class: "small" }, h("span", { class: `state${kind}`, text }));
  return h("section", { class: "card flat invite far" }, h("h3", { class: "cap-title", text: "Players from afar" }),
    far.state === "open" && far.url ? h("div", {},
      h("div", { class: "invite-row" }, far.qr ? qrPicture(far.qr, "QR code of the link for players from afar") : null, h("div", {}, h("span", { class: "muted small", text: "Send this link, and the PIN separately" }), h("p", { class: "address small" }, h("b", { text: far.url })), h("div", { class: "actions" }, copyButton("Copy link", far.url, "Link copied."), close))),
      far.answers === true ? says(" good", "✓ The link works from the internet.") : far.answers === false ? says(" bad", "The link did not answer yet. It can take a few minutes; if it stays, close it and open it again.") : says("", "Checking the link ..."),
      says(far.visitors ? " good" : "", far.visitors ? `✓ ${far.visitors} device${far.visitors === 1 ? " has" : "s have"} used it.` : "Nobody has used it yet."), h("p", { class: "small muted", text: "Encrypted on the way to Cloudflare and from there to this computer." }))
      : far.state === "starting" ? h("div", {}, says("", "Opening the way in ... This takes some seconds."), h("div", { class: "actions" }, close))
      : h("div", {}, h("p", { class: "small muted", text: "Closed: only devices on this network can join." }), far.reason ? h("p", { class: "gate-note error small", attrs: { role: "alert" }, text: far.reason }) : null,
        h("div", { class: "actions" }, button(far.state === "failed" ? "Try again" : "Let players join from afar", () => askInternet(table), "small", { disabled: table.busy }))));
}

/** What SLAI's watch says, in one line. */
export function sentinelText(s: SentinelView | undefined): [string, string] {
  if (!s || s.state === "off" || s.state === "idle") return ["", `SLAI does not watch this room${s?.reason ? `: ${s.reason}` : "."} The fixed protections work.`];
  if (s.state === "loading") return ["", "SLAI protection is starting ..."];
  if (s.state === "unavailable") return [" bad", `SLAI protection is not available (${s.reason ?? "unknown reason"}). The fixed protections still work.`];
  return [" good", `✓ SLAI is watching: ${s.checked} checked, ${s.flagged} strange name${s.flagged === 1 ? "" : "s"}, ${s.shutOut} device${s.shutOut === 1 ? "" : "s"} shut out${s.dropped ? `, ${s.dropped} not looked at (too many at once)` : ""}.`];
}
function sentinelLine(table: HostTable): HTMLElement {
  const [kind, text] = sentinelText(table.admin?.sentinel);
  return h("p", { class: "small sentinel", attrs: { title: "SLAI judges the names people choose and, from the internet, requests that were refused. It can only make things stricter; it never sees plans." } }, h("span", { class: `state${kind}`, text }));
}

function inviteCard(table: HostTable): HTMLElement {
  const room = table.room, net = table.admin?.network, url = net?.url ?? null, qr = table.admin?.qr;
  const closed = table.admin?.admissionClosed === true;
  const left = (): number => (room?.pinExpires ?? 0) - table.serverNow();
  return h("section", { class: "card flat invite" }, h("h3", { class: "cap-title", text: "Invite players" }),
    h("div", { class: "invite-row" }, qr && url ? qrPicture(qr, `QR code for ${url}`) : null,
      h("div", {}, h("span", { class: "muted small", text: "1. Scan the code or open" }), h("p", { class: "address" }, h("b", { text: url ?? "no address" })), net?.localUrl ? h("p", { class: "small muted", text: `or ${net.localUrl}` }) : null,
        h("span", { class: "muted small", text: "2. Enter the PIN" }), h("p", { class: `pin${closed || left() <= 0 ? " off" : ""}`, attrs: { "aria-label": `PIN ${(room?.pin ?? "").split("").join(" ")}` }, text: room?.pin ?? "" }),
        h("p", { class: "small" }, closed ? h("span", { class: "state bad", text: "Too many wrong PINs. Make a new PIN to let people join again." }) : left() <= 0 ? h("span", { class: "state bad", text: "The PIN has expired." }) : countdown(() => left(), "PIN valid for ")),
        h("div", { class: "actions" }, button("New PIN", () => void table.newPin(), "small", { disabled: table.busy, title: "The old PIN, and the link for players from afar, stop working. Players who are already in stay in." }),
          url ? copyButton("Copy address", url, "Address copied.") : null))),
    networkLines(net));
}

function personRow(table: HostTable, p: Person): HTMLElement {
  const room = table.room;
  if (!room) return h("li");
  const lobby = room.stage === "lobby", live = !lobby && room.stage !== "complete";
  const act = (action: string, seat?: Side) => (): void => { void table.person(p.id, action, seat); };
  const buttons: HTMLElement[] = [];
  if (p.seat === null) {
    if (p.role === "player" || p.status === "admitted") for (const seat of [0, 1] as Side[]) {
      const to = room.seats[seat];
      if (to.kind !== "player" || (live && to.taken && to.connected)) continue;
      buttons.push(button(`Seat as P${seat + 1}`, act("seat", seat), `small${to.taken ? "" : " primary"}`, { disabled: table.busy, title: to.taken ? `Replaces ${seatName(to, seat)}` : "" }));
    }
    if (p.status === "waiting") { if (room.config.spectators) buttons.push(button("Let watch", act("spectate"), "small", { disabled: table.busy })); buttons.push(button("Reject", act("reject"), "small danger", { disabled: table.busy })); }
  } else {
    const other = p.seat === 0 ? 1 : 0;
    if (lobby && room.seats[other].kind === "player") buttons.push(button(`Move to P${other + 1}`, act("seat", other), "small", { disabled: table.busy }));
    if (!live || !p.connected) buttons.push(button("Release seat", act("release"), "small", { disabled: table.busy }));
  }
  if (p.status === "admitted") buttons.push(button("Remove", () => { void confirmDialog({ title: `Remove ${p.name}?`, message: live && p.seat !== null ? "The seat becomes empty and the match pauses." : "They can ask to join again with the PIN.", confirmLabel: "Remove", danger: true }).then((yes) => { if (yes) act("remove")(); }); }, "small danger", { disabled: table.busy }));
  return h("li", { class: p.status === "waiting" ? "asking" : "" }, h("div", { class: "grow" }, p.seat === null ? h("b", { text: p.name }) : playerTag(table, p.seat, `P${p.seat + 1} ${p.name}`), " ",
    h("span", { class: `state small${!p.connected ? " bad" : p.ready && lobby ? " good" : ""}`, text: p.status === "waiting" ? `asks to ${p.role === "spectator" ? "watch" : "play"}` : !p.connected ? "away" : p.seat === null ? "watching" : lobby ? (p.ready ? "✓ ready" : "not ready yet") : "connected" }), p.remote ? h("span", { class: "small muted", text: " · from afar" }) : null,
    p.warning ? h("p", { class: "gate-note error small", text: `SLAI finds this name strange (${p.warning.join(", ")}). Ask who it is.` }) : null), h("div", { class: "actions" }, buttons));
}

function peopleCard(table: HostTable): HTMLElement {
  const people = table.admin?.people ?? [];
  const order = (p: Person): number => p.status === "waiting" ? 0 : p.seat !== null ? 1 + p.seat : 3;
  return h("section", { class: "card flat" }, h("h3", { class: "cap-title", text: "People" }), seatRows(table),
    people.length ? h("ul", { class: "people", attrs: { "aria-live": "polite" } }, people.slice().sort((a, b) => order(a) - order(b)).map((p) => personRow(table, p))) : h("p", { class: "small muted", text: "Nobody has joined yet. People appear here as soon as they enter the PIN; you decide who gets a seat." }), sentinelLine(table));
}

/** What keeps the match from starting, in words. */
function startProblem(table: HostTable): string | null {
  const room = table.room;
  if (!room) return "The room is not open.";
  for (const side of [0, 1] as Side[]) {
    const seat = room.seats[side];
    if (!seat.taken) return `Player ${side + 1}'s seat is empty.`;
    if (!seat.connected) return `${seatName(seat, side)} is not connected.`;
    if (!seat.ready) return `${seatName(seat, side)} is not ready yet.`;
  }
  return null;
}
function startCard(table: HostTable): HTMLElement {
  const problem = startProblem(table);
  return h("section", { class: "card flat" }, configCard(table), h("p", { class: "small", attrs: { role: "status" }, text: problem ?? "Everybody is ready." }),
    h("div", { class: "actions" }, button("Start the match", () => void table.act("start"), "primary", { disabled: problem !== null || table.busy }), button("Change settings", () => settingsDialog(table)), button("Close the room", () => endRoom(table), "danger")));
}
function endRoom(table: HostTable): void {
  const live = !!table.match && table.match.phase !== "over";
  void confirmDialog({ title: live ? "End this match?" : "Close this room?", message: live ? "The match ends without a winner and everybody is disconnected. This cannot be undone." : "Everybody is disconnected and the PIN stops working.", confirmLabel: live ? "End match" : "Close room", danger: true })
    .then((yes) => { if (yes) void table.close(); });
}

function runCard(table: HostTable): HTMLElement {
  const room = table.room;
  const buttons: HTMLElement[] = [];
  if (room?.stage === "lobby") buttons.push(button("Open the lobby", () => lobbyDialog(table), "primary"));
  else if (room?.stage === "complete") buttons.push(button("Rematch", () => void table.act("rematch", { swap: false }), "primary", { disabled: table.busy }), button("Rematch, swap sides", () => void table.act("rematch", { swap: true }), "", { disabled: table.busy }));
  else if (room) {
    buttons.push(room.paused ? button("Resume", () => void table.act("resume"), "primary", { disabled: table.busy }) : button("Pause", () => void table.act("pause"), "", { disabled: table.busy }));
    for (const seat of table.admin?.absent ?? []) buttons.push(button(`P${seat + 1} loses by absence`, () => { void confirmDialog({ title: `Declare Player ${seat + 1} absent?`, message: "The other side wins the match. This cannot be undone.", confirmLabel: "They lose", danger: true }).then((yes) => { if (yes) void table.act("forfeit", { seat }); }); }, "danger", { disabled: table.busy }));
  }
  buttons.push(button(room?.stage === "lobby" || room?.stage === "complete" ? "Close the room" : "End the match", () => endRoom(table), "danger"));
  return h("section", { class: "card flat" }, h("h3", { class: "cap-title", text: "Host controls" }), table.admin?.unsaved ? h("p", { class: "gate-note error", attrs: { role: "alert" }, text: `The match cannot be saved: ${table.admin.unsaved} Play goes on and Chronos keeps trying.` }) : null,
    table.admin?.thinking.length ? h("p", { class: "small muted", text: `${table.admin.thinking.map((side) => seatName(room?.seats[side], side)).join(" and ")} is thinking.` }) : null, h("div", { class: "actions" }, buttons));
}

// ------------------------------------------------------------------------------------------------------------------------------------ the shared screen
export function hostParts(table: HostTable): Parts {
  tableDialogs(table, () => [{ label: "Rematch, swap sides", run: () => { void table.act("rematch", { swap: true }); return true; } }, { label: "Rematch", kind: "primary", run: () => { void table.act("rematch", { swap: false }); return true; } }]);
  return {
    kind: "hosting", labels: { left: "Match status and log", right: "Host controls" },
    header: (root) => tableHeader(table, root, [table.stage === "lobby" ? h("button", { class: "btn small primary", type: "button", text: "Lobby", on: { click: () => lobbyDialog(table) } }) : h("span", { class: "small muted", text: `PIN ${table.room?.pin ?? ""}` }), panelButton(table)]),
    left: (root) => finishColumn(table, root, [...noticeCards(table), h("section", { class: "card flat" }, h("h3", { class: "cap-title", text: "Players" }), seatRows(table)), ...(table.match ? statusCards(table) : []), newsCard(table)]),
    right: (root) => { const kept = root.scrollTop; redraw(root, [runCard(table), peopleCard(table), inviteCard(table), farCard(table), configCard(table), h("section", { class: "card flat settings" }, h("h3", { class: "cap-title", text: "This screen" }), displaySettings(table))]); root.scrollTop = kept; },
    cover: () => {
      const note = (title: string, text: string): HTMLElement => h("div", { class: "card cover-card" }, h("h2", { text: title }), h("p", { text }), seatRows(table));
      return table.stage === "lobby" ? h("div", { class: "card cover-card" }, h("h2", { text: "Waiting for players" }), h("p", { class: "pin", text: table.room?.pin ?? "" }), h("p", { class: "address" }, h("b", { text: table.admin?.network?.url ?? "" })), seatRows(table), button("Open the lobby", () => lobbyDialog(table), "primary"))
        : table.stage === "deployment" ? note("Secret deployment", "Both players are arranging their armies on their own devices.")
        : table.match?.concealed?.length && !table.playing ? note("Blind first turn", "The armies appear here when the first turn is resolved.") : null;
    },
  };
}
