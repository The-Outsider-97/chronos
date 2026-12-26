import { ApiError, createClient, markerHeader, queryString } from "../../../tools/web/src/api.js";
import type { BoardPack, ModelsInfo, PiecesPack } from "./model3d.js";
import type { Advice, Bootstrap, FormationCatalog, Learning, Hello, MatchSummary, MatchView, NpcLevel, OpponentView, Overview, Played, PlanMove, Prefs, PublicBoot, RoomConfig, Scoreboard, Side, SlaiStatus, SyncAnswer } from "./types.js";

const client = createClient({ slug: "chronos" });
export { ApiError };

export interface NewGame { mode: string; side: Side; npcLevel: string; size: number; movesPerTurn?: number; tacticalDelays?: boolean; cavalry?: boolean }

/** Every server operation Chronos uses, typed. */
export const api = {
  bootstrap: () => client.get<Bootstrap>("/bootstrap"),
  current: () => client.get<{ match: MatchView | null }>("/matches/current"),
  matches: () => client.get<{ matches: MatchSummary[]; scoreboard: Scoreboard }>("/matches", { limit: 40 }),
  match: (id: string) => client.get<{ match: MatchView }>(`/matches/${id}`),
  newGame: (game: NewGame) => client.post<{ match: MatchView }>("/matches", game),
  formations: (id: string) => client.get<FormationCatalog>(`/matches/${id}/formations`),
  saveFormation: (id: string, side: Side, pieces: PlanMove[], name: string, army: [number, number], previous?: string) => client.put<{ saved: FormationCatalog["saved"] }>(`/matches/${id}/formations`, { side, pieces, name, scouts: army[0], cavalry: army[1], previous }),
  deploy: (id: string, side: Side, pieces: PlanMove[], army: [number, number]) => client.post<{ match: MatchView }>(`/matches/${id}/deployment`, { side, formation: "custom", pieces, scouts: army[0], cavalry: army[1], confirmed: true }),
  select: (id: string) => client.post<{ match: MatchView }>(`/matches/${id}/select`),
  remove: (id: string) => client.del<{ removed: string }>(`/matches/${id}`),
  plan: (id: string, side: Side, plan: PlanMove[]) => client.post<Played>(`/matches/${id}/plan`, { side, plan }),
  choice: (id: string, side: Side, choice: "continue" | "stop") => client.post<Played>(`/matches/${id}/choice`, { side, choice }),
  step: (id: string) => client.post<Played>(`/matches/${id}/step`),
  auto: (id: string, turns: number) => client.post<Played>(`/matches/${id}/auto`, { turns }),
  resign: (id: string, side: Side) => client.post<{ match: MatchView }>(`/matches/${id}/resign`, { side }),
  advice: (id: string, side: Side) => client.post<Advice>(`/matches/${id}/advice`, { side }),
  exportGame: (id: string) => client.download(`/matches/${id}/export`),
  slai: () => client.get<SlaiStatus>("/slai"),
  setLearning: (mode: Learning) => client.put<unknown>("/learning", { mode }),
  flushLearning: () => client.post<{ flushed: { checkpoint?: string } }>("/learning/flush"),
  opponents: () => client.get<{ models: Record<string, OpponentView | { key: string; stored: boolean }> }>("/opponents"),
  forgetOpponents: () => client.del<{ reset: boolean }>("/opponents"),
  prefs: () => client.get<Prefs>("/prefs"),
  savePrefs: (patch: Partial<Prefs>) => client.put<Prefs>("/prefs", patch),
  backup: () => client.post<{ name?: string }>("/backups"),
  models: () => client.get<ModelsInfo>("/models"),
  board: (style: string, size: number) => client.get<BoardPack>(`/models/${style}/board/${size}`),
  pieces: (style: string) => client.get<PiecesPack>(`/models/${style}/pieces`),
};

/** What the host's own page can do with its rooms (only the local server has these). */
export const rooms = {
  overview: () => client.get<Overview>("/rooms"),
  create: (config: Partial<RoomConfig> & { address?: string }) => client.post<SyncAnswer>("/rooms", config),
  recover: (id: string, address?: string) => client.post<SyncAnswer>(`/rooms/${id}/recover`, address ? { address } : {}),
  configure: (id: string, config: Partial<RoomConfig>) => client.put<unknown>(`/rooms/${id}/config`, config),
  newPin: (id: string) => client.post<unknown>(`/rooms/${id}/pin`),
  internet: (id: string, open: boolean) => client.post<unknown>(`/rooms/${id}/internet`, { open }),
  person: (id: string, person: string, body: { action: string; seat?: Side }) => client.post<unknown>(`/rooms/${id}/people/${person}`, body),
  act: (id: string, body: { action: string; seat?: Side; swap?: boolean }) => client.post<unknown>(`/rooms/${id}/action`, body),
  end: (id: string) => client.del<unknown>(`/rooms/${id}`),
};

/** What a player's device can do (only the table server on the network has these). */
export const seat = {
  hello: () => client.get<Hello>("/table/hello"),
  join: (body: { pin: string; name: string; role: string; invite?: string }) => client.post<{ status: string; name: string; boot: PublicBoot }>("/table/join", body),
  formations: () => client.get<FormationCatalog>("/table/formations"),
  command: (name: string, body: Record<string, unknown>) => client.post<{ accepted: string; cursor: number; duplicate: boolean }>(`/table/${name}`, body),
  played: (match: string, turns: number) => client.post<{ cursor: number }>("/table/played", { match, turns }),
  advice: (match: string, turn: number) => client.post<Advice>("/table/advice", { match, turn }),
  leave: () => client.post<unknown>("/table/leave"),
};

/** Ask a table for news and wait for the answer. Its own request because it must be possible to give up on one that hangs (a phone that slept, a network that went away). */
export async function news(path: string, query: Record<string, string | number>, signal: AbortSignal): Promise<SyncAnswer> {
  let answer: { ok?: boolean; data?: SyncAnswer; error?: { code?: string; message?: string; hint?: string; details?: unknown } };
  let status = 0;
  try {
    const response = await fetch(`/api${path}${queryString(query)}`, { headers: { Accept: "application/json", [markerHeader("chronos")]: "1" }, credentials: "same-origin", cache: "no-store", signal });
    status = response.status;
    answer = await response.json() as typeof answer;
  } catch (cause) { throw new ApiError(status, "offline", "The connection to the host was lost.", undefined, String(cause)); }
  if (answer.ok && answer.data) return answer.data;
  throw new ApiError(status, answer.error?.code ?? "http_error", answer.error?.message ?? `The host answered ${status}.`, answer.error?.hint, answer.error?.details);
}
export type { NpcLevel };
