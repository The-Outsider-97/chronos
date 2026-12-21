import { toast } from "../../../tools/web/src/ui.js";
import { api, ApiError, rooms } from "./api.js";
import { App } from "./app.js";
import { choiceDialog, gameOverDialog, newGameDialog } from "./dialogs.js";
import { hostParts, lobbyDialog, multiplayerDialog } from "./lobby.js";
import { renderControls, renderHeader, renderSide } from "./panels.js";
import { mount, type Mounted, type Parts } from "./shell.js";
import { failed, finished, report, STAGE } from "./startup.js";
import { HostTable } from "./table.js";
import type { SyncAnswer } from "./types.js";

let shown: Mounted | null = null;
function show(app: App, parts: Parts): void { shown?.dispose(); shown = mount(app, parts); }

const localParts = (app: App): Parts => ({
  labels: { left: "Controls and log", right: "SLAI, scoreboard, games and settings" },
  header: (root) => renderHeader(app, root), left: (root) => renderControls(app, root), right: (root) => renderSide(app, root),
});

/** The page becomes the shared screen of a hosted match, and the local game again when the room closes. The local game waits, unchanged, in ``app``. */
function host(app: App, table: HostTable, first: SyncAnswer): void {
  table.onEnded = (why) => {
    app.prefs = table.prefs;
    show(app, localParts(app));
    toast(why === "outdated" ? "Chronos was updated. Reload this page." : "The room is closed.");
    void app.refreshGames();
  };
  table.start(first);
  show(table, hostParts(table));
  if (table.stage === "lobby") lobbyDialog(table);
}

/** Start-up: ask the server for its state, load the current game, show the page. The shared start-up screen shows each real stage and leaves on ``slai:ready``. */
async function start(): Promise<void> {
  try {
    report("Connecting to the Chronos server ...", STAGE.server);
    const boot = await api.bootstrap();
    report(boot.slai.available ? "Waking the SLAI player ..." : "SLAI is not available here; scripted opponents only ...", STAGE.slai);
    const app = new App();
    await app.load(boot);
    report("Setting up the board ...", STAGE.game);
    app.onChoiceNeeded = () => { choiceDialog(app); };
    app.onGameOver = () => gameOverDialog(app);
    const begin = (table: HostTable, first: SyncAnswer): void => host(app, table, first);
    app.onMultiplayer = () => void multiplayerDialog(app, begin);
    const overview = await rooms.overview();
    const open = overview.rooms[0];
    if (open) {                                                                        // this page was reloaded while it hosted: back to the shared screen
      const first = await rooms.recover(open.id);
      begin(new HostTable(open.id, boot, app.prefs), first);
    } else show(app, localParts(app));
    finished();
    if (open) return;
    if (overview.recoverable.length) toast("A multiplayer match was interrupted. You can continue it.", { timeoutMs: 15000, action: { label: "Show", run: () => app.onMultiplayer() } });
    else if (!app.match) newGameDialog(app);
  } catch (error) {
    failed(error instanceof ApiError ? error.friendly : error instanceof Error ? error.message : String(error));
  }
}

void start();
