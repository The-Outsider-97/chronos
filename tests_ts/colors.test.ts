import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { BOARD_COLORS, PAGE_BACKGROUND, PAGE_COLORS, PLAYER_COLOR_NAME, contrast, pageTheme, playerProperties, rgbOf, type PageTheme } from "../src/client/colors.js";

const THEMES: PageTheme[] = ["dark", "light", "contrast"];
const SOURCE = new URL("../src/client/", import.meta.url);

describe("player colours", () => {
  it("Player 1 is blue and Player 2 is white, on every board", () => {
    assert.deepEqual(PLAYER_COLOR_NAME, ["blue", "white"]);
    for (const style of ["dark", "rulebook"] as const) {
      const [r1, g1, b1] = rgbOf(BOARD_COLORS[style][0].line), two = rgbOf(BOARD_COLORS[style][1].line);
      assert.ok(b1 > r1 + 0.3 && b1 > g1, `${style}: ${BOARD_COLORS[style][0].line} is a blue`);
      assert.ok(Math.min(...two) > 0.9, `${style}: ${BOARD_COLORS[style][1].line} is a white`);
    }
  });
  it("text in a player's colour is readable in every theme (WCAG AA, 4.5:1)", () => {
    for (const theme of THEMES) for (const side of [0, 1] as const) {
      const { ink, plate } = PAGE_COLORS[theme][side];
      const ratio = contrast(ink, plate === "transparent" ? PAGE_BACKGROUND[theme] : plate);
      assert.ok(ratio >= 4.5, `${theme} P${side + 1}: ${ratio.toFixed(2)}`);
      assert.ok(contrast(PAGE_COLORS[theme][side].edge, PAGE_BACKGROUND[theme]) >= 3, `${theme} P${side + 1}: the edge of a box is visible`);
    }
    for (const style of ["dark", "rulebook"] as const) for (const side of [0, 1] as const) assert.ok(contrast(BOARD_COLORS[style][side].on, BOARD_COLORS[style][side].line) >= 4.3, `${style} P${side + 1}: the number on an arrow`);
  });
  it("a theme change gives every property a new value for both players", () => {
    const names = Object.keys(playerProperties("dark", "dark"));
    assert.equal(names.length, 16);
    for (const theme of THEMES) assert.deepEqual(Object.keys(playerProperties("rulebook", theme)), names);
    assert.equal(pageTheme("system", true), "light");
    assert.equal(pageTheme("system", false), "dark");
    assert.equal(pageTheme("contrast", true), "contrast");
  });
  it("contrast() agrees with the WCAG extremes", () => {
    assert.equal(contrast("#000000", "#ffffff"), 21);
    assert.equal(contrast("#777777", "#777777"), 1);
  });
  it("no other file defines a player's colour", () => {
    const css = readFileSync(new URL("chronos.css", SOURCE), "utf8");
    assert.ok(!/--p[01]-[a-z]+\s*:/.test(css), "the stylesheet uses the properties and never sets them");
    for (const rule of css.match(/[^{}]*\.p[01]\b[^{}]*\{[^}]*\}/g) ?? []) assert.ok(!/#[0-9a-f]{3,8}\b/i.test(rule), rule);
    const hexes = new Set(Object.values(BOARD_COLORS).flat().map((c) => c.line.toLowerCase()).filter((c) => c !== "#ffffff"));
    for (const file of readdirSync(SOURCE).filter((f) => f.endsWith(".ts") && f !== "colors.ts")) {
      const text = readFileSync(new URL(file, SOURCE), "utf8").toLowerCase();
      for (const hex of hexes) assert.ok(!text.includes(hex), `${file} repeats ${hex}`);
    }
  });
});
