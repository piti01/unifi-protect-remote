// The recordings page: one console at a time, a timeline to pick a period, the list and the player.
import { $, api, ask, day, duration, format, h, icon, kindName, number, progress, recordings, segments, size, t, time, toast } from "./ui.js";

const DAY = 86400;
const STEPS = [900, 3600, 3 * 3600, 6 * 3600, 12 * 3600, DAY, 2 * DAY, 7 * DAY, 28 * DAY]; // seconds per cell
const MAX_CELLS = 170;
const PER_PAGE = [25, 50, 100, 0]; // 0 is everything
const BATCH = 200; // rows drawn at once, more follow while scrolling

let favorite = null; // the favorite when the page was last shown
const filter = { instance: "", camera: "", kind: "" };
const view = { days: 7, end: 0 }; // visible part of the timeline: whole days, 0 days is everything, end 0 is today
let range = null; // period chosen on the timeline, or null for the whole visible part
const selected = new Map(); // id -> clip
let clips = []; // the current page
let perPage = 50;
let pageNumber = 0;
let working = null; // what the bar at the bottom shows while a ZIP file is made or recordings are deleted
let drawBar = () => {};
let generation = 0;
let reload = () => {};
let recount = () => {};
let saved = 0; // recordings of this console when the page was last loaded

const midnight = (s, days = 0) => { const d = new Date(s * 1000); return new Date(d.getFullYear(), d.getMonth(), d.getDate() + days).getTime() / 1000; };
const now = () => Date.now() / 1000;
const query = (period) => {
  const values = { ...filter, since: period?.from, until: period?.to };
  return new URLSearchParams(Object.entries(values).filter(([, v]) => v));
};

const tags = (clip) => clip.kinds.split(",").map((k) => h("span", { className: "tag", title: kindName(k) }, icon(k), h("span", {}, kindName(k))));

/** Show another console, from its newest recordings on. */
function choose(id) {
  Object.assign(filter, { instance: id, camera: "" });
  view.end = pageNumber = 0;
  range = null;
  selected.clear();
}

/** One button per console with its name and number of recordings. Hidden when there is nothing to choose. */
function consolePicker(consoles, status, onpick) {
  const counts = {};
  const buttons = consoles.map(({ id, name, removed }) => h("button", { type: "button", title: name,
    onclick: () => { if (id !== filter.instance) { choose(id); draw(); onpick(); } } },
    icon("console"),
    h("span", { className: "grow" }, h("strong", {}, name), (counts[id] = h("small", {}, removed ? t("Removed") : ""))),
    id === status.favorite && h("span", { className: "star on", title: t("Favorite") }, icon("star"))));
  const draw = () => buttons.forEach((button, i) => {
    const on = consoles[i].id === filter.instance;
    button.classList.toggle("on", on);
    button.ariaPressed = String(on);
  });
  recount = ({ instances }) => instances.forEach((i) => { if (counts[i.id]) counts[i.id].textContent = recordings(i.clips.done?.count || 0); });
  draw();
  recount(status);
  return h("div", { className: "consoles", role: "group", ariaLabel: t("Console"), hidden: consoles.length < 2 }, buttons);
}

/** Cells coloured by the number of recordings. Drag over them to choose a period, or enter it below. */
function timeline(onchange) {
  let span = { first: 0, last: 0 };
  let win = { from: 0, to: 1 };
  let counts = [];
  const strip = h("div", { className: "strip" });
  const mark = h("div", { className: "mark", hidden: true }, h("i"), h("i"));
  const tip = h("div", { className: "tip", hidden: true });
  const axis = h("div", { className: "axis" });
  const title = h("strong", { className: "grow" });
  const back = h("button", { className: "round", title: t("Earlier"), ariaLabel: t("Earlier"), onclick: () => move(-1) }, icon("left"));
  const forth = h("button", { className: "round", title: t("Later"), ariaLabel: t("Later"), onclick: () => move(1) }, icon("right"));
  const from = h("input", { type: "datetime-local", onchange: () => typed() });
  const to = h("input", { type: "datetime-local", onchange: () => typed() });
  const reset = h("button", { onclick: () => { range = null; draw(); onchange(); } }, icon("close"), t("Clear period"));

  const hint = h("span", { className: "muted hint" }, t("Drag over the timeline to choose a period."));

  const local = (s) => { const d = new Date(s * 1000); return new Date(d - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16); };
  const period = () => range || win;
  function typed() {
    const chosen = { from: new Date(from.value).getTime() / 1000, to: new Date(to.value).getTime() / 1000 };
    if (!(chosen.from < chosen.to)) return toast(t("The end must be after the start."), true);
    range = chosen;
    if (range.from < win.from || range.to > win.to) focus(Math.ceil((midnight(range.to, 1) - midnight(range.from)) / DAY));
    refresh().then(onchange);
  }
  /** Show at least `days` days around the chosen period. */
  function focus(days) {
    view.days = [1, 7, 30].find((d) => d >= days) || 0;
    view.end = Math.min(midnight(now()), midnight((range.from + range.to) / 2, Math.floor(view.days / 2)));
    if (midnight(view.end, 1) < range.to) view.end = midnight(range.to - 1);
  }
  function move(direction) {
    view.end = midnight(win.to - 1, direction * view.days);
    if (view.end >= midnight(now())) view.end = 0;
    range = null;
    refresh().then(onchange);
  }

  async function refresh() {
    span = await api("timeline?" + query());
    const today = midnight(now());
    // When the console went quiet long ago, start with its last recordings instead of an empty week.
    if (!view.end && !range && view.days && span.last && span.last < midnight(today, 1 - view.days)) view.end = midnight(span.last);
    const end = view.days ? view.end || today : today;
    win = { from: view.days ? midnight(end, 1 - view.days) : midnight(span.first || today), to: midnight(end, 1) };
    const step = STEPS.find((s) => (win.to - win.from) / s <= MAX_CELLS) || STEPS.at(-1);
    const cells = Math.round((win.to - win.from) / step);
    const q = query(win);
    q.set("buckets", cells);
    counts = (await api("timeline?" + q)).counts;
    draw();
  }

  function draw() {
    const most = Math.max(...counts, 1);
    // The square root keeps quiet hours visible next to busy ones.
    strip.replaceChildren(...counts.map((n) => h("span", n ? { style: `--level: ${20 + 80 * Math.sqrt(n / most)}%` } : { className: "none" })));
    const days = Math.round((win.to - win.from) / DAY);
    const ticks = days === 1 ? [0, 6, 12, 18].map((hour) => [win.from + hour * 3600, { hour: "2-digit", minute: "2-digit" }])
      : Array.from({ length: Math.ceil(days / Math.ceil(days / 7)) }, (_, i) => [midnight(win.from, i * Math.ceil(days / 7)),
        days > 7 ? { day: "numeric", month: "short" } : { weekday: "short", day: "numeric" }]);
    axis.replaceChildren(...ticks.map(([s, options]) => h("span", { style: `left: ${place(s)}%` }, format(s, options))));
    const short = { day: "numeric", month: "short", year: "numeric" };
    title.textContent = days === 1 ? day(win.from) : `${format(win.from, short)} – ${format(win.to - 1, short)}`;
    back.disabled = !view.days || !span.first || win.from <= span.first;
    forth.disabled = !view.days || win.to > now();
    buttons.replaceWith((buttons = spans()));
    drawMark();
  }
  function drawMark() {
    mark.hidden = reset.hidden = !range;
    hint.hidden = !!range;
    if (range) {
      const left = Math.max(0, place(range.from));
      Object.assign(mark.style, { left: left + "%", width: Math.min(100, place(range.to)) - left + "%" });
    }
    from.value = local(period().from);
    to.value = local(period().to);
  }
  const place = (s) => ((s - win.from) / (win.to - win.from)) * 100;
  const spans = () => segments([[1, t("Day")], [7, t("Week")], [30, t("Month")], [0, t("All")]], view.days, (days) => {
    view.days = days;
    if (range) focus(Math.max(days, Math.ceil((range.to - range.from) / DAY)));
    if (!days) view.days = 0;
    refresh().then(onchange);
  });
  let buttons = spans();

  // Dragging works in whole cells. Near an edge of the chosen period it moves that edge.
  const board = h("div", { className: "board" }, strip, mark, tip);
  const cellAt = (e) => { const r = strip.getBoundingClientRect(); return Math.max(0, Math.min(counts.length - 1, Math.floor(((e.clientX - r.left) / r.width) * counts.length))); };
  const cellStart = (i) => win.from + (i * (win.to - win.from)) / counts.length;
  let fixed = null; // the cell where dragging began
  function choose(cell) {
    range = { from: cellStart(Math.min(fixed, cell)), to: cellStart(Math.max(fixed, cell) + 1) };
    drawMark();
  }
  board.addEventListener("pointerdown", (e) => {
    if (e.button || !counts.length) return;
    board.setPointerCapture(e.pointerId);
    const width = strip.getBoundingClientRect().width;
    const near = (s) => range && Math.abs(e.clientX - strip.getBoundingClientRect().left - (place(s) / 100) * width) < 9;
    const index = (s) => Math.round((place(s) / 100) * counts.length);
    fixed = near(range?.to) ? index(range.from) : near(range?.from) ? index(range.to) - 1 : cellAt(e);
    choose(cellAt(e));
  });
  board.addEventListener("pointermove", (e) => {
    const cell = cellAt(e);
    if (fixed !== null) choose(cell);
    if (!counts.length) return;
    const start = cellStart(cell), end = cellStart(cell + 1);
    const long = { weekday: "short", day: "numeric", month: "short" }, clock = { hour: "2-digit", minute: "2-digit" };
    const text = end - start < DAY ? `${format(start, long)}, ${format(start, clock)} – ${format(end, clock)}`
      : end - start === DAY ? format(start, long) : `${format(start, long)} – ${format(end - 1, long)}`;
    tip.replaceChildren(h("strong", {}, recordings(counts[cell])), h("span", {}, text));
    tip.style.left = Math.max(12, Math.min(88, ((cell + 0.5) / counts.length) * 100)) + "%";
    tip.hidden = false;
  });
  board.addEventListener("pointerleave", () => (tip.hidden = true));
  board.addEventListener("pointerup", () => { if (fixed !== null) { fixed = null; onchange(); } });
  board.addEventListener("pointercancel", () => { fixed = null; range = null; drawMark(); });

  const node = h("section", { className: "card timeline" },
    h("div", { className: "row" }, back, forth, title, buttons),
    board, axis,
    h("div", { className: "row period" }, h("label", {}, t("From"), from), h("label", {}, t("To"), to), reset, hint));
  return { node, refresh, period };
}

export async function recordingsPage(main, samePage = false) {
  if (!samePage) pageNumber = 0;
  const status = await api("status");
  const archived = [...new Set(status.archive.map((c) => c.instance))];
  const consoles = [...status.instances, ...archived.filter((id) => !status.instances.some((i) => i.id === id))
    .map((id) => ({ id, name: id, removed: true }))];
  // Start with the favorite, also after it was changed. Otherwise stay where the user was.
  if (favorite !== status.favorite || !consoles.some((c) => c.id === filter.instance)) choose(consoles[0]?.id || "");
  favorite = status.favorite;
  if (!status.archive.some((c) => c.instance === filter.instance && c.id === filter.camera)) filter.camera = "";

  const list = h("div");
  const pager = h("nav", { className: "pager", ariaLabel: t("Pages") });
  const more = h("div"); // when it comes into view, the next rows are drawn
  new IntersectionObserver(([e]) => e.isIntersecting && drawRows(), { rootMargin: "1000px" }).observe(more);
  let drawn = 0;
  const summary = h("div", { className: "muted summary" });
  const bar = h("div", { className: "selection chosen-bar", hidden: true });
  const line = timeline(() => load());
  const refresh = async (page = 0) => {
    try { await line.refresh(); await load(page); } catch (err) { toast(err.message, true); }
  };

  const option = (value, text, current) => h("option", { value, selected: value === current }, text);
  const cameraSelect = h("select", { ariaLabel: t("Camera"), onchange: (e) => { filter.camera = e.target.value; refresh(); } });
  const kindSelect = h("select", { ariaLabel: t("Event"), onchange: (e) => { filter.kind = e.target.value; refresh(); } },
    option("", t("All events"), filter.kind), ...status.kinds.map((k) => option(k, kindName(k), filter.kind)));
  function fillCameras() {
    const usable = status.archive.filter((c) => c.instance === filter.instance);
    cameraSelect.replaceChildren(option("", t("All cameras"), filter.camera), ...usable.map((c) => option(c.id, c.name, filter.camera)));
  }

  const everything = h("input", { type: "checkbox", onchange: () => {
    for (const clip of clips) everything.checked ? selected.set(clip.id, clip) : selected.delete(clip.id);
    drawSelection();
  } });
  const everythingName = h("span");
  const tools = h("div", { className: "tools" }, h("label", {}, everything, everythingName),
    h("div", { className: "row" }, h("span", { className: "muted" }, t("Per page")), segments(PER_PAGE.map((n) => [n, n ? String(n) : t("all")]), perPage, (n) => {
      perPage = n;
      load();
    })));

  /** Bring all checkboxes and the bar at the bottom in line with what is selected. */
  function drawSelection() {
    const here = clips.filter((c) => selected.has(c.id)).length;
    everything.checked = here > 0 && here === clips.length;
    everything.indeterminate = here > 0 && here < clips.length;
    everything.disabled = !clips.length;
    everythingName.textContent = perPage ? t("Select this page") : t("Select all");
    list.querySelectorAll(".clip").forEach((el) => {
      const on = selected.has(Number(el.dataset.id));
      el.querySelector("input").checked = on;
      el.classList.toggle("chosen", on);
    });
    drawBar();
  }
  drawBar = () => {
    bar.hidden = !selected.size && !working;
    if (working) return bar.replaceChildren(working.node, ...(working.buttons || []));
    const bytes = [...selected.values()].reduce((sum, c) => sum + c.size, 0);
    bar.replaceChildren(
      h("span", { className: "grow" }, h("strong", {}, recordings(selected.size)), h("small", { className: "muted" }, size(bytes))),
      h("button", { className: "primary", onclick: () => makeZip([...selected.keys()]) }, icon("download"), t("Download")),
      h("button", { className: "danger", onclick: remove }, icon("trash"), t("Delete")),
      h("button", { className: "round", title: t("Cancel selection"), ariaLabel: t("Cancel selection"),
        onclick: () => { selected.clear(); drawSelection(); } }, icon("close")));
  };
  async function remove() {
    const chosen = [...selected.values()];
    const names = { recordings: recordings(chosen.length), size: size(chosen.reduce((sum, c) => sum + c.size, 0)) };
    const hidden = chosen.filter((c) => !clips.some((other) => other.id === c.id)).length;
    const text = [t("This frees {size} and cannot be undone.", names), hidden && t("{n} of them are not on this page.", { n: number(hidden) })];
    if (await ask(t("Delete {recordings}?", names), text.filter(Boolean).join(" "), [["delete", t("Delete"), "danger solid"]]) !== "delete") return;
    working = progress();
    working.show(t("Deleting {recordings}…", names));
    drawBar();
    try {
      await api("clips/delete", "POST", { ids: chosen.map((c) => c.id) });
      selected.clear();
      toast(t("{recordings} deleted.", names));
    } catch (err) { toast(err.message, true); }
    working = null;
    // Someone may have gone to another page meanwhile. Some may be gone even after an error.
    if (bar.isConnected) await recordingsPage(main, true); else drawBar();
  }

  const row = (clip) => {
    const el = h("div", { className: selected.has(clip.id) ? "clip chosen" : "clip", id: "clip-" + clip.id, onclick: () => play(clips.indexOf(clip)) },
      h("input", { type: "checkbox", checked: selected.has(clip.id), ariaLabel: t("Select {name}", { name: `${clip.camera_name} ${time(clip.start)}` }),
        onclick: (e) => e.stopPropagation(),
        onchange: (e) => { e.target.checked ? selected.set(clip.id, clip) : selected.delete(clip.id); drawSelection(); } }),
      h("span", { className: "time" }, time(clip.start)),
      h("span", { className: "name" }, clip.camera_name),
      h("span", { className: "kinds" }, tags(clip)),
      h("span", { className: "muted num" }, duration(clip.end - clip.start)),
      h("span", { className: "muted num" }, size(clip.size)),
      h("button", { className: "round play", title: t("Play"), ariaLabel: t("Play") }, icon("play")),
      h("a", { className: "round", title: t("Download"), ariaLabel: t("Download"), href: `api/clips/${clip.id}/video?download=1`,
        onclick: (e) => e.stopPropagation() }, icon("download")));
    el.dataset.id = clip.id;
    return el;
  };

  function drawRows() {
    const nodes = [];
    for (const clip of clips.slice(drawn, drawn + BATCH)) {
      const before = clips[drawn - 1];
      if (!before || day(clip.start) !== day(before.start)) nodes.push(h("div", { className: "day" }, day(clip.start)));
      nodes.push(row(clip));
      drawn++;
    }
    list.append(...nodes);
  }

  function drawPager(count) {
    const last = perPage ? Math.ceil(count / perPage) - 1 : 0;
    const go = (n) => async () => { await load(n); tools.scrollIntoView(); };
    const arrow = (n, name, symbol) => h("button", { className: "round", title: name, ariaLabel: name, disabled: n < 0 || n > last, onclick: go(n) }, icon(symbol));
    // The first, the last and those around the current one.
    const shown = [...new Set([0, pageNumber - 1, pageNumber, pageNumber + 1, last])].filter((n) => n >= 0 && n <= last);
    pager.hidden = last < 1;
    pager.replaceChildren(arrow(pageNumber - 1, t("Newer"), "left"), ...shown.flatMap((n, i) => [
      i && n - shown[i - 1] > 1 ? h("span", { className: "muted" }, "…") : "",
      h("button", { className: n === pageNumber ? "on" : "", ariaLabel: t("Page {n}", { n: n + 1 }), ariaCurrent: n === pageNumber ? "page" : null,
        onclick: go(n) }, number(n + 1))]), arrow(pageNumber + 1, t("Older"), "right"));
  }

  async function load(wanted = 0) {
    const mine = ++generation;
    const q = query(line.period());
    q.set("limit", perPage);
    q.set("offset", wanted * perPage);
    let found;
    try { found = await api("clips?" + q); } catch (err) { return toast(err.message, true); }
    if (mine !== generation) return; // a newer filter was chosen meanwhile
    if (!found.clips.length && wanted) return load(Math.max(0, Math.ceil(found.count / perPage) - 1)); // the last page was deleted
    clips = found.clips;
    pageNumber = wanted;
    drawn = 0;
    list.replaceChildren();
    drawRows();
    if (!clips.length) {
      list.append(h("div", { className: "empty" }, icon("continuous"), h("p", {}, archived.includes(filter.instance)
        ? t("No recordings in this period.") : t("No recordings yet. They appear here as soon as the first event has been backed up."))));
    }
    drawPager(found.count);
    drawSelection();
    summary.textContent = `${recordings(found.count)}, ${size(found.size)}`;
  }

  main.replaceChildren(
    consolePicker(consoles, status, () => { drawSelection(); fillCameras(); refresh(); }),
    line.node,
    h("div", { className: "row filters" }, cameraSelect, kindSelect, summary),
    h("div", { className: "list" }, tools, list), more, pager, bar);
  fillCameras();
  drawSelection();
  reload = refresh;
  saved = savedBy(status);
  await refresh(pageNumber);
}

const savedBy = (status) => status.instances.find((i) => i.id === filter.instance)?.clips.done?.count || 0;

/** Called regularly. Shows new recordings, but never while someone is reading, choosing or watching. */
export function recordingsTick(status) {
  recount(status);
  if (savedBy(status) === saved || scrollY > 100 || document.querySelector("dialog[open]") || selected.size || working || pageNumber || range || view.end) return;
  if (document.activeElement?.matches("input, select")) return;
  saved = savedBy(status);
  reload();
}

/** The server first makes the file, then the browser downloads it. Both can be cancelled, which deletes the file. */
async function makeZip(ids) {
  const mine = (working = progress());
  mine.show(t("Creating ZIP file…"));
  drawBar();
  try {
    const { id } = await api("zip", "POST", { ids });
    let ended = false;
    const cancel = h("button", { onclick: () => { ended = true; api("zip/" + id, "DELETE").catch(() => {}); finish(); } }, t("Cancel"));
    // Usually it starts by itself. Browsers may block that, or the download may break off.
    const save = h("a", { className: "button primary", href: "api/zip/" + id, download: "", hidden: true }, icon("download"), t("Save"));
    mine.buttons = [save, cancel];
    drawBar();
    for (let started = false; !ended;) {
      const { state, done, total, error } = await api(`zip/${id}/progress`);
      if (ended) break;
      const amount = t("{done} of {total}", { done: size(done), total: size(total) });
      const part = total ? Math.min(done / total, 0.99) : null;
      save.hidden = state !== "ready";
      if (state === "failed") throw new Error(error);
      if (state === "building") mine.show(t("Creating ZIP file…"), amount, part);
      if (state === "sending") mine.show(t("Downloading ZIP file…"), amount, part);
      if (state === "ready") mine.show(t("ZIP file is ready"), size(total), 1);
      if (state === "ready" && !started) { started = true; save.click(); }
      if (state === "sent") {
        mine.buttons = [];
        mine.show(t("ZIP file was downloaded"), size(total), 1);
        drawBar();
        await wait(1600);
        break;
      }
      await wait(400);
    }
  } catch (err) { if (working === mine) toast(err.status === 404 ? t("The ZIP file was not fetched and has been deleted.") : err.message, true); }
  finish();

  function finish() {
    if (working !== mine) return;
    working = null; // the selection stays, to delete what was just downloaded
    drawBar();
  }
}
const wait = (ms) => new Promise((done) => setTimeout(done, ms));

// --- player ---

const player = $("player");
const videoEl = player.querySelector("video");
let playing = -1;

function play(index) {
  const clip = clips[index];
  if (!clip) return;
  playing = index;
  const url = `api/clips/${clip.id}/video`;
  $("p-error").hidden = true;
  $("p-title").textContent = clip.camera_name;
  $("p-sub").textContent = `${format(clip.start, { weekday: "short", day: "numeric", month: "short", year: "numeric" })}, ${time(clip.start)} · ${duration(clip.end - clip.start)}`;
  $("p-kinds").replaceChildren(...tags(clip));
  $("p-close").title = $("p-close").ariaLabel = t("Close");
  $("p-download").href = url + "?download=1";
  $("p-newer").disabled = index === 0;
  $("p-older").disabled = index === clips.length - 1;
  videoEl.src = url;
  videoEl.play().catch(() => {}); // autoplay may be blocked, the controls still work
  document.querySelectorAll(".clip.on").forEach((e) => e.classList.remove("on"));
  $("clip-" + clip.id)?.classList.add("on");
  if (!player.open) player.showModal();
}
export const closePlayer = () => player.open && player.close();
videoEl.addEventListener("error", () => { if (videoEl.getAttribute("src")) $("p-error").hidden = false; });
player.addEventListener("close", () => { videoEl.pause(); videoEl.removeAttribute("src"); videoEl.load(); });
player.addEventListener("click", (e) => { if (e.target === player) player.close(); });
$("p-close").onclick = closePlayer;
$("p-older").onclick = () => play(playing + 1);
$("p-newer").onclick = () => play(playing - 1);
