/** A multiplayer match on the client. ``Table`` is the game state of ``app.ts`` fed by a room: it asks for news, waits for the answer, and merges it (new turns are played back,
 *  an unfinished plan is kept). ``PlayerTable`` is a player's or spectator's own device; ``HostTable`` is the shared screen of the computer that hosts, with the administration.
 *  Neither ever holds something that is still secret: the server does not send it. */
import { toast } from "../../../tools/web/src/ui.js";
import { api, ApiError, news, rooms, seat as seatApi } from "./api.js";
import { App } from "./app.js";
import { CONTRACT, keepFormation, retryDelay, tell, usableFormations, validKept, type KeptFormation, type Told } from "./table-logic.js";
import type { Admin, Bootstrap, FormationCatalog, MatchView, PlanMove, Prefs, PublicBoot, RoomConfig, RoomView, Side, SyncAnswer, You } from "./types.js";

const WAIT_S = 10;                                          // how long the server holds a question for news
const GIVE_UP_MS = 17000;                                   // a question that is still open after this long is dead (a sleeping phone, a lost network)
const NEWS_KEPT = 60;
type Ended = "closed" | "gone" | "outdated";
export interface NewsLine extends Told { at: number; id: number }

export abstract class Table extends App {
  room: RoomView | null = null;
  you: You | null = null;
  admin: Admin | null = null;
  online = true;
  lines: NewsLine[] = [];
  /** Called once when there is no table any more: the room was closed, this device is no longer in it, or its page is too old. */
  onEnded: (why: Ended) => void = () => undefined;
  /** Called when the secret decision is no longer open (its dialog closes). */
  onChoiceOver: () => void = () => undefined;
  protected cursor = 0;
  private offset = 0;
  private running = false;
  private wake: (() => void) | null = null;
  private asked: AbortController | null = null;
  private stageKey = "";
  private choiceShown = "";
  private readonly unhook = new AbortController();

  protected abstract readonly path: string;
  get stage(): string { return this.room?.stage ?? "lobby"; }
  get open(): boolean { return this.online && !!this.room && !this.room.paused; }
  override get canPlan(): boolean { return super.canPlan && this.stage === "planning" && !this.room?.paused; }
  override get canDeploy(): boolean { return super.canDeploy && this.stage === "deployment" && !this.room?.paused; }
  override get canChoose(): boolean { return super.canChoose && this.stage === "choice" && !this.room?.paused; }
  override get lockedPlan(): PlanMove[] | null { return this.stage === "planning" ? this.match?.ownPlan ?? null : null; }
  /** Milliseconds until the stage's deadline by the server's clock, or null without one. */
  timeLeft(): number | null { return this.room?.deadline ? this.room.deadline - (Date.now() + this.offset) : null; }
  serverNow(): number { return Date.now() + this.offset; }

  // ---------------------------------------------------------------------------------------------------------------------------- asking for news
  start(first?: SyncAnswer): void {
    if (first) this.take(first);
    if (this.running) return;
    this.running = true;
    const at = { signal: this.unhook.signal };
    window.addEventListener("online", () => this.hurry(), at);
    document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") this.hurry(); }, at);
    void this.listen();
  }
  stop(): void {
    this.running = false;
    this.unhook.abort();
    this.asked?.abort();
    this.wake?.();
    this.stopPlayback(false);
    this.onChoiceOver();
  }
  /** Ask again now: a device that slept or was offline must not sit out its waiting time. A question that is being answered normally is left alone. */
  private hurry(): void { if (this.online) this.asked?.abort(); this.wake?.(); }

  private async listen(): Promise<void> {
    let failed = 0;
    while (this.running) {
      const asked = this.asked = new AbortController();
      const timer = window.setTimeout(() => asked.abort(), GIVE_UP_MS);
      try {
        const answer = await news(this.path, { after: this.cursor, turns: this.history.length, wait: this.online ? WAIT_S : 0, match: this.match?.id ?? "" }, asked.signal);
        if (!this.running) return;
        failed = 0;
        const back = !this.online;
        this.online = true;
        if (back) this.said({ text: "Connected again.", side: null, loud: true });
        this.take(answer);
        if (back) this.changed();
      } catch (error) {
        if (!this.running) return;
        const known = error instanceof ApiError ? error : null;
        if (known && known.status === 401) { this.end("gone"); return; }
        if (known && known.status === 404) { this.end("closed"); return; }
        if (known && known.code === "offline" && asked.signal.aborted && failed === 0) { failed = 1; continue; }      // hurried or hung: ask once more before calling it a lost connection
        if (!known) window.setTimeout(() => { throw error; }, 0);                       // a fault in this page is reported, not hidden as a network problem
        failed += 1;
        if (failed >= 2 && this.online) { this.online = false; this.changed(); }
        await new Promise<void>((resolve) => { const t = window.setTimeout(resolve, retryDelay(failed - 1)); this.wake = () => { window.clearTimeout(t); resolve(); }; });
        this.wake = null;
      } finally { window.clearTimeout(timer); }
    }
  }
  protected end(why: Ended): void { if (!this.running) return; this.stop(); this.onEnded(why); }

  // ---------------------------------------------------------------------------------------------------------------------------- taking an answer
  take(answer: SyncAnswer): void {
    if (answer.schema !== CONTRACT) { this.end("outdated"); return; }
    this.cursor = answer.cursor;
    this.offset = answer.serverTime - Date.now();
    if (answer.unchanged) return;
    if (answer.closed) { this.end("closed"); return; }
    this.you = answer.you ?? null;
    this.room = answer.room ?? null;
    this.admin = answer.admin ?? null;
    for (const e of answer.events ?? []) { const told = tell(e, this.room?.seats, this.viewer ?? this.you?.seat ?? null); if (told) this.said(told, e.at, e.id); }
    this.takeMatch(answer.match ? { ...answer.match, decisions: [], current: true } : null);
    this.changed();
    this.settle();
  }

  protected said(told: Told, at = this.serverNow(), id = 0): void {
    this.lines.push({ ...told, at, id });
    if (this.lines.length > NEWS_KEPT) this.lines.splice(0, this.lines.length - NEWS_KEPT);
    if (!told.loud) return;
    toast(told.text, { timeoutMs: 4000 });
    if (told.side !== null) document.querySelector(".toasts")?.lastElementChild?.classList.add("of-player", `p${told.side}`);
  }

  private takeMatch(view: MatchView | null): void {
    if (!view) {
      if (this.match) { this.stopPlayback(false); this.match = null; this.history = []; this.selected = null; this.reviewing = null; this.stageKey = ""; this.onChoiceOver(); }
      return;
    }
    const key = `${view.id}/${this.stage}/${view.board.turn}`;
    if (this.match?.id !== view.id || this.match.viewer !== view.viewer) {
      this.stageKey = key;
      this.adopt(view);
      return;
    }
    const fresh = this.merge(view);
    this.match = view;
    if (fresh.length) this.reviewing = null;
    if (key !== this.stageKey) {
      this.stageKey = key;
      this.selected = null;
      this.advice = null;
      if (this.stage === "planning") this.newDraft(view);
    }
    if (fresh.length) this.play(fresh);
  }

  /** Everything that waits for the board to be still: telling the host that the turn has been shown, the secret decision, the result. */
  protected settle(): void {
    if (this.playing || this.queue.length) return;
    const m = this.match;
    const key = m ? `${m.id}/${m.board.turn}/${m.history.length}` : "";
    if (this.canChoose) { if (this.choiceShown !== key) { this.choiceShown = key; this.onChoiceNeeded(); } } else if (this.stage !== "choice") this.onChoiceOver();
    if (m?.phase === "over" && this.gameOverShownFor !== m.id) { this.gameOverShownFor = m.id; this.onGameOver(); }
  }
  protected override afterPlayback(): void { this.settle(); }

  // ---------------------------------------------------------------------------------------------------------------------------- what the local game does with its own server
  override async refreshSlai(): Promise<void> { /* a table shows no SLAI internals */ }
  override async refreshGames(): Promise<void> { /* nor the host's saved games */ }
}

// ------------------------------------------------------------------------------------------------------------------------------------ a player's own device
const KEEP = { prefs: "chronos.table.prefs", formations: "chronos.table.formations", draft: "chronos.table.draft" } as const;
function kept<T>(key: string, fallback: T): T {
  try { const raw = window.localStorage.getItem(key); return raw === null ? fallback : JSON.parse(raw) as T; } catch { return fallback; }
}
function keep(key: string, value: unknown): boolean {
  try { window.localStorage.setItem(key, JSON.stringify(value)); return true; } catch { return false; }
}
interface Draft { match: string; stage: string; turn: number; moves?: PlanMove[]; pieces?: PlanMove[]; army?: [number, number]; key?: string }

const DEVICE_PREFS: Prefs = {
  mode: "player-slai", side: 0, npc_level: "veteran", size: 9, learning: "off", think: "normal", theme: "dark", scale: 1, motion: "system", show_reasoning: true, show_threats: false, playback_ms: 650,
  confirm_resign: true, view: "2d", board_style: "dark", piece_labels: true,
};
export function devicePrefs(): Prefs {
  const saved = kept<Record<string, unknown>>(KEEP.prefs, {});
  const out: Prefs = { ...DEVICE_PREFS };
  for (const [name, value] of Object.entries(saved ?? {})) if (name in out && typeof value === typeof out[name]) out[name] = value;
  return out;
}

export class PlayerTable extends Table {
  protected readonly path = "/table/sync";
  private draftText = "";
  private acknowledged = "";

  constructor(boot: PublicBoot) {
    super();
    // The parts of the local game's start-up answer that a guest does not get are stated as absent, so shared components show nothing for them.
    this.boot = { ...boot, app: { ...boot.app, slai: {} }, prefs: devicePrefs(), recovered: false, restored: false, modes: [], slai: { available: false, learning: { mode: "off", available: false }, agents: null },
                  current: null, storage: { dataDir: "" }, limits: { maxAutoTurns: 0 } } satisfies Bootstrap;
    this.prefs = this.boot.prefs;
  }
  override get viewer(): Side | null { return this.match?.viewer ?? null; }
  get waiting(): boolean { return this.you?.status === "waiting"; }

  protected override storePrefs(patch: Partial<Prefs>): Promise<Prefs> {
    const next = { ...this.prefs, ...patch };
    keep(KEEP.prefs, next);
    return Promise.resolve(next);
  }

  /** Send a command with its own id. If the connection fails the same command is repeated: the server recognises it and does nothing twice. */
  private async command(name: string, body: Record<string, unknown> = {}): Promise<boolean> {
    const bytes = crypto.getRandomValues(new Uint8Array(12));                         // randomUUID does not exist on an unencrypted local page
    const id = `c-${Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("")}`;
    for (let attempt = 0; ; attempt++) {
      try { await seatApi.command(name, { ...body, command: id }); return true; }
      catch (error) {
        if (!(error instanceof ApiError) || error.code !== "offline") throw error;
        if (attempt >= 4) throw new Error("The host cannot be reached. Check your network connection and try again.");
        await new Promise((resolve) => { window.setTimeout(resolve, retryDelay(attempt)); });
      }
    }
  }

  setReady(ready: boolean): Promise<unknown> { return this.run(() => this.command("ready", { ready })); }
  async leaveTable(): Promise<void> {
    try { await seatApi.leave(); } catch (error) { if (!(error instanceof ApiError) || error.status !== 401) { this.fail(error); return; } }
    this.end("gone");
  }
  override async confirmDeployment(): Promise<void> {
    const m = this.match, side = this.viewer;
    if (!m || side === null || !this.canDeploy || this.deploymentProblem) return;
    if (await this.run(() => this.command("deployment", { match: m.id, formation: "custom", pieces: this.formationPieces, scouts: this.armyScouts, cavalry: this.armyCavalry, confirmed: true }))) {
      if (m.deployment) m.deployment.confirmed[side] = true;
      this.changed();
    }
  }
  override async sendPlan(): Promise<void> {
    const m = this.match, side = this.viewer;
    if (!m || side === null || !this.canPlan) return;
    const moves = this.draft.moves.map((mv) => ({ ...mv }));
    if (await this.run(() => this.command("plan", { match: m.id, turn: m.board.turn, plan: moves }))) { m.planned[side] = true; m.ownPlan ??= moves; this.selected = null; this.changed(); }
  }
  override async sendChoice(choice: "continue" | "stop"): Promise<void> {
    const m = this.match, side = this.viewer;
    if (!m || side === null) return;
    if (await this.run(() => this.command("choice", { match: m.id, turn: m.board.turn, choice }))) { m.needsChoice[side] = false; this.changed(); }
  }
  override async resign(): Promise<void> {
    const m = this.match;
    if (m && this.viewer !== null) await this.run(() => this.command("resign", { match: m.id }));
  }
  override async askAdvice(): Promise<void> {
    const m = this.match;
    if (!m || !this.canPlan) return;
    const turn = m.board.turn;
    const out = await this.run(() => seatApi.advice(m.id, turn));
    if (out && this.match?.id === m.id && this.match.board.turn === turn && this.canPlan) { this.advice = out; this.changed(); }
  }

  // ---------------------------------------------------------------------------------------------------------------------------- the player's own formations and unfinished work
  protected override async readFormations(): Promise<FormationCatalog> {
    const catalog = await seatApi.formations();
    return { ...catalog, saved: usableFormations(this.keptFormations(), catalog, this.size, this.viewer ?? 0) };
  }
  private keptFormations(): KeptFormation[] { const all = kept<unknown>(KEEP.formations, []); return Array.isArray(all) ? all.filter(validKept) : []; }
  protected override storeFormation(previous?: string): Promise<{ saved: FormationCatalog["saved"] }> {
    const catalog = this.formationCatalog, side = this.viewer;
    if (!catalog || side === null) return Promise.reject(new Error("The deployment editor is not ready."));
    const next = keepFormation(this.keptFormations(), this.formationName, this.formationPieces, [this.armyScouts, this.armyCavalry], catalog.zone, this.size, side, previous);
    if (!keep(KEEP.formations, next)) return Promise.reject(new Error("This browser does not allow saving. You can still use the arrangement in this match."));
    return Promise.resolve({ saved: usableFormations(next, catalog, this.size, side) });
  }

  override changed(): void { this.keepDraft(); super.changed(); }
  private keepDraft(): void {
    const m = this.match;
    if (!m) return;
    let draft: Draft | null = null;
    if (this.canPlan) draft = { match: m.id, stage: "planning", turn: m.board.turn, moves: this.draft.moves };
    else if (this.canDeploy && this.formationCatalog) draft = { match: m.id, stage: "deployment", turn: 0, pieces: this.formationPieces, army: [this.armyScouts, this.armyCavalry], key: this.formationKey };
    if (!draft) return;
    const text = JSON.stringify(draft);
    if (text !== this.draftText) { this.draftText = text; keep(KEEP.draft, draft); }
  }
  /** A new turn starts with an empty plan, or with the one that was unfinished on this device when the page was closed or reloaded. */
  protected override newDraft(view: MatchView): void {
    super.newDraft(view);
    const d = kept<Draft | null>(KEEP.draft, null);
    if (d?.match === view.id && d.stage === "planning" && d.turn === view.board.turn && this.stage === "planning" && Array.isArray(d.moves) && d.moves.length) this.draft.load(d.moves);
  }
  protected override editorReady(): void {
    const m = this.match, d = kept<Draft | null>(KEEP.draft, null);
    if (!m || d?.match !== m.id || d.stage !== "deployment" || !d.army || !Array.isArray(d.pieces)) return;
    if (!this.formationCatalog?.armies.some((a) => a.scouts === d.army?.[0] && a.cavalry === d.army[1])) return;
    [this.armyScouts, this.armyCavalry] = d.army;
    this.formationPieces = d.pieces;
    this.formationKey = d.key ?? "custom";
  }

  protected override settle(): void {
    super.settle();
    const m = this.match;
    if (this.playing || this.queue.length || !m || this.stage !== "playback" || this.you?.seat == null) return;
    const last = this.history[this.history.length - 1];
    const key = `${m.id}/${this.history.length}/${last?.slots.length ?? 0}/${last?.choices ? 1 : 0}`;
    if (key === this.acknowledged) return;
    this.acknowledged = key;
    seatApi.played(m.id, this.history.length).catch(() => { this.acknowledged = ""; });          // without it the next stage starts a little later, when the time for the playback is up
  }
}

// ------------------------------------------------------------------------------------------------------------------------------------ the hosting computer
export class HostTable extends Table {
  protected readonly path: string;
  constructor(readonly id: string, boot: Bootstrap, prefs: Prefs) {
    super();
    this.path = `/rooms/${id}`;
    this.boot = boot;
    this.prefs = { ...prefs };
  }
  override get shared(): boolean { return true; }
  override get viewer(): Side | null { return null; }
  protected override storePrefs(patch: Partial<Prefs>): Promise<Prefs> { return api.savePrefs(patch); }

  configure(config: Partial<RoomConfig>): Promise<unknown> { return rooms.configure(this.id, config); }
  newPin(): Promise<unknown> { return this.run(() => rooms.newPin(this.id)); }
  internet(open: boolean): Promise<unknown> { return this.run(() => rooms.internet(this.id, open)); }
  person(who: string, action: string, side?: Side): Promise<unknown> { return this.run(() => rooms.person(this.id, who, side === undefined ? { action } : { action, seat: side })); }
  act(action: string, more: { seat?: Side; swap?: boolean } = {}): Promise<unknown> { return this.run(() => rooms.act(this.id, { action, ...more })); }
  protected override end(why: Ended): void { this.room = null; this.admin = null; super.changed(); super.end(why); }          // open dialogs about the room close
  async close(): Promise<void> {
    if (await this.run(() => rooms.end(this.id))) this.end("closed");
  }
}
