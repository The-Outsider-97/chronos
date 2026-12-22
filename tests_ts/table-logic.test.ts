import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { inviteIn, banner, clock, configLines, keepFormation, pinInput, retryDelay, seatName, tell, usableFormations, validKept } from "../src/client/table-logic.js";
import type { RoomConfig, RoomView, SeatView, TableEvent } from "../src/client/types.js";

const config: RoomConfig = { rules: { size: 9, movesPerTurn: 5, tacticalDelays: false, cavalry: false, winPoints: 5, maxTurns: 40 }, seats: [{ kind: "player" }, { kind: "npc", level: "rookie" }],
  timers: { deployment: 0, planning: 90, choice: 0 }, onTimeout: "assist", graceSeconds: 60, onDisconnect: "pause", spectators: true, advice: false } as RoomConfig;
const seat = (more: Partial<SeatView> = {}): SeatView => ({ kind: "player", name: "Ada", taken: true, connected: true, ready: true, committed: false, autopilot: false, ...more }) as SeatView;
const room = (more: Partial<RoomView> = {}): RoomView => ({ pin: "K7PQ", stage: "planning", config, seats: [seat(), seat({ name: "Bo" })], paused: null, spectators: 0, ...more }) as RoomView;
const you = { id: "x", name: "Ada", role: "player", status: "admitted", seat: 0, ready: true } as never;
const event = (type: string, more: object = {}): TableEvent => ({ id: 1, at: 0, type, ...more }) as TableEvent;

describe("joining", () => {
  it("normalises a typed PIN", () => {
    assert.equal(pinInput(" k7-pq "), "K7PQ");
    assert.equal(pinInput("abcdef"), "ABCD");
    assert.equal(pinInput("<é>"), "");
  });
  it("tries again later and later, within bounds", () => {
    for (let n = 0; n < 40; n++) for (const random of [0, 0.5, 1]) { const ms = retryDelay(n, random); assert.ok(ms >= 375 && ms <= 10000, String(ms)); }
    assert.ok(retryDelay(3, 0.5) > retryDelay(0, 0.5));
  });
  it("shows time left without going below zero", () => { assert.equal(clock(65000), "1:05"); assert.equal(clock(-5), "0:00"); assert.equal(clock(100), "0:01"); });
});

describe("what a table says", () => {
  it("tells others about a commitment but never about its content", () => {
    const told = tell(event("committed", { seat: 1, stage: "planning" }), room().seats, 0);
    assert.deepEqual(told, { text: "P2 Bo has locked in a plan.", side: 1, loud: false });
    assert.equal(tell(event("committed", { seat: 0, stage: "planning" }), room().seats, 0), null);
  });
  it("has words for people, computers and empty seats", () => {
    assert.equal(seatName(seat({ name: null } as never), 0), "empty seat");
    assert.equal(seatName(seat({ kind: "npc", level: "rookie", name: null } as never), 1), "Rookie bot");
    assert.equal(tell(event("something new"), undefined, null), null);
  });
  it("lists the settings", () => {
    const lines = configLines(config).join("\n");
    assert.ok(/9 × 9 board, 5 slots per turn, no delays, no Cavalry/.test(lines));
    assert.ok(/planning 90 s/.test(lines));
    assert.ok(/away for 1 min: the match pauses/.test(lines));
  });
  it("the headline follows the stage and the reader", () => {
    assert.equal(banner(room(), you, true, null, 3, false).turn, "YOUR PLAN · TURN 3");
    assert.equal(banner(room(), you, true, null, 1, false).phase, "BLIND FIRST TURN");
    assert.equal(banner(room({ seats: [seat({ committed: true }), seat()] }), you, true, null, 3, false).turn, "WAITING FOR P2");
    assert.equal(banner(room({ paused: { reason: "host" } as never }), you, true, null, 3, false).phase, "PAUSED");
    assert.equal(banner(room(), you, false, null, 3, false).phase, "CONNECTION LOST");
    assert.equal(banner(room(), null, true, null, 3, false).turn, "BOTH SIDES DECIDING");
  });
});

describe("the link for players from afar", () => {
  it("carries a key behind the # sign", () => {
    assert.equal(inviteIn("#i=AbC_-0123456789012345x"), "AbC_-0123456789012345x");
    for (const bad of ["", "#", "#i=", "#i=short", "#i=AbC_-0123456789012345x&more", "#i=<script>alert(1)</script>", "?i=AbC_-0123456789012345x"]) assert.equal(inviteIn(bad), "");
  });
});

describe("formations on a player's device", () => {
  const zone0 = Array.from({ length: 9 }, (_, i) => i), zone1 = Array.from({ length: 9 }, (_, i) => 72 + i);
  const order = [3, 0, 2, 1, 4, 8, 6, 7, 5];
  const pieces = order.map((slot, i) => ({ piece: `A${i + 1}`, to: [0, slot] as [number, number] }));
  const armies = [{ scouts: 6, cavalry: 0 }] as never;
  it("keeps an arrangement and mirrors it for the other side", () => {
    const kept = keepFormation([], " Wall ", pieces, [6, 0], zone0, 9, 0);
    assert.equal(kept[0]!.name, "Wall");
    assert.deepEqual(usableFormations(kept, { armies, zone: zone0, capacity: 9 }, 9, 0)[0]!.pieces, pieces);
    const other = usableFormations(kept, { armies, zone: zone1, capacity: 9 }, 9, 1)[0]!.pieces;
    assert.deepEqual(other[0], { piece: "B1", to: [8, 5] });
    assert.deepEqual(keepFormation([], "Wall", other, [6, 0], zone1, 9, 1), kept);
  });
  it("offers only what the match allows, and ignores damaged entries", () => {
    const kept = keepFormation([], "Wall", pieces, [6, 0], zone0, 9, 0);
    assert.equal(usableFormations(kept, { armies: [{ scouts: 5, cavalry: 0 }] as never, zone: zone0, capacity: 9 }, 9, 0).length, 0);
    assert.equal(usableFormations(kept, { armies, zone: zone0, capacity: 11 }, 11, 0).length, 0);
    for (const bad of [null, 3, {}, { ...kept[0], slots: [1, 2] }, { ...kept[0], slots: Array(9).fill(1) }, { ...kept[0], name: 5 }]) assert.equal(validKept(bad), false);
  });
  it("renames without overwriting another one", () => {
    const two = keepFormation(keepFormation([], "A", pieces, [6, 0], zone0, 9, 0), "B", pieces, [6, 0], zone0, 9, 0);
    assert.throws(() => keepFormation(two, "B", pieces, [6, 0], zone0, 9, 0, "A"), /already has that name/);
    assert.deepEqual(keepFormation(two, "C", pieces, [6, 0], zone0, 9, 0, "A").map((f) => f.name), ["B", "C"]);
    assert.throws(() => keepFormation(two, " ", pieces, [6, 0], zone0, 9, 0), /Name the formation/);
  });
});
