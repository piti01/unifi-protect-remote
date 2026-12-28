// Navigation and the status page.
import { $, act, api, h, icon, recordings, setLanguage, size, t, when } from "./ui.js";
import { closePlayer, recordingsPage, recordingsTick } from "./recordings.js";
import { usageChart } from "./usage.js";
import { settingsPage, setupPage } from "./settings.js";

const main = $("main");

const stateName = (state) => ({
  connected: t("Connected"), connecting: t("Connecting…"), searching: t("Looking for recordings…"),
  disconnected: t("Not connected"), paused: t("Paused"),
})[state];
const problemName = (kind) => ({ offline: t("Connection lost"), no_video: t("No new recordings"), low_space: t("Storage almost full"), storage: t("Storage problem") })[kind];

function consoleCard(i, kinds) {
  const fact = (name, value) => h("div", {}, h("dt", {}, name), h("dd", {}, value));
  const pending = i.clips.pending?.count || 0;
  const failed = i.clips.failed?.count || 0;
  const retry = act(async () => { await api("retry/" + i.id, "POST"); await refresh(); });
  const reconnect = act(async () => {
    await api("reconnect/" + i.id, "POST");
    await refresh();
  });
  return h("section", { className: "card" },
    h("div", { className: "row headline" }, h("h2", { className: "grow" }, i.name),
      h("span", { className: "state " + i.state }, stateName(i.state))),
    i.error && h("p", { className: "note bad" }, i.error),
    i.state === "disconnected" && h("button", { onclick: reconnect }, icon("refresh"), t("Reconnect now")),
    Object.entries(i.problems).map(([kind, text]) => h("p", { className: "note " + (kind === "low_space" ? "warn" : "bad") }, h("strong", {}, problemName(kind) + ": "), text)),
    h("dl", { className: "facts" },
      fact(t("Saved"), h("span", {}, recordings(i.clips.done?.count || 0), h("small", {}, size(i.clips.done?.size)))),
      fact(t("Newest recording"), when(i.newest)), fact(t("Last contact"), when(i.contact)),
      // The second line is always there, or the page would jump with every download.
      fact(t("Waiting"), h("span", {}, recordings(pending), h("small", { className: "loading" }, i.current.length
        ? t("Downloading: {names}", { names: [...new Set(i.current.map((c) => c.camera))].join(", ") }) : "\u00a0"))),
      failed > 0 && fact(t("Failed"), h("span", {}, recordings(failed) + " ", h("button", { onclick: retry }, t("Try again"))))),
    storagePart(i.storage, i.problems.low_space || i.problems.storage),
    usageChart(i, kinds));
}

const storagePart = ({ path, space }, low) => h("div", { className: "storage" },
  h("div", { className: "row" }, h("h3", { className: "grow" }, t("Storage")), h("span", { className: "muted" }, path)),
  space && h("div", { className: "meter" }, h("span", { className: low ? "full" : "", style: `width: ${100 * (1 - space[0] / space[1])}%` })),
  space && h("p", { className: "muted" }, t("{free} free of {total}", { free: size(space[0]), total: size(space[1]) })));

async function statusPage(_, status) {
  status ||= await api("status");
  const focus = document.activeElement;
  main.replaceChildren(h("h1", {}, t("Status")),
    status.mail_error ? h("p", { className: "note bad" }, t("The last e-mail alert could not be sent: "), status.mail_error) : "",
    ...status.instances.map((i) => consoleCard(i, status.kinds)),
    status.instances.length ? "" : h("div", { className: "card empty" }, h("p", {}, t("No console is being backed up.")),
      h("a", { className: "button", href: "#/settings" }, t("Add console"))));
  if (focus.isConnected) focus.focus({ preventScroll: true }); // the charts stay, but were taken out for a moment
}

// --- navigation ---

const pages = { "#/": recordingsPage, "#/status": statusPage, "#/settings": settingsPage, "#/setup": setupPage };
let timer;
let page = "";

function schedule(status) {
  clearTimeout(timer);
  if (status?.setup) return;
  const lively = status?.instances.some((i) => ["connecting", "searching"].includes(i.state) || i.current.length);
  timer = setTimeout(() => refresh().catch(() => schedule()), page === "#/status" && lively ? 2000 : 10000);
}

/** Update what changes by itself, without disturbing the page. */
async function refresh() {
  if (document.hidden) return schedule();
  const status = await header();
  if (page === "#/status") await statusPage(main, status);
  if (page === "#/") recordingsTick(status);
  schedule(status);
}

async function header() {
  const status = await api("status");
  $("nav").hidden = status.setup;
  $("alarm").hidden = !status.mail_error && !status.instances.some((i) => i.error || Object.keys(i.problems).length);
  return status;
}

async function route() {
  clearTimeout(timer);
  page = "";
  closePlayer();
  try {
    const status = await header();
    let hash = pages[location.hash] ? location.hash : "#/";
    if (status.setup) hash = "#/setup";
    else if (hash === "#/setup") hash = "#/";
    document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("on", a.getAttribute("href") === hash));
    await pages[hash](main);
    page = hash;
    schedule(status);
  } catch (err) {
    main.replaceChildren(h("div", { className: "card empty" }, h("p", {}, err.message), h("button", { onclick: route }, t("Try again"))));
  }
}
addEventListener("hashchange", route);
addEventListener("rerender", route);
await setLanguage();
route();
