import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { edgeLabels, fromDisplay, tileName, tileOf, toDisplay, viewTurn, type Turn } from "../src/client/logic.js";

const SIZES = [9, 11, 13, 15];


describe("board orientation", () => {
  it("a player sees their own home at the bottom, the shared screen has Player 1 on the left and Player 2 on the right", () => {
    for (const size of SIZES) for (let k = 0; k < size; k++) {
      assert.equal(toDisplay(size, viewTurn(0), 0, k).row, size - 1);
      assert.equal(toDisplay(size, viewTurn(1), size - 1, k).row, size - 1);
      assert.equal(toDisplay(size, viewTurn(null, true), 0, k).col, 0);
      assert.equal(toDisplay(size, viewTurn(null, true), size - 1, k).col, size - 1);
    }
  });
  it("is only a picture: every tile has one place and comes back from it", () => {
    for (const size of SIZES) for (const turn of [0, 1, 2, 3] as Turn[]) {
      const shown = Array.from({ length: size * size }, (_, tile) => { const t = tileOf(size, tile); return toDisplay(size, turn, t.row, t.col); });
      assert.equal(new Set(shown.map((t) => t.row * size + t.col)).size, size * size);
      shown.forEach((place, tile) => assert.deepEqual(fromDisplay(size, turn, place.row, place.col), tileOf(size, tile)));
    }
  });
  it("neighbours stay neighbours, so arrows, paths and dragging keep their shape", () => {
    for (const turn of [0, 1, 2, 3] as Turn[]) for (let tile = 0; tile < 80; tile++) {
      if (tile % 9 === 8) continue;
      const from = tileOf(9, tile), a = toDisplay(9, turn, from.row, from.col), b = toDisplay(9, turn, from.row, from.col + 1);
      assert.equal(Math.abs(a.row - b.row) + Math.abs(a.col - b.col), 1);
    }
  });
  it("the labels at the edges name the tiles beside them", () => {
    for (const size of SIZES) for (const turn of [0, 1, 2, 3] as Turn[]) {
      const cols = edgeLabels(size, turn, "col"), rows = edgeLabels(size, turn, "row");
      for (let r = 0; r < size; r++) for (let c = 0; c < size; c++) {
        const t = fromDisplay(size, turn, r, c), name = tileName(size, t.row * size + t.col);
        assert.ok(name === `${cols[c]}${rows[r]}` || name === `${rows[r]}${cols[c]}`, `${size}/${turn}: ${name} at ${rows[r]}, ${cols[c]}`);
      }
    }
  });
});
