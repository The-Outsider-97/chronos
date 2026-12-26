/** The shapes the Chronos server sends (see ``match.py``, ``rules.py`` and ``app.py``). Plans are secret until a turn is played: nothing here ever carries a
 *  pending plan of the other side, only the records of turns already resolved. */

export type Side = 0 | 1;
export type Kind = "scout" | "warden" | "strategos" | "cavalry";
export type SeatKind = "player" | "npc" | "slai";
export type ModeKey = "player-slai" | "npc-slai" | "player-npc" | "slai-slai";
/** Hosted matches add the match of two people; the local game never has it. */
export type MatchMode = ModeKey | "player-player";
export type Phase = "deployment" | "planning" | "choice" | "over";
export type Learning = "off" | "evaluate" | "train";

export interface Seat { kind: SeatKind; level?: string; name?: string }
export interface Piece { id: string; side: Side; kind: Kind; tile: number }
export interface Required { min: number; max: number; slots?: number; maxDelays?: number }
export interface BoardView {
  size: number; turn: number; suddenDeath: boolean; strategoiGone: boolean;
  points: [number, number]; pieces: Piece[]; centreHolder: Side | null;
  scoringPotential?: [number, number] | null; alternativeVictory?: boolean;
}
export interface Outcome { kind: "win" | "draw" | "mutual"; winner: Side | null; reason: string; detail: string }

/** A move as the server records it in a turn (``from`` is null for a move voided because the piece was already gone). */
export interface MoveRecord { side: Side; piece: string; from: number | null; to: number; outcome: string; eliminated: string[] }
export interface SlotRecord { slot: number; moves: MoveRecord[]; eliminated: string[]; points: [number, number]; scoringPotential?: [number, number]; alternativeVictory?: boolean }
export interface PlanMove { piece: string; to: [number, number]; action?: "delay" }
/** A starting army of a board: ``scouts`` Scouts and ``cavalry`` Cavalry, the Strategos, and Wardens for every other piece. ``kinds`` is the kind of each of the
 *  side's piece identifiers (1..capacity); ``predefined`` are the five predefined arrangements of this army on this board. */
export interface Army { scouts: number; cavalry: number; wardens: number; label: string; kinds: Kind[]; predefined: Array<{ key: string; label: string; pieces: PlanMove[] }> }
export interface FormationCatalog {
  armies: Army[]; saved: Array<{ name: string; scouts: number; cavalry: number; pieces: PlanMove[] }>; zone: number[];
  /** The board's army size, its home ranks per side, and whether this match has Cavalry. */
  capacity: number; rows: number; cavalry: boolean;
}
export interface TurnRecord {
  turn: number; suddenDeath: boolean; before: number[]; plans: [PlanMove[], PlanMove[]]; slots: SlotRecord[];
  choices: [string, string] | null; outcome: Outcome | null; after: number[]; points: [number, number]; note?: string;
  scoringPotential?: [number, number]; alternativeVictory?: boolean; rulesVersion?: string;
  scoringPotentialBefore?: [number, number]; alternativeVictoryBefore?: boolean;
}

export interface Stats { [key: string]: number }
export interface StyleValue { style: string; value: number; worst: number; risk: number; moves: number }
export interface Tactic { id: string; note: string; favors: Record<string, number> }
export interface OpponentView {
  key: string; ruleSet?: string; games: number; turnsSeen: number; confidence: number; distribution: Record<string, number>; likelyStyle: string; movesMean: number;
  strategosRate: number; forecastHits: number; forecastTotal: number; features: Record<string, number>;
  /** Adaptation (absent from models saved before it): changes of habit detected, how the forecast is calibrated, and which armies the opponent starts with. */
  shifts?: number; calibration?: { beta: number; brierRaw: number; brier: number }; armyCounts?: Record<string, number>;
}
/** One adviser of SLAI's council: how much it counted, the style it argued for and how much of its advice was the plan that was drawn. */
export interface Adviser { key: string; label: string; share: number; style: string; styleLabel: string; backed: number; expected: number; record: [number, number] }
/** How the SLAI agents came to a plan together (since 3.7), and once the turn was played: how good everybody's advice was. */
export interface CouncilView {
  lead: string | null; advisers: Adviser[]; stopped: number; tuning: Record<string, number>; counter?: { made: number; played: boolean; odds: number };
  forecast: { styles: Record<string, number>; likely: string; likelyLabel: string; models: Record<string, number>; trust: number; aim: number; how: string };
  campaign: { key: string; label: string; step: string; stepLabel: string; since: number; why: string; steps: Array<{ label: string; current: boolean }>; backed: boolean } | null;
  givenUp: { label: string; why: string | null } | null;
  review?: { played: string; playedLabel: string; expected: number; hit: boolean; values: Record<string, number>; council: number; best: string; adaptive: string; tuning: Record<string, number> };
}
/** What the SLAI player thought about one of its turns (stored only once the turn has been played). */
export interface Explanation {
  kind?: string; turn: number; side: number; style?: string; styleLabel?: string; learnerChose?: string | null;
  learner?: { mode: string; used: boolean; /** Whether the choice counted (records before 3.6 do not say). */ say?: boolean; probability?: number; greedy?: boolean; policy?: string };
  ms?: number; stages?: Record<string, string>; tags?: string[]; tactics?: Tactic[]; masked?: string[]; priors?: Record<string, number>;
  styleValues?: Record<string, number>; opponent?: OpponentView;
  search?: {
    samples: number; simulations: number; candidates: number; securityLevel: number; lambda: number; probability: number; overridden: boolean; truncated: boolean;
    /** Added with the search-coverage fields; absent from records written before them. ``columns`` is the number of opponent plans the matrix game was solved over. */
    cacheHits?: number; evaluations?: number; exhaustiveOpponent?: boolean; columns?: number; stratifiedColumns?: number; lookaheadTurns?: number;
    securityUpperBound?: number | null; primalDualGap?: number | null; finalWorstCase?: number | null; degenerate?: boolean;
    effort?: { samples: number; perStyle: number; governor: { load: number; target: number; scale: number; before: number; cut: boolean } | null };
  };
  plan?: { value: number; worstQuarter: number; strategosRisk: number; winChance: number; loseChance: number; moves: number; slots?: number; delays?: number; worstColumn?: number | null; sampledColumns?: number };
  risk?: string; alternatives?: StyleValue[]; council?: CouncilView;
}
/** What the server keeps about each computer decision once its turn has been played: ``slai`` carries the reasoning, ``npc`` the level, ``learning`` what the
 *  finished game did to the policy (``side`` is -1 for it). */
export interface Decision { turn: number; side: number; kind: "slai" | "npc" | "learning" | "choice"; level?: string; explanation?: Explanation; learning?: LearningOutcome; choice?: string }
export interface LearningOutcome { status?: string; head?: { updated?: boolean; skip_reason?: string | null } & Record<string, unknown>; [key: string]: unknown }

export interface MatchView {
  id: string; mode: MatchMode; modeLabel: string; seats: [Seat, Seat]; seed: number | null; phase: Phase;
  rules: { size: number; movesPerTurn: number; winPoints: number; maxTurns: number; tacticalDelays?: boolean; maxDelays?: number; capacity?: number; deploymentRows?: number; cavalry?: boolean };
  deployment?: { confirmed: [boolean, boolean]; formations: string[] | null; armies?: Array<[number, number]> | null };
  initialPosition?: number[] | null;
  board: BoardView; planned: [boolean, boolean]; needsChoice: [boolean, boolean]; required: [Required, Required];
  outcome: Outcome | null; history: TurnRecord[]; historyFrom: number; turns: number; viewer: Side | null;
  decisions: Decision[]; log: string[]; current: boolean;
  /** In a multiplayer match: the sides whose pieces this recipient may not see yet, and their own plan once it is locked in. */
  concealed?: Side[]; ownPlan?: PlanMove[] | null;
}
export interface MatchSummary {
  id: string; mode: MatchMode; modeLabel: string; seats: [Seat, Seat]; turns: number; phase: Phase; winner: Side | null; reason: string | null;
  points: [number, number]; pieces: [number, number]; created: number; size: number;
}
export interface ScoreGroup { matchup: string; a: string; b: string; games: number; winsA: number; winsB: number; draws: number; avgTurns: number; reasons: Record<string, number> }
export interface Scoreboard { games: number; groups: ScoreGroup[] }

export interface Prefs { mode: ModeKey; side: Side; npc_level: string; size: number; learning: Learning; think: string; [key: string]: unknown }
export interface AgentStatus {
  state: string; class: string; error: string | null; calls: number; ok: number; failures: number; timeouts: number; skipped: number; breakerOpen: boolean;
  lastError: string | null; ladder: { initialized: boolean; healthy: boolean; called: boolean; executed: boolean }; latencyMs: { p50: number | null; p95: number | null; max: number | null };
  label: string; purpose: string;
}
/** The independent re-check of a claim by the Evaluation Agent, or why there is none. */
export interface IndependentCheck {
  status: "checked" | "not checked"; reason?: string; profile?: string; verdict?: string; cases?: number; games?: number; errorRatio?: number | null; violations?: number;
  gates?: Array<{ gate: string; value: number | null; limit: number | null; passed: boolean | null }>;
}
export interface BridgeStatus {
  ready: number; total: number; agents: Record<string, AgentStatus>;
  governance?: { gate: string; authorised: number; blocked: number; refused: Record<string, string> };
  telemetry: { batchesSent: number; pending: number };
  checks?: Record<string, IndependentCheck>;
}
export interface LearningStatus {
  mode: Learning; available: boolean; error?: string | null; schema?: string; stateDir?: string; checkpointDir?: string | null; saveProblem?: string | null; live?: number; ledger?: number;
  head?: { policyId: string; trainingStep: number; consumedEpisodes: number; consumedTransitions: number; parameterHash: string; parametersChangedThisRun: boolean; restore: string;
           lastUpdate: { updated: boolean | null; skip_reason: string | null; grad_norm: number | null; mean_return: number | null } };
  pipeline?: { decisionsRecorded: number; rewardEventsRecorded: number; episodesFinished: number; optimizerSteps: number; parametersChanged: boolean; checkpointsSaved: number; checkpointsRestored: number };
}
export interface SlaiStatus {
  available: boolean; stats?: Stats; config?: { thinkMs: number; samples: number; perStyle: number; styleBonus: number; balance?: number | null; lookaheadTurns?: number; evaluation?: string }; last?: Explanation;
  tactics?: { opened: boolean; tactics: number; searches: number; errors: number; lastError: string | null };
  learning?: LearningStatus; agents?: BridgeStatus;
  /** The test that gave one exact policy a say, if there was one. */
  promotion?: { promoted: boolean; parameterHash: string; score: number } | null;
  /** Per game and seat: the budget governor's state. ``deployment``: what the SLAI player last chose to start with, by seat. */
  control?: Record<string, { scale: number; target: number; load: number; decisions: number; cuts: number; saturated: number }>;
  deployment?: Record<string, { basis?: string; scouts: number; cavalry?: number; formation: string; arms: number; gamesRecorded: number; prior: number; score: number }>;
}
export interface NpcLevel { key: string; label: string; blurb?: string }
export interface Bootstrap {
  app: { name: string; version: string; slai: Record<string, unknown> }; prefs: Prefs; recovered: boolean; restored: boolean;
  modes: Array<{ key: ModeKey; label: string }>; npcLevels: NpcLevel[]; sizes: number[]; styles: Array<{ key: string; label: string }>;
  /** The boards the game is played on: army size, home ranks per side, and whether a match on it may have Cavalry. */
  boards: Board[];
  rules: { movesPerTurn: number; winPoints: number; maxTurns: number; values: number[]; scoreValues: number[]; kinds: string[];
    movementLimits?: number[]; tacticalDelays?: boolean; maxDelays?: number; formations?: Array<{ key: string; label: string }>;
    armyLimits: { scoutsMin: number; scoutsMax: number; cavalryMax: number }; classicScouts?: number; classicArmy?: [number, number]; npcRandomArmies?: boolean };
  slai: { available: boolean; learning: LearningStatus; agents: BridgeStatus | null }; current: MatchSummary | null; storage: { dataDir: string }; limits: { maxAutoTurns: number };
  models: { styles: Array<{ key: string; label: string }>; available: boolean };
}
export interface Board { size: number; capacity: number; rows: number; cavalry: boolean }
export interface Played { match: MatchView; turnsPlayed: number }
export interface Advice { plan: PlanMove[]; explanation: Explanation }

// ------------------------------------------------------------------------------------------------------------------------------------ multiplayer (multiplayer.py, lan.py)
export type Stage = "lobby" | "deployment" | "planning" | "resolving" | "playback" | "choice" | "complete" | "closed";
export interface SeatConfig { kind: SeatKind; level?: string }
export interface RoomConfig {
  rules: { size: number; movesPerTurn: number; tacticalDelays: boolean; cavalry: boolean; winPoints: number; maxTurns: number };
  seats: [SeatConfig, SeatConfig];
  /** Seconds, 0 for no limit. */
  timers: { deployment: number; planning: number; choice: number };
  onTimeout: "wait" | "assist" | "forfeit"; graceSeconds: number; onDisconnect: "pause" | "forfeit" | "takeover"; spectators: boolean; advice: boolean;
}
export interface SeatView extends SeatConfig { name: string | null; taken: boolean; ready: boolean; connected: boolean; autopilot: boolean; committed: boolean }
export interface RoomView {
  stage: Stage; number: number; config: RoomConfig; seats: [SeatView, SeatView]; spectators: number; paused: { reason: string; since: number } | null;
  /** Server time in milliseconds. */
  deadline: number | null; pin: string; pinExpires: number;
}
export interface TableEvent {
  id: number; type: string; at: number; who?: string; name?: string; role?: string; seat?: Side | null; seats?: Side[]; stage?: string; turn?: number; reason?: string; policy?: string;
  ready?: boolean; on?: boolean; why?: string; how?: string; swap?: boolean; number?: number; attempts?: number;
}
export interface You { id: string; name: string; role: "player" | "spectator"; status: "waiting" | "admitted" | "rejected"; seat: Side | null; ready: boolean }
export interface Person { id: string; name: string; role: "player" | "spectator"; status: "waiting" | "admitted"; seat: Side | null; ready: boolean; connected: boolean; joined: number;
  /** Came in from the internet; and what SLAI found strange about the name (null: nothing). */
  remote: boolean; warning: string[] | null }
/** The way in for players from afar. ``answers``: whether the public address led back here (null while that is checked). */
export interface InternetView { state: "off" | "starting" | "open" | "failed"; url: string | null; reason: string | null; qr?: string[]; answers?: boolean | null; visitors?: number }
/** SLAI's watch over the door. ``outside``: devices shut out right now. */
export interface SentinelView { state: "off" | "idle" | "loading" | "ready" | "unavailable"; reason: string | null; checked: number; flagged: number; shutOut: number; outside: number; dropped: number }
export interface NetworkAddress { address: string; interface: string; kind: "wired" | "wireless" | "virtual"; default: boolean; linkLocal: boolean }
export interface NetworkView {
  addresses: NetworkAddress[]; open: boolean; url: string | null; address?: string; port?: number; encrypted?: boolean; localUrl?: string | null;
  /** Whether the address answered this computer's own check (null while it runs), and how many other devices have reached it. */
  answers?: boolean | null; visitors?: number; stillThere?: boolean; internet: InternetView;
}
export interface Admin { id: string; admissionClosed: boolean; unsaved: string | null; network: NetworkView | null; qr: string[] | null; absent: Side[]; thinking: Side[]; people: Person[]; sentinel: SentinelView }
/** One answer of the table: everything this recipient may know, consistent as of ``cursor``. */
export interface SyncAnswer {
  schema: string; serverTime: number; cursor: number; unchanged?: boolean; closed?: boolean; you?: You | null; resync?: boolean; room?: RoomView;
  match?: (Omit<MatchView, "decisions" | "current">) | null; events?: TableEvent[]; admin?: Admin;
}
export interface Overview {
  rooms: Array<{ id: string; stage: Stage; size: number; pin: string; names: string[] }>;
  recoverable: Array<{ id: string; updated: number; stage: string | null; size: number | null; names: string[] }>;
  roomsMax: number; network: NetworkView | null; defaults: RoomConfig; policies: { onTimeout: string[]; onDisconnect: string[] };
}
/** What a player's device needs to draw the game (``public_boot``): no settings, folders or saved games of the host. */
export type PublicBoot = Pick<Bootstrap, "npcLevels" | "sizes" | "styles" | "boards" | "rules" | "models"> & { app: { name: string; version: string } };
export interface Hello { contract: string; app: { name: string; version: string }; joined: boolean; remote: boolean; boot: PublicBoot | null }
