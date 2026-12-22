/** The page a player opens on their own device: the PIN and a name, waiting for the host, then the match. It is all a remote device gets; the host's own page is ``main.ts``. */
import { h, labelled } from "../../../tools/web/src/dom.js";
import { ApiError, seat } from "./api.js";
import { mount, dress } from "./shell.js";
import { CONTRACT, PIN_LENGTH, inviteIn, pinInput, retryDelay } from "./table-logic.js";
import { playerParts } from "./table-panels.js";
import { PlayerTable, devicePrefs } from "./table.js";
const NAME_KEY = "chronos.table.name";
const remembered = () => { try {
    return window.localStorage.getItem(NAME_KEY) ?? "";
}
catch {
    return "";
} };
const remember = (name) => { try {
    window.localStorage.setItem(NAME_KEY, name);
}
catch { /* private browsing: asked again next time */ } };
const say = (error) => error instanceof ApiError ? (error.code === "offline" ? remote || location.protocol === "https:" ? "The host cannot be reached. Check your internet connection, and ask whether the host is still online." : "The host cannot be reached. Check that this device is on the same network as the host." : error.friendly) : error instanceof Error ? error.message : String(error);
/** The key in the host's link for players from afar (``#i=...``). It is kept for this tab and taken out of the address bar, so it is not on a screenshot or in the history. */
const INVITE_KEY = "chronos.table.invite";
let kept = "", remote = false;
const invited = () => { try {
    return window.sessionStorage.getItem(INVITE_KEY) ?? kept;
}
catch {
    return kept;
} };
function takeInvite() {
    const found = inviteIn(location.hash);
    if (!found)
        return false;
    kept = found;
    try {
        window.sessionStorage.setItem(INVITE_KEY, found);
    }
    catch { /* remembered until the page is closed */ }
    history.replaceState(null, "", location.pathname);
    return true;
}
let shown = null;
function page(...content) {
    shown?.dispose();
    shown = null;
    document.getElementById("root")?.replaceChildren(h("main", { class: "gate" }, h("div", { class: "brand" }, h("img", { attrs: { src: "/assets/logo.svg", alt: "", width: 56, height: 56 } }), h("div", {}, h("h1", { class: "neon", text: "CHRONOS" }), h("span", { class: "tag", text: "Clash of Wills" }))), ...content));
}
function form(message = "", kind = "info") {
    const invite = invited();
    if (remote && !invite) {
        page(h("div", { class: "card gate-card" }, h("h2", { text: "Open the host's link" }), message ? h("p", { text: message }) : null, h("p", { text: "To join from afar you need the complete link the host sent you, with everything after the # sign. Open it, or scan the code." })));
        return;
    }
    const pin = h("input", { class: "input pin-input", type: "text", attrs: { inputmode: "text", autocomplete: "off", autocapitalize: "characters", spellcheck: "false", maxlength: "8", enterkeyhint: "next", required: true } });
    const name = h("input", { class: "input", type: "text", value: remembered(), attrs: { autocomplete: "nickname", maxlength: "24", enterkeyhint: "go", required: true } });
    const watch = h("input", { type: "checkbox" });
    const note = h("p", { class: `gate-note ${kind}`, attrs: { role: kind === "error" ? "alert" : "status" }, text: message });
    const go = h("button", { class: "btn primary big", type: "submit", text: "Join Game" });
    const problem = (text) => { note.className = "gate-note error"; note.setAttribute("role", "alert"); note.textContent = text; };
    pin.addEventListener("input", () => { const clean = pinInput(pin.value); if (clean !== pin.value)
        pin.value = clean; });
    const box = h("form", { class: "card gate-card", attrs: { novalidate: true } }, h("h2", { text: "Join a match" }), labelled("Room PIN", pin, { hint: `The ${PIN_LENGTH} letters and digits the host gives you` }), labelled("Commander name", name), h("label", { class: "switch" }, watch, h("span", { text: "Only watch" })), go, note);
    box.addEventListener("submit", (event) => {
        event.preventDefault();
        if (pinInput(pin.value).length !== PIN_LENGTH) {
            problem(`Enter the ${PIN_LENGTH}-character PIN shown on the host's screen.`);
            pin.focus();
            return;
        }
        if (!name.value.trim()) {
            problem("Enter a commander name.");
            name.focus();
            return;
        }
        go.disabled = true;
        note.className = "gate-note info";
        note.textContent = "Checking the PIN ...";
        seat.join({ pin: pinInput(pin.value), name: name.value, role: watch.checked ? "spectator" : "player", ...(remote ? { invite } : {}) })
            .then((joined) => { remember(joined.name); sit(joined.boot); })
            .catch((error) => { problem(say(error)); pin.select(); })
            .finally(() => { go.disabled = false; });
    });
    page(box, h("p", { class: "small muted gate-foot", text: remote ? "This connection is encrypted on the way to Cloudflare, which passes it on to the host. Do not use a password as a name." : location.protocol === "https:" ? "This connection is encrypted." : "This connection is not encrypted: others on the same network could read what you send. Play only on a network you trust, and do not use a password as a name." }));
    (pin.value ? name : pin).focus();
}
function outdated() {
    page(h("div", { class: "card gate-card" }, h("h2", { text: "Reload this page" }), h("p", { text: "The host runs a different version of Chronos than this page." }), h("button", { class: "btn primary", type: "button", text: "Reload", on: { click: () => location.reload() } })));
}
/** This browser has a place (or has asked for one): follow the room. */
function sit(boot) {
    const table = new PlayerTable(boot);
    let state = "";
    table.onEnded = (why) => {
        if (why === "outdated") {
            outdated();
            return;
        }
        form(why === "closed" ? "The host has closed the room." : "You are not in the room any more. Join again with the PIN if you want to return.");
    };
    table.subscribe(() => {
        const status = table.you?.status ?? "waiting";
        const next = `${status}/${table.online}`;
        if (status === "admitted") {
            if (!shown) {
                page();
                shown = mount(table, playerParts(table));
            }
            return;
        }
        if (next === state)
            return;
        state = next;
        if (status === "rejected") {
            page(h("div", { class: "card gate-card" }, h("h2", { text: "The host did not admit you" }), h("p", { text: "Ask the host if you think that is a mistake." }), h("button", { class: "btn primary", type: "button", text: "Try again", on: { click: () => void table.leaveTable() } })));
            return;
        }
        page(h("div", { class: "card gate-card", attrs: { role: "status" } }, h("div", { class: "pulse", attrs: { "aria-hidden": "true" } }), h("h2", { text: "Waiting for the host" }), h("p", {}, "The PIN is right. The host now has to let ", h("b", { text: table.you?.name ?? "you" }), " in and give you a seat."), table.online ? null : h("p", { class: "gate-note error", text: "The connection to the host was lost. Trying again ..." }), h("button", { class: "btn", type: "button", text: "Cancel", on: { click: () => void table.leaveTable() } })));
    });
    table.start();
}
async function start() {
    takeInvite();
    window.addEventListener("hashchange", () => { if (takeInvite() && !shown && document.querySelector(".gate"))
        form(); });
    const prefs = devicePrefs();
    dress(prefs, prefs["board_style"] === "rulebook" ? "rulebook" : "dark");
    for (let attempt = 0;; attempt++) {
        try {
            const hello = await seat.hello();
            remote = hello.remote;
            if (hello.contract !== CONTRACT) {
                outdated();
                return;
            }
            if (hello.joined && hello.boot)
                sit(hello.boot);
            else
                form();
            return;
        }
        catch (error) {
            page(h("div", { class: "card gate-card" }, h("h2", { text: "Reaching the host" }), h("p", { class: "gate-note error", attrs: { role: "alert" }, text: say(error) }), h("p", { class: "small muted", text: "Trying again ..." })));
            await new Promise((resolve) => { window.setTimeout(resolve, retryDelay(attempt)); });
        }
    }
}
void start();
