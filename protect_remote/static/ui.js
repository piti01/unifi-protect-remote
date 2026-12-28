// Shared helpers: DOM, translation, formatting, server calls.
// No framework, no build step. h() builds DOM nodes and never parses HTML, so camera names are always just text.

export const $ = (id) => document.getElementById(id);

export function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else if (key in el && key !== "list") el[key] = value;
    else el.setAttribute(key, value);
  }
  el.append(...children.flat().filter((c) => c != null && c !== false));
  return el;
}

/** Like h(), for the parts of a drawing. */
export function svg(tag, attributes, ...children) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attributes)) el.setAttribute(key, value);
  el.append(...children);
  return el;
}

export const icon = (name) => svg("svg", { class: "icon", "aria-hidden": "true" }, svg("use", { href: "static/icons.svg#" + name }));

// --- languages: the English text is the key, de.json holds the translations for browser and server ---

const LANGUAGES = ["en", "de"];
let catalog = {};
let locale;
export let lang;

export async function setLanguage(wanted) {
  if (wanted) localStorage.setItem("language", wanted);
  const preferred = navigator.languages || ["en"];
  lang = [localStorage.getItem("language"), ...preferred.map((l) => l.slice(0, 2).toLowerCase())]
    .find((l) => LANGUAGES.includes(l)) || "en";
  catalog = lang === "en" ? {} : await (await fetch(`static/${lang}.json`)).json();
  locale = preferred.find((l) => l.toLowerCase().startsWith(lang)) || lang; // en-GB writes dates unlike en-US
  document.documentElement.lang = lang;
  document.querySelectorAll("[data-t]").forEach((el) => (el.textContent = t(el.dataset.t ||= el.textContent)));
  $("language").replaceChildren(...LANGUAGES.map((l) => h("button", { className: l === lang ? "on" : "",
    ariaPressed: String(l === lang), onclick: () => l !== lang && setLanguage(l).then(rerender) }, l.toUpperCase())));
}

/** Draw the current page again, after the language or the data changed. */
export const rerender = () => dispatchEvent(new Event("rerender"));

export const t = (text, values = {}) => (catalog[text] || text).replace(/\{(\w+)\}/g, (all, key) => values[key] ?? all);

export const kindName = (kind) => ({
  motion: t("Motion"), person: t("Person"), vehicle: t("Vehicle"), animal: t("Animal"), package: t("Package"),
  licensePlate: t("License plate"), face: t("Face"), audio: t("Sound alarm"), ring: t("Doorbell"),
  access: t("Fingerprint or card"),
  continuous: t("Continuous recording"), smart: t("Other detection"), several: t("Several at once"),
})[kind] || kind;

const date = (s) => new Date(s * 1000);
export const format = (s, options) => date(s).toLocaleString(locale, options);
export const day = (s) => format(s, { weekday: "long", year: "numeric", month: "long", day: "numeric" });
export const time = (s) => format(s, { timeStyle: "medium" });
export const when = (s) => (s ? format(s, { dateStyle: "medium", timeStyle: "short" }) : t("never"));
export const number = (n, digits = 0) => n.toLocaleString(locale, { maximumFractionDigits: digits });
export const size = (n) => {
  let unit = 0;
  for (n = n || 0; n >= 1000 && unit < 4; unit++) n /= 1000;
  return `${number(n, unit > 2 ? 1 : 0)} ${["B", "kB", "MB", "GB", "TB"][unit]}`;
};
export const duration = (s) => `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`;
export const recordings = (n) => (n === 1 ? t("1 recording") : t("{n} recordings", { n: number(n) }));
export const cameras = (n) => (n === 1 ? t("1 camera") : t("{n} cameras", { n: number(n) }));

// --- server ---

export async function api(path, method = "GET", body) {
  const init = { method, headers: { "Accept-Language": lang } };
  if (method !== "GET") {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body || {});
  }
  let resp;
  try { resp = await fetch("api/" + path, init); } catch { throw new Error(t("Cannot reach the backup server.")); }
  // A future login form belongs here: if (resp.status === 401) ...
  const data = await resp.json().catch(() => ({ error: `HTTP ${resp.status}` }));
  if (!resp.ok) throw Object.assign(new Error(data.error), data, { status: resp.status });
  return data;
}

let toastTimer;
export function toast(text, bad = false) {
  $("toast").textContent = text;
  $("toast").className = bad ? "bad" : "";
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($("toast").hidden = true), bad ? 8000 : 4000);
}

/** Run an async action from a button: busy meanwhile, errors shown as a toast. */
export const act = (fn) => async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  button.classList.add("busy");
  try { await fn(); } catch (err) { toast(err.message, true); } finally {
    button.disabled = false;
    button.classList.remove("busy");
  }
};

/** Ask before something important happens. `choices` is [[value, text, class, icon], ...]. Resolves to a value, or null for cancel. */
export function ask(title, text, choices) {
  return new Promise((resolve) => {
    const box = h("dialog", { className: "ask", ariaLabel: title }, h("h2", {}, title), h("p", {}, text),
      h("div", { className: "actions" }, h("button", { onclick: () => box.close() }, t("Cancel")),
        choices.map(([value, label, className, symbol]) => h("button", { className, onclick: () => box.close(value) }, icon(symbol), label))));
    const leave = () => box.close();
    addEventListener("hashchange", leave);
    box.addEventListener("close", () => { removeEventListener("hashchange", leave); box.remove(); resolve(box.returnValue || null); });
    document.body.append(box);
    box.showModal(); // the first button, cancel, has the focus
  });
}

/** A ring with a line of text for something that takes a while. `part` is 0 to 1, or null when nobody knows. */
export function progress() {
  const arc = svg("circle", { class: "arc", cx: 22, cy: 22, r: 18, pathLength: 100 });
  const ring = h("span", { className: "progress" }, svg("svg", { viewBox: "0 0 44 44", "aria-hidden": "true" },
    svg("circle", { cx: 22, cy: 22, r: 18 }), arc), icon("check"));
  const title = h("strong"), detail = h("small", { className: "muted" });
  const node = h("div", { className: "working", role: "status" }, ring, h("span", {}, title, detail));
  return { node, show(text, more = "", part = null) {
    ring.classList.toggle("spin", part === null);
    ring.classList.toggle("finished", part === 1);
    arc.setAttribute("stroke-dasharray", part === null ? "28 72" : `${100 * part} 100`);
    title.textContent = text;
    detail.textContent = more;
  } };
}

/** A row of buttons of which one is active. `options` is [[value, text or nodes], ...]. */
export function segments(options, current, onpick, className = "") {
  const box = h("div", { className: "segments " + className, role: "group" });
  const draw = () => box.replaceChildren(...options.map(([value, text]) => h("button", {
    type: "button", className: value === current ? "on" : "", ariaPressed: String(value === current),
    onclick: () => { current = value; draw(); onpick(value); } }, text)));
  draw();
  return box;
}
