const finite = (v) => typeof v === "number" && Number.isFinite(v);
const pct = (v) => `${(v * 100).toFixed(0)}%`;
const num = (v, digits = 2) => (finite(v) ? v.toFixed(digits) : "–");
/** The rows of the "Search" block. Optional fields (reports written before they existed, or by a fallback) are simply omitted, never shown as zero. */
export function searchRows(search) {
    const columns = finite(search.columns) ? search.columns : search.samples;
    const kind = search.exhaustiveOpponent ? "every legal opponent plan" : finite(search.stratifiedColumns) && search.stratifiedColumns > 0
        ? `${columns} opponent plans (${search.stratifiedColumns} one per style, the rest sampled from the opponent model)` : `${columns} sampled opponent plans`;
    const rows = [["Simulated", `${search.simulations} games against ${kind}${search.truncated ? " (time-boxed: some candidates were not valued)" : ""}`]];
    rows.push(["Safe value in this sample", `${num(search.securityLevel)} (best guaranteed value against these ${columns} plans only)`]);
    if (search.lookaheadTurns && search.lookaheadTurns > 1)
        rows.push(["Future horizon", "One bounded simultaneous heuristic continuation; future play is approximate."]);
    if (finite(search.securityUpperBound)) {
        const gap = finite(search.primalDualGap) ? `; the mix is within ${num(search.primalDualGap, 3)} of the best possible` : "";
        rows.push(["Upper bound of this sample", `${num(search.securityUpperBound)}${gap}`]);
    }
    if (finite(search.finalWorstCase))
        rows.push(["Worst case of the final draw", `${num(search.finalWorstCase)} against the least favourable of these plans, for the plan drawn at random from the final mix`]);
    rows.push(["Equilibrium weight λ", num(search.lambda)], ["Overridden learner", search.overridden ? "yes, the search disagreed" : "no"]);
    if (search.degenerate)
        rows.push(["Note", "the final probabilities were degenerate; the best eligible plan was played"]);
    return rows;
}
/** The rows of the "Chosen plan" block: win and lose are shares of the sampled opponent plans, labelled as such. */
export function planRows(plan) {
    const columns = finite(plan.sampledColumns) ? plan.sampledColumns : null;
    const of = columns === null ? "of the sampled plans" : `of the ${columns} sampled plans`;
    const rows = [["Value", num(plan.value)], ["Worst quarter", num(plan.worstQuarter)], ["Strategos risk (sampled)", `${pct(plan.strategosRisk)} ${of}`],
        [`Sampled wins / losses`, `${pct(plan.winChance)} / ${pct(plan.loseChance)} ${of}`]];
    if (finite(plan.worstColumn))
        rows.push(["Worst single opponent plan", num(plan.worstColumn)]);
    rows.push(["Moves", String(plan.moves)]);
    if (finite(plan.slots))
        rows.push(["Execution slots", String(plan.slots)]);
    if (finite(plan.delays))
        rows.push(["Tactical delays", String(plan.delays)]);
    return rows;
}
