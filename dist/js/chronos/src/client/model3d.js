/** The 3D models as the server sends them (``model3d.py`` flattens the ``.sgeo`` files): triangles per material in units of one tile, +Z up, the board centred on the
 *  origin with row 0 at +Y and column 0 at -X, pieces standing on their own origin and facing +Y. */
export const BOARD_STYLES = [{ key: "dark", label: "Dark" }, { key: "rulebook", label: "Rulebook" }];
