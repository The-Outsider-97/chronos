/** The players' colours, defined here and nowhere else. The stylesheet uses them through the custom properties that ``applyPlayerColors`` writes, the 3D board through
 *  ``boardColor``. What belongs to a player on the board (pieces, arrows) follows the board style; what belongs to a player on the page (names, scores, timeline) follows
 *  the theme, so that white stays readable on a light page: there it stands on a dark plate. A player is never told apart by colour alone: every tag says P1 or P2, and
 *  Player 1's marks are round where Player 2's are square. ``tests_ts/colors.test.ts`` checks the contrast. */
import type { BoardStyle } from "./model3d.js";
import type { Side } from "./types.js";

export type PageTheme = "dark" | "light" | "contrast";
/** On the board: the piece, its glow, the player's arrows and home edge (``line``), and the text on a mark of that colour. */
export interface BoardColor { piece: string; glow: string; line: string; on: string }
/** On the page: text, the plate it stands on, and the border and soft fill of the player's boxes. */
export interface PageColor { ink: string; plate: string; edge: string; soft: string }

export const PLAYER_COLOR_NAME: readonly [string, string] = ["blue", "white"];
export const BOARD_COLORS: Record<BoardStyle, readonly [BoardColor, BoardColor]> = {
  dark: [{ piece: "rgba(0, 96, 148, .78)", glow: "rgba(0, 96, 148, .5)", line: "#4db8e8", on: "#06141c" }, { piece: "rgba(217, 217, 217, .8)", glow: "rgba(255, 255, 255, .3)", line: "#f4f5fa", on: "#10131a" }],
  rulebook: [{ piece: "#1f78d1", glow: "rgba(0, 0, 0, .5)", line: "#1f78d1", on: "#ffffff" }, { piece: "#fafafa", glow: "rgba(0, 0, 0, .5)", line: "#ffffff", on: "#10131a" }],
};
export const PAGE_COLORS: Record<PageTheme, readonly [PageColor, PageColor]> = {
  dark: [{ ink: "#6cc6ee", plate: "transparent", edge: "#2a9fd6", soft: "rgba(42, 159, 214, .2)" }, { ink: "#f6f7fb", plate: "transparent", edge: "#c9ced8", soft: "rgba(246, 247, 251, .14)" }],
  light: [{ ink: "#00527a", plate: "#cfe8f5", edge: "#0071a4", soft: "#cfe8f5" }, { ink: "#ffffff", plate: "#3b424d", edge: "#20242b", soft: "#3b424d" }],
  contrast: [{ ink: "#66ccff", plate: "#000000", edge: "#66ccff", soft: "#00263a" }, { ink: "#ffffff", plate: "#000000", edge: "#ffffff", soft: "#262626" }],
};
/** The page behind the text (``--page`` in the stylesheet), for the contrast check. */
export const PAGE_BACKGROUND: Record<PageTheme, string> = { dark: "#0a0a0a", light: "#e9ecf1", contrast: "#000000" };

export function pageTheme(preference: unknown, systemIsLight: boolean): PageTheme {
  return preference === "contrast" ? "contrast" : preference === "light" || (preference === "system" && systemIsLight) ? "light" : "dark";
}
export const boardColor = (style: BoardStyle, side: Side): BoardColor => BOARD_COLORS[style][side];

/** Every player colour as a custom property: ``--p0-ink``, ``--p1-line`` ... */
export function playerProperties(style: BoardStyle, theme: PageTheme): Record<string, string> {
  const out: Record<string, string> = {};
  for (const side of [0, 1] as Side[]) for (const [name, value] of Object.entries({ ...BOARD_COLORS[style][side], ...PAGE_COLORS[theme][side] })) out[`--p${side}-${name}`] = value;
  return out;
}
export function applyPlayerColors(style: BoardStyle, theme: PageTheme, root: HTMLElement = document.documentElement): void {
  for (const [name, value] of Object.entries(playerProperties(style, theme))) root.style.setProperty(name, value);
}

/** "#rrggbb" as red, green, blue from 0 to 1 (what WebGL takes). */
export function rgbOf(hex: string): [number, number, number] {
  const n = Number.parseInt(hex.slice(1), 16);
  return [(n >> 16 & 255) / 255, (n >> 8 & 255) / 255, (n & 255) / 255];
}
/** The WCAG contrast ratio of two opaque colours. */
export function contrast(a: string, b: string): number {
  const light = (hex: string): number => {
    const [r, g, bl] = rgbOf(hex).map((c) => c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4) as [number, number, number];
    return 0.2126 * r + 0.7152 * g + 0.0722 * bl;
  };
  const [hi, lo] = [light(a), light(b)].sort((x, y) => y - x) as [number, number];
  return (hi + 0.05) / (lo + 0.05);
}
