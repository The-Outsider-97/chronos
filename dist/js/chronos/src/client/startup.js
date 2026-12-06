export const report = (message, progress) => { window.dispatchEvent(new CustomEvent("slai:startup-update", { detail: { message, progress } })); };
export const STAGE = { server: 0.15, slai: 0.45, game: 0.75, done: 1 };
export const finished = () => { window.dispatchEvent(new Event("slai:ready")); };
export const failed = (message) => { window.dispatchEvent(new CustomEvent("slai:startup-error", { detail: message })); };
