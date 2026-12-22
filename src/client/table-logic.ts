/** Pure logic of a multiplayer table on the client (no DOM, no network): words for what happened, timing of reconnection, PIN input, and custom formations kept on a player's
 *  own device. ``multiplayer.py`` decides everything; this only presents it. */
import { SIDE_NAME } from "./logic.js";
import type { FormationCatalog, PlanMove, RoomConfig, RoomView, SeatConfig, SeatView, Side, Stage, TableEvent, You } from "./types.js";

export const CONTRACT = "chronos.table.v1";
export const PIN_LENGTH = 4;
/** The invitation key in a link's fragment, or "" when there is none. */
export const inviteIn = (hash: string): string => /^#i=([A-Za-z0-9_-]{16,64})$/.exec(hash)?.[1] ?? "";
/** What somebody types as a PIN: upper case, letters and digits only, four characters. */
export const pinInput = (raw: string): string => raw.toUpperCase().replace(/[^A-Z0-9]/g, "").slice(0, PIN_LENGTH);

/** How long to wait before trying to reach the host again: 0.5 s, doubling up to 8 s, spread out so several devices do not return at the same moment. */
export function retryDelay(attempt: number, random = Math.random()): number { return Math.min(8000, 500 * 2 ** Math.max(0, attempt)) * (0.75 + random * 0.5); }

/** "1:05" for a time left in milliseconds; never negative. */
export function clock(ms: number): string {
  const s = Math.max(0, Math.ceil(ms / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}
export const secondsText = (s: number): string => s === 0 ? "no limit" : s % 60 === 0 ? `${s / 60} min` : `${s} s`;

export function seatKindText(seat: SeatConfig): string {
  return seat.kind === "player" ? "a player" : seat.kind === "slai" ? "SLAI" : `the scripted opponent (${seat.level ?? "veteran"})`;
}
/** What to call a seat: the player's own name, or what plays it. */
export function seatName(seat: SeatView | undefined, side: Side): string {
  if (!seat) return SIDE_NAME[side];
  return seat.name ?? (seat.kind === "slai" ? "SLAI" : seat.kind === "npc" ? `${(seat.level ?? "veteran").replace(/^./, (c) => c.toUpperCase())} bot` : "empty seat");
}

export const STAGE_TEXT: Record<Stage, string> = {
  lobby: "Lobby", deployment: "Secret deployment", planning: "Planning", resolving: "Resolving", playback: "Resolving", choice: "Secret choice", complete: "Match over", closed: "Room closed",
};
export const PAUSE_TEXT: Record<string, string> = {
  host: "The host has paused the match.", disconnected: "A player is away. The match continues when they are back.", vacant: "A seat is empty. The host can give it to somebody.",
  recovered: "The match was restored. It continues as soon as both players are back.",
};
const TIMEOUT_TEXT: Record<string, string> = { wait: "The match waits for them.", assist: "The computer plays this one decision for them.", forfeit: "They lose the match." };

/** The match settings in short lines, the same for the host and the players. */
export function configLines(c: RoomConfig): string[] {
  const timer = (name: string, s: number): string => `${name} ${secondsText(s)}`;
  const timed = c.timers.deployment + c.timers.planning + c.timers.choice > 0;
  return [
    `${c.rules.size} × ${c.rules.size} board, ${c.rules.movesPerTurn} slots per turn, ${c.rules.tacticalDelays ? "tactical delays" : "no delays"}, ${c.rules.cavalry ? "Cavalry allowed" : "no Cavalry"}`,
    `First to ${c.rules.winPoints} core points, at most ${c.rules.maxTurns} turns`,
    timed ? `Time: ${timer("deployment", c.timers.deployment)}, ${timer("planning", c.timers.planning)}, ${timer("secret choice", c.timers.choice)}. When time is up: ${c.onTimeout === "wait" ? "wait" : c.onTimeout === "assist" ? "the computer decides that once" : "the late player loses"}` : "No time limits",
    `A player who is away for ${secondsText(c.graceSeconds)}: ${c.onDisconnect === "pause" ? "the match pauses" : c.onDisconnect === "forfeit" ? "loses the match" : "the computer plays until they return"}`,
    `${c.spectators ? "Spectators allowed" : "No spectators"}, ${c.advice ? "SLAI advice allowed" : "no SLAI advice"}`,
  ];
}

export interface Told { text: string; side: Side | null; /** Worth interrupting somebody for. */ loud: boolean }
/** What an event means to whoever reads it, or ``null`` when the screen already shows it. ``you`` is the reader's own seat. */
export function tell(e: TableEvent, seats: readonly SeatView[] | undefined, you: Side | null): Told | null {
  const side = e.seat ?? null;
  const who = side === null ? e.name ?? "Somebody" : side === you ? "You" : `P${side + 1} ${e.name ?? seatName(seats?.[side], side)}`;
  const own = side !== null && side === you;
  const said = (text: string, loud = false): Told => ({ text, side, loud });
  switch (e.type) {
    case "request": return said(`${e.name} asks to join as a ${e.role}.`, true);
    case "seated": return said(own ? `You are Player ${side + 1}.` : `${who} takes Player ${(side ?? 0) + 1}'s seat.`);
    case "admitted": return said(`${e.name} is watching.`);
    case "released": return said(own ? "The host has released your seat." : `${who} gave up the seat.`, own);
    case "left": return said(`${who} ${e.how === "removed" ? "was removed by the host" : e.how === "expired" ? "was signed out (session expired)" : e.how === "replaced" ? "was replaced" : "left"}.`, side !== null);
    case "ready": return said(`${who} ${own ? "are" : "is"} ${e.ready ? "ready" : "not ready"}.`);
    case "config": return said("The host changed the match settings.", true);
    case "pin": return said("The room has a new PIN.");
    case "started": return said("The match begins. Arrange your army in secret.", true);
    case "committed": return own ? null : said(`${who} has ${e.stage === "deployment" ? "confirmed a deployment" : e.stage === "choice" ? "chosen" : "locked in a plan"}.`);
    case "deployed": return said("Both armies are in place. The first turn is played blind.", true);
    case "resolved": return said(`Turn ${e.turn} is resolved.`);
    case "paused": return said(PAUSE_TEXT[e.reason ?? "host"] ?? "The match is paused.", true);
    case "resumed": return said("The match continues.", true);
    case "timeout": return said(`Time is up for ${(e.seats ?? []).map((s) => s === you ? "you" : `Player ${s + 1}`).join(" and ")}. ${TIMEOUT_TEXT[e.policy ?? "wait"] ?? ""}`.trim(), true);
    case "autopilot": return said(e.on ? `The computer plays for ${own ? "you" : who} until ${own ? "you are" : "they are"} back.` : `${who} ${own ? "are" : "is"} playing again.`, true);
    case "fallback": return said(`${who} did not decide in time${e.why && e.why !== "timeout" ? ` (${e.why})` : ""}: the scripted opponent decided this once.`, true);
    case "connected": return own ? null : said(`${who} is connected.`);
    case "disconnected": return own ? null : said(`${who} lost the connection.`, side !== null);
    case "rematch": return said(e.swap ? "Rematch, with the sides swapped." : "Rematch.", true);
    case "recovered": return said("The room was restored after an interruption.");
    case "name_warning": return said(`SLAI finds the name ${e.name} strange. Ask who it is before you give a seat.`, true);
    case "admission_closed": return said(`${e.attempts} wrong PINs were entered. Nobody can join until you make a new PIN.`, true);
    case "storage": return said("The match could not be saved to disk. Play goes on; Chronos keeps trying.", true);
    case "storage_ok": return said("Saving works again.");
    case "over": return said("The match is over.");
    default: return null;                                                            // created, rejected, turn, network, closed: shown elsewhere
  }
}

export interface Banner { phase: string; turn: string; side: Side | null }
/** The headline for a player or watcher. */
export function banner(room: RoomView | null, you: You | null | undefined, online: boolean, watching: string | null, turn: number, sudden: boolean): Banner {
  const side = you?.seat ?? null;
  if (!online) return { phase: "CONNECTION LOST", turn: "RECONNECTING", side: null };
  if (!room) return { phase: "LOBBY", turn: "WAITING FOR THE HOST", side: null };
  if (watching) return { phase: "RESOLVING", turn: watching, side: null };
  if (room.paused) return { phase: "PAUSED", turn: room.paused.reason === "host" ? "BY THE HOST" : "WAITING FOR A PLAYER", side: null };
  const missing = ([0, 1] as Side[]).filter((s) => !room.seats[s].committed);
  const waiting = missing.length === 2 ? "BOTH SIDES DECIDING" : `WAITING FOR P${(missing[0] ?? 0) + 1}`;
  const mine = side !== null && !room.seats[side].committed;
  switch (room.stage) {
    case "lobby": return side === null ? { phase: "LOBBY", turn: "WAITING TO START", side: null } : { phase: "LOBBY", turn: you?.ready ? "READY" : "CONFIRM THAT YOU ARE READY", side };
    case "deployment": return { phase: "SECRET DEPLOYMENT", turn: mine ? "ARRANGE YOUR ARMY" : waiting, side: mine ? side : null };
    case "planning": return { phase: sudden ? "SUDDEN DEATH" : turn === 1 ? "BLIND FIRST TURN" : "PLANNING", turn: mine ? `YOUR PLAN · TURN ${turn}` : waiting, side: mine ? side : null };
    case "choice": return { phase: "SECRET CHOICE", turn: mine ? "YOUR DECISION" : waiting, side: mine ? side : null };
    default: return { phase: STAGE_TEXT[room.stage].toUpperCase(), turn: "", side: null };
  }
}

// ------------------------------------------------------------------------------------------------------------------------------------ custom formations on a player's device
/** A saved army and arrangement that does not depend on the side: ``slots[i]`` is where piece i+1 stands in the home zone, counted from Player 1's first tile (mirrored for
 *  Player 2), the way the host's own store keeps it. */
export interface KeptFormation { name: string; capacity: number; scouts: number; cavalry: number; slots: number[] }
const zoneIndex = (zone: number[], side: Side, tile: number): number => side === 0 ? zone.indexOf(tile) : zone.length - 1 - zone.indexOf(tile);

export function keepFormation(kept: KeptFormation[], name: string, pieces: PlanMove[], army: [number, number], zone: number[], size: number, side: Side, previous?: string): KeptFormation[] {
  const label = name.trim();
  if (!label || label.length > 80) throw new Error("Name the formation using 1 to 80 characters.");
  if (previous !== undefined && previous !== label && kept.some((f) => f.name === label)) throw new Error("A saved formation already has that name.");
  const ordered = pieces.slice().sort((a, b) => Number(a.piece.slice(1)) - Number(b.piece.slice(1)));
  const slots = ordered.map((p) => zoneIndex(zone, side, p.to[0] * size + p.to[1]));
  const next: KeptFormation = { name: label, capacity: zone.length, scouts: army[0], cavalry: army[1], slots };
  if (!validKept(next)) throw new Error("This arrangement is not complete yet.");
  return [...kept.filter((f) => f.name !== label && f.name !== previous), next].sort((a, b) => a.name.localeCompare(b.name)).slice(0, 60);
}
export function validKept(f: unknown): f is KeptFormation {
  const k = f as KeptFormation;
  return !!k && typeof k.name === "string" && Number.isInteger(k.capacity) && Number.isInteger(k.scouts) && Number.isInteger(k.cavalry) && Array.isArray(k.slots) && k.slots.length === k.capacity
    && new Set(k.slots).size === k.capacity && k.slots.every((s) => Number.isInteger(s) && s >= 0 && s < k.capacity);
}
/** The kept formations that this match allows, for this side. */
export function usableFormations(kept: KeptFormation[], catalog: Pick<FormationCatalog, "armies" | "zone" | "capacity">, size: number, side: Side): FormationCatalog["saved"] {
  return kept.filter((f) => f.capacity === catalog.capacity && catalog.armies.some((a) => a.scouts === f.scouts && a.cavalry === f.cavalry)).map((f) => ({
    name: f.name, scouts: f.scouts, cavalry: f.cavalry,
    pieces: f.slots.map((slot, i): PlanMove => {
      const tile = catalog.zone[side === 0 ? slot : catalog.zone.length - 1 - slot] ?? 0;
      return { piece: `${side === 0 ? "A" : "B"}${i + 1}`, to: [Math.floor(tile / size), tile % size] };
    }),
  }));
}
