import { ApiError, createClient } from "../../../tools/web/src/api.js";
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
