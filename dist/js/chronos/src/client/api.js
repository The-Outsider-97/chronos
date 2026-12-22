import { ApiError, createClient, markerHeader, queryString } from "../../../tools/web/src/api.js";
const client = createClient({ slug: "chronos" });
export { ApiError };
/** Every server operation Chronos uses, typed. */
export const api = {
    bootstrap: () => client.get("/bootstrap"),
    current: () => client.get("/matches/current"),
    matches: () => client.get("/matches", { limit: 40 }),
    match: (id) => client.get(`/matches/${id}`),
    newGame: (game) => client.post("/matches", game),
    formations: (id) => client.get(`/matches/${id}/formations`),
    saveFormation: (id, side, pieces, name, army, previous) => client.put(`/matches/${id}/formations`, { side, pieces, name, scouts: army[0], cavalry: army[1], previous }),
    deploy: (id, side, pieces, army) => client.post(`/matches/${id}/deployment`, { side, formation: "custom", pieces, scouts: army[0], cavalry: army[1], confirmed: true }),
    select: (id) => client.post(`/matches/${id}/select`),
    remove: (id) => client.del(`/matches/${id}`),
    plan: (id, side, plan) => client.post(`/matches/${id}/plan`, { side, plan }),
    choice: (id, side, choice) => client.post(`/matches/${id}/choice`, { side, choice }),
    step: (id) => client.post(`/matches/${id}/step`),
    auto: (id, turns) => client.post(`/matches/${id}/auto`, { turns }),
    resign: (id, side) => client.post(`/matches/${id}/resign`, { side }),
    advice: (id, side) => client.post(`/matches/${id}/advice`, { side }),
    exportGame: (id) => client.download(`/matches/${id}/export`),
    slai: () => client.get("/slai"),
    setLearning: (mode) => client.put("/learning", { mode }),
    flushLearning: () => client.post("/learning/flush"),
    opponents: () => client.get("/opponents"),
    forgetOpponents: () => client.del("/opponents"),
    prefs: () => client.get("/prefs"),
    savePrefs: (patch) => client.put("/prefs", patch),
    backup: () => client.post("/backups"),
    models: () => client.get("/models"),
    board: (style, size) => client.get(`/models/${style}/board/${size}`),
    pieces: (style) => client.get(`/models/${style}/pieces`),
};
/** What the host's own page can do with its rooms (only the local server has these). */
export const rooms = {
    overview: () => client.get("/rooms"),
    create: (config) => client.post("/rooms", config),
    recover: (id, address) => client.post(`/rooms/${id}/recover`, address ? { address } : {}),
    configure: (id, config) => client.put(`/rooms/${id}/config`, config),
    newPin: (id) => client.post(`/rooms/${id}/pin`),
    internet: (id, open) => client.post(`/rooms/${id}/internet`, { open }),
    person: (id, person, body) => client.post(`/rooms/${id}/people/${person}`, body),
    act: (id, body) => client.post(`/rooms/${id}/action`, body),
    end: (id) => client.del(`/rooms/${id}`),
};
/** What a player's device can do (only the table server on the network has these). */
export const seat = {
    hello: () => client.get("/table/hello"),
    join: (body) => client.post("/table/join", body),
    formations: () => client.get("/table/formations"),
    command: (name, body) => client.post(`/table/${name}`, body),
    played: (match, turns) => client.post("/table/played", { match, turns }),
    advice: (match, turn) => client.post("/table/advice", { match, turn }),
    leave: () => client.post("/table/leave"),
};
/** Ask a table for news and wait for the answer. Its own request because it must be possible to give up on one that hangs (a phone that slept, a network that went away). */
export async function news(path, query, signal) {
    let answer;
    let status = 0;
    try {
        const response = await fetch(`/api${path}${queryString(query)}`, { headers: { Accept: "application/json", [markerHeader("chronos")]: "1" }, credentials: "same-origin", cache: "no-store", signal });
        status = response.status;
        answer = await response.json();
    }
    catch (cause) {
        throw new ApiError(status, "offline", "The connection to the host was lost.", undefined, String(cause));
    }
    if (answer.ok && answer.data)
        return answer.data;
    throw new ApiError(status, answer.error?.code ?? "http_error", answer.error?.message ?? `The host answered ${status}.`, answer.error?.hint, answer.error?.details);
}
