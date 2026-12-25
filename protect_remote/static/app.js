"use strict";
// No framework, no build step. h() builds DOM nodes and never parses HTML, so camera names are always just text.

const $ = (id) => document.getElementById(id);
const main = $("main");

function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else if (key in el && key !== "list") el[key] = value;
    else el.setAttribute(key, value);
  }
  el.append(...children.flat().filter((c) => c != null && c !== false));
  return el;
}

async function api(path, method = "GET", body) {
  const init = { method };
  if (method !== "GET") {
    init.headers = { "Content-Type": "application/json" };
    init.body = JSON.stringify(body || {});
  }
  const resp = await fetch("api/" + path, init);
  // A future login form belongs here: if (resp.status === 401) ...
  const data = await resp.json().catch(() => ({ error: `HTTP ${resp.status}` }));
  if (!resp.ok) throw Object.assign(new Error(data.error), data);
  return data;
}

let toastTimer;
function toast(text) {
  $("toast").textContent = text;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($("toast").hidden = true), 4000);
}

/** Run an async action from a button: disabled meanwhile, errors shown as a toast. */
const act = (fn) => async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  try { await fn(); } catch (err) { toast(err.message); } finally { button.disabled = false; }
};

const KIND_NAMES = {
  motion: "Motion", person: "Person", vehicle: "Vehicle", animal: "Animal", package: "Package",
  licensePlate: "License plate", face: "Face", audio: "Sound alarm", ring: "Doorbell", continuous: "Continuous recording",
  smart: "Other detection",
};
const kindName = (k) => KIND_NAMES[k] || k;
const date = (t) => new Date(t * 1000);
const day = (t) => date(t).toLocaleDateString(undefined, { weekday: "long", year: "numeric", month: "long", day: "numeric" });
const time = (t) => date(t).toLocaleTimeString();
const when = (t) => (t ? date(t).toLocaleString() : "never");
const size = (n) => {
  let unit = 0;
  for (n = n || 0; n >= 1000 && unit < 4; unit++) n /= 1000;
  return `${n.toFixed(unit > 2 ? 1 : 0)} ${["B", "kB", "MB", "GB", "TB"][unit]}`;
};
const duration = (s) => `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`;
const plural = (n, word) => `${n.toLocaleString()} ${word}${n === 1 ? "" : "s"}`;

// --- recordings ---

const filter = { instance: "", camera: "", kind: "", from: "", to: "" };
const selected = new Map(); // id -> clip
let clips = [];
let total = { count: 0, size: 0 };
let generation = 0;

function filterQuery() {
  const query = new URLSearchParams();
  for (const key of ["instance", "camera", "kind"]) if (filter[key]) query.set(key, filter[key]);
  if (filter.from) query.set("since", new Date(filter.from + "T00:00").getTime() / 1000);
  if (filter.to) {
    const end = new Date(filter.to + "T00:00");
    end.setDate(end.getDate() + 1);
    query.set("until", end.getTime() / 1000);
  }
  return query;
}

async function recordings() {
  const status = await api("status");
  const names = Object.fromEntries(status.instances.map((i) => [i.id, i.name]));
  const instances = [...new Set(status.archive.map((c) => c.instance))];
  const list = h("div", { className: "list" });
  const more = h("button", { hidden: true, onclick: act(() => load(true)) }, "Load more");
  const summary = h("p", { className: "muted" });
  const bar = h("div", { className: "selection", hidden: true });
  const cameras = h("select", { ariaLabel: "Camera", onchange: (e) => { filter.camera = e.target.value; load(); } });

  const option = (value, text, current) => h("option", { value, selected: value === current }, text);
  function fillCameras() {
    const usable = status.archive.filter((c) => !filter.instance || c.instance === filter.instance);
    if (!usable.some((c) => c.id === filter.camera)) filter.camera = "";
    cameras.replaceChildren(option("", "All cameras", filter.camera), ...usable.map((c) => option(c.id, c.name, filter.camera)));
  }
  const select = (key, label, options) => h("select", { ariaLabel: label, onchange: (e) => {
    filter[key] = e.target.value;
    if (key === "instance") fillCameras();
    load();
  } }, options);
  const dateInput = (key, label) => h("input", { type: "date", ariaLabel: label, title: label, value: filter[key],
    onchange: (e) => { filter[key] = e.target.value; load(); } });
  fillCameras();

  function drawBar() {
    bar.hidden = !selected.size;
    const bytes = [...selected.values()].reduce((sum, c) => sum + c.size, 0);
    bar.replaceChildren(
      h("span", {}, `${plural(selected.size, "recording")}, ${size(bytes)}`),
      h("button", { className: "primary", onclick: () => {
        if (selected.size > 1000) return toast("Up to 1,000 can be selected. Use the filter and “Download all” instead.");
        location.href = "api/zip?ids=" + [...selected.keys()].join(",");
      } }, "Download ZIP"),
      h("button", { onclick: () => {
        selected.clear();
        list.querySelectorAll("input").forEach((i) => (i.checked = false));
        drawBar();
      } }, "Clear"),
    );
  }

  const row = (clip) => h("div", { className: "clip", id: "clip-" + clip.id, onclick: () => play(clips.indexOf(clip)) },
    h("input", { type: "checkbox", checked: selected.has(clip.id), ariaLabel: `Select ${clip.camera_name} ${time(clip.start)}`,
      onclick: (e) => e.stopPropagation(),
      onchange: (e) => { e.target.checked ? selected.set(clip.id, clip) : selected.delete(clip.id); drawBar(); } }),
    h("button", { className: "play", title: "Play" }, time(clip.start)),
    h("span", {}, clip.camera_name, instances.length > 1 && h("span", { className: "muted" }, "  " + (names[clip.instance] || clip.instance))),
    h("span", { className: "muted kinds" }, clip.kinds.split(",").map(kindName).join(", ")),
    h("span", { className: "muted num" }, duration(clip.end - clip.start)),
    h("span", { className: "muted num" }, size(clip.size)),
    h("a", { href: `api/clips/${clip.id}/video?download=1`, onclick: (e) => e.stopPropagation() }, "Download"));

  async function load(append = false) {
    const mine = ++generation;
    const query = filterQuery();
    query.set("offset", append ? clips.length : 0);
    let page;
    try { page = await api("clips?" + query); } catch (err) { return toast(err.message); }
    if (mine !== generation) return; // a newer filter was chosen meanwhile
    // A recording saved in the meantime shifts the pages, so skip what is already shown.
    const known = new Set(append ? clips.map((c) => c.id) : []);
    const fresh = page.clips.filter((c) => !known.has(c.id));
    if (!append) { clips = []; list.replaceChildren(); }
    let last = clips.length ? day(clips[clips.length - 1].start) : "";
    const nodes = [];
    for (const clip of fresh) {
      if (day(clip.start) !== last) nodes.push(h("div", { className: "day" }, (last = day(clip.start))));
      clips.push(clip);
      nodes.push(row(clip));
    }
    list.append(...nodes);
    total = page;
    if (!clips.length) {
      list.append(h("div", { className: "empty" }, status.archive.length ? "No recordings match this filter."
        : "No recordings yet. They appear here as soon as the first event has been backed up."));
    }
    more.hidden = !page.clips.length || clips.length >= total.count;
    summary.replaceChildren(`${plural(total.count, "recording")}, ${size(total.size)}. `,
      total.count ? h("a", { href: "api/zip?" + filterQuery(), onclick: (e) => {
        if (!confirm(`Download ${plural(total.count, "recording")} (${size(total.size)}) as one ZIP file?`)) e.preventDefault();
      } }, "Download all") : "");
  }

  main.replaceChildren(
    h("div", { className: "filters" },
      instances.length > 1 && select("instance", "Console", [option("", "All consoles", filter.instance),
        ...instances.map((i) => option(i, names[i] || i, filter.instance))]),
      cameras,
      select("kind", "Event", [option("", "All events", filter.kind), ...status.kinds.map((k) => option(k, kindName(k), filter.kind))]),
      dateInput("from", "From date"), dateInput("to", "To date")),
    summary, list, h("div", { className: "actions" }, more), bar);
  drawBar();
  await load();
}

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
  $("p-sub").textContent = `${day(clip.start)}, ${time(clip.start)} · ${clip.kinds.split(",").map(kindName).join(", ")}`;
  $("p-download").href = url + "?download=1";
  $("p-newer").disabled = index === 0;
  $("p-older").disabled = index === clips.length - 1;
  videoEl.src = url;
  videoEl.play().catch(() => {}); // autoplay may be blocked, the controls still work
  document.querySelectorAll(".clip.on").forEach((e) => e.classList.remove("on"));
  $("clip-" + clip.id)?.classList.add("on");
  if (!player.open) player.showModal();
}
videoEl.addEventListener("error", () => { if (videoEl.getAttribute("src")) $("p-error").hidden = false; });
player.addEventListener("close", () => { videoEl.pause(); videoEl.removeAttribute("src"); videoEl.load(); });
player.addEventListener("click", (e) => { if (e.target === player) player.close(); });
$("p-close").onclick = () => player.close();
$("p-older").onclick = () => play(playing + 1);
$("p-newer").onclick = () => play(playing - 1);

// --- status ---

const PROBLEMS = { offline: "Connection lost", no_video: "No new recordings", storage: "Storage problem" };

async function statusPage() {
  const status = await api("status");
  const fact = (name, value) => h("div", {}, h("dt", {}, name), h("dd", {}, value));
  main.replaceChildren(h("h1", {}, "Status"),
    status.mail_error && h("p", { className: "note bad" }, "The last e-mail alert could not be sent: " + status.mail_error),
    ...status.instances.map((i) => {
      const pending = i.clips.pending?.count || 0;
      const failed = i.clips.failed?.count || 0;
      return h("section", { className: "card" },
        h("div", { className: "row" }, h("h2", { className: "grow" }, i.name),
          !i.enabled ? h("span", { className: "muted" }, "Paused")
            : h("span", { className: i.online ? "good" : "bad" }, i.online ? "Connected" : "Not connected")),
        i.error && h("p", { className: "note bad" }, i.error),
        ...Object.entries(i.problems).map(([k, text]) => h("p", { className: "note bad" }, `${PROBLEMS[k]}: ${text}`)),
        h("dl", { className: "facts" },
          fact("Newest recording", when(i.newest)), fact("Last contact", when(i.contact)),
          fact("Saved", `${plural(i.clips.done?.count || 0, "clip")}, ${size(i.clips.done?.size)}`),
          fact("Waiting", i.current ? `${plural(pending, "clip")}, now: ${i.current}` : plural(pending, "clip")),
          failed > 0 && fact("Failed", h("span", {}, plural(failed, "clip") + " ",
            h("button", { onclick: act(async () => { await api("retry/" + i.id, "POST"); route(); }) }, "Try again")))));
    }),
    status.disk && h("section", { className: "card" }, h("h2", {}, "Storage"),
      h("p", { className: "muted" }, `${size(status.disk.free)} free of ${size(status.disk.total)}`)));
}

// --- settings ---

/** Labelled input bound to obj[key]. */
function field(obj, key, label, { type = "text", hint, wide, options, ...attrs } = {}) {
  const read = (el) => {
    if (type === "number") return el.value === "" ? 0 : Number(el.value);
    if (type === "emails") return el.value.split(/[\s,;]+/).filter(Boolean);
    return el.value;
  };
  const props = { ...attrs, oninput: (e) => (obj[key] = read(e.target)) };
  let input;
  if (options) {
    input = h("select", props, Object.entries(options).map(([value, text]) => h("option", { value, selected: value === obj[key] }, text)));
  } else {
    const plain = type === "emails" ? "text" : type;
    input = h("input", { ...props, type: plain, value: type === "emails" ? obj[key].join(", ") : obj[key] ?? "" });
    if (type === "number") Object.assign(input, { min: 0, step: "any" });
    if (type === "password") {
      input.autocomplete = "new-password";
      if (obj.has_password) input.placeholder = "stored, leave empty to keep";
    }
  }
  return h("label", { className: "field" + (wide ? " wide" : "") }, label, input, hint && h("small", {}, hint));
}

const check = (label, checked, onchange, type = "checkbox", name = "") =>
  h("label", { className: "check" }, h("input", { type, name, checked, onchange: (e) => onchange(e.target.checked) }), h("span", {}, label));

const toggle = (list, value, on) => { const i = list.indexOf(value); if (on && i < 0) list.push(value); if (!on && i >= 0) list.splice(i, 1); };

/** Connection fields with a test, which also discovers the cameras. */
function connectionForm(inst, onconnect) {
  const result = h("div");
  const test = act(async () => {
    result.replaceChildren(h("p", { className: "muted" }, "Connecting…"));
    try {
      const found = await api("test-instance", "POST", inst);
      inst.fingerprint = found.fingerprint;
      inst.known_cameras = found.cameras;
      result.replaceChildren(h("p", { className: "good" }, `Connected. ${plural(found.cameras.length, "camera")} found.`));
      onconnect?.();
    } catch (err) {
      result.replaceChildren(h("p", { className: "note bad" }, err.message, " ",
        err.fingerprint && h("button", { onclick: () => { inst.fingerprint = err.fingerprint; button.click(); } }, "Trust new certificate")));
    }
  });
  const button = h("button", { onclick: test }, "Connect");
  // A pinned certificate belongs to one address only.
  const resetPin = () => (inst.fingerprint = "");
  const host = field(inst, "host", "Address", { placeholder: "192.168.1.1", hint: "IP or host name of the console", spellcheck: false });
  const port = field(inst, "port", "Port", { type: "number" });
  const tls = field(inst, "tls", "Certificate check", { options: {
    pin: "Remember this console's certificate", verify: "Require a public authority", skip: "Skip, accept any certificate" },
    hint: "Skipping is less secure: a fake console could read the password. Use it in trusted networks or a VPN." });
  tls.addEventListener("input", resetPin);
  host.addEventListener("input", resetPin);
  port.addEventListener("input", resetPin);
  return h("div", {},
    h("div", { className: "fields" },
      field(inst, "name", "Name", { placeholder: "Home" }), host, port,
      field(inst, "username", "Username", { autocomplete: "off", hint: "Local-access-only account, without two-factor login" }),
      field(inst, "password", "Password", { type: "password" }), tls),
    h("div", { className: "actions" }, button), result);
}

function cameraForm(inst) {
  const box = h("div", { className: "checks" });
  const draw = () => {
    const known = inst.known_cameras || [];
    const gone = inst.cameras.ids.filter((id) => !known.some((c) => c.id === id)).map((id) => ({ id, name: `Unknown camera ${id.slice(-6)}` }));
    box.replaceChildren(...[...known, ...gone].map((c) =>
      check(c.name + (c.mode === "never" ? " (recording is off)" : ""), inst.cameras.ids.includes(c.id), (on) => toggle(inst.cameras.ids, c.id, on))));
    if (!box.children.length) box.append(h("p", { className: "muted" }, "Connect to the console to see its cameras."));
  };
  const group = "mode-" + Math.random();
  const setMode = (mode) => {
    // Keep the same cameras backed up when switching, instead of inverting the choice.
    if (inst.cameras.mode !== mode) inst.cameras.ids = (inst.known_cameras || []).map((c) => c.id).filter((id) => !inst.cameras.ids.includes(id));
    inst.cameras.mode = mode;
    draw();
  };
  draw();
  return { redraw: draw, node: h("div", {},
    check("All cameras except the ones ticked below. New cameras are backed up automatically.", inst.cameras.mode === "exclude", () => setMode("exclude"), "radio", group),
    check("Only the cameras ticked below. New cameras have to be added here.", inst.cameras.mode === "include", () => setMode("include"), "radio", group),
    box) };
}

const eventForm = (inst, kinds) => h("div", {},
  h("div", { className: "checks" }, kinds.map((k) => check(kindName(k), inst.events.includes(k), (on) => toggle(inst.events, k, on)))),
  h("p", { className: "muted" }, "Continuous recording copies the full footage of cameras that record around the clock. " +
    "This needs a lot of space and bandwidth and puts constant load on the console."));

const rangeForm = (inst) => h("div", { className: "fields" },
  field(inst, "backfill_days", "Fetch existing recordings, days back", { type: "number", hint: "On first contact and after changes" }),
  field(inst, "retention_days", "Keep recordings, days", { type: "number", hint: "0 keeps everything. Counted from the newest recording, so nothing expires after a console is lost." }));

const loadForm = (inst) => h("div", { className: "fields" },
  field(inst, "pause_seconds", "Pause between downloads, seconds", { type: "number" }),
  field(inst, "max_mbit", "Bandwidth limit, Mbit/s", { type: "number", hint: "0 is unlimited" }),
  field(inst, "poll_seconds", "Regular check, seconds", { type: "number", hint: "Safety net. New events are reported live." }));

const alertForm = (inst) => h("div", { className: "fields" },
  field(inst.alerts, "to", "Send alerts to", { type: "emails", wide: true, placeholder: "you@example.com, admin@example.com" }),
  field(inst.alerts, "no_video_hours", "No new recordings for, hours", { type: "number", hint: "0 turns this alert off" }),
  field(inst.alerts, "offline_minutes", "No connection for, minutes", { type: "number", hint: "0 turns this alert off" }));

function smtpForm(cfg) {
  const smtp = cfg.smtp;
  const probe = { to: cfg.instances[0]?.alerts.to[0] || "" };
  return h("div", {},
    h("div", { className: "fields" },
      field(smtp, "host", "SMTP server", { placeholder: "smtp.example.com" }),
      field(smtp, "port", "Port", { type: "number" }),
      field(smtp, "security", "Encryption", { options: { starttls: "STARTTLS (587)", tls: "TLS (465)", none: "None" } }),
      field(smtp, "username", "Username", { autocomplete: "off", hint: "Empty for servers without login" }),
      field(smtp, "password", "Password", { type: "password" }),
      field(smtp, "sender", "From address", { placeholder: "backup@example.com" })),
    h("div", { className: "actions" }, h("input", { type: "email", ariaLabel: "Test recipient", placeholder: "Test recipient", value: probe.to, oninput: (e) => (probe.to = e.target.value) }),
      h("button", { onclick: act(async () => { await api("test-mail", "POST", { smtp, to: probe.to }); toast("Test e-mail sent."); }) }, "Send test")));
}

const storageForm = (cfg) => h("div", { className: "fields" }, field(cfg, "storage", "Folder for recordings", { wide: true, placeholder: "/backup",
  hint: "Absolute path on this server: a local disk or an SMB/NFS share that is already mounted" }));

const section = (title, ...content) => [h("h3", {}, title), ...content];

async function settingsPage() {
  const cfg = await api("config");
  const { kinds } = await api("status");
  const save = act(async () => { await api("config", "PUT", cfg); toast("Saved."); await settingsPage(); });

  const card = (inst) => {
    const cameras = cameraForm(inst);
    return h("details", { className: "card", open: !inst.id },
      h("summary", {}, h("strong", {}, inst.name || "New console"), h("span", { className: "muted" }, "  " + inst.host)),
      ...section("Connection", connectionForm(inst, cameras.redraw)),
      check("Backup is active", inst.enabled, (on) => (inst.enabled = on)),
      ...section("Cameras", cameras.node),
      ...section("Events", eventForm(inst, kinds)),
      ...section("Time range", rangeForm(inst)),
      ...section("E-mail alerts", alertForm(inst)),
      ...section("Load on the console", loadForm(inst)),
      h("div", { className: "actions" }, h("button", { className: "danger", onclick: (e) => {
        if (!confirm(`Remove ${inst.name || "this console"}? Its recordings are kept.`)) return;
        cfg.instances.splice(cfg.instances.indexOf(inst), 1);
        e.target.closest("details").remove();
        toast("Removed. Save to apply.");
      } }, "Remove console")));
  };
  const cards = h("div", {}, cfg.instances.map(card));
  main.replaceChildren(h("h1", {}, "Settings"), cards,
    h("p", {}, h("button", { onclick: () => {
      const inst = structuredClone(cfg.defaults);
      cfg.instances.push(inst);
      cards.append(card(inst));
    } }, "Add console")),
    h("section", { className: "card" }, h("h2", {}, "Storage"), storageForm(cfg)),
    h("section", { className: "card" }, h("h2", {}, "E-mail account"), smtpForm(cfg)),
    h("div", { className: "actions" }, h("button", { className: "primary", onclick: save }, "Save settings")));
}

// --- setup assistant ---

async function setupPage() {
  const cfg = await api("config");
  const { kinds } = await api("status");
  if (!cfg.instances.length) cfg.instances.push(structuredClone(cfg.defaults));
  const inst = cfg.instances[0];
  cfg.storage ||= "/backup";
  const steps = [
    ["Connect your console", () => [
      h("p", { className: "muted" }, "In UniFi OS, create a user with local access only and access to Protect. Its recordings are copied to this server."),
      connectionForm(inst, () => (next.disabled = false))], () => inst.known_cameras?.length],
    ["Choose cameras", () => [cameraForm(inst).node], () => true],
    ["Choose events and time range", () => [eventForm(inst, kinds), rangeForm(inst)], () => true],
    ["Choose a storage folder", () => [storageForm(cfg)], () => true],
    ["Set up e-mail alerts", () => [
      h("p", { className: "muted" }, "Optional. You are told when the console is unreachable, recordings stop or the storage fails."),
      smtpForm(cfg), h("h3", {}, "When and to whom"), alertForm(inst)], () => true],
  ];
  let step = 0;
  const next = h("button", { className: "primary", onclick: act(async () => {
    if (step < steps.length - 1) { step++; draw(); return; }
    await api("config", "PUT", cfg);
    toast("Setup complete. The backup has started.");
    location.hash = "#/status";
  }) });
  const back = h("button", { onclick: () => { step--; draw(); } }, "Back");
  function draw() {
    const [title, content, ready] = steps[step];
    main.replaceChildren(
      h("div", { className: "steps", role: "img", ariaLabel: `Step ${step + 1} of ${steps.length}` }, steps.map((_, i) => h("span", { className: i <= step ? "on" : "" }))),
      h("section", { className: "card" }, h("h1", {}, title), ...content(), h("div", { className: "actions" }, step > 0 && back, next)));
    next.textContent = step < steps.length - 1 ? "Continue" : "Finish and start backup";
    setTimeout(() => (next.disabled = !ready())); // after act() has re-enabled the button
  }
  draw();
}

// --- navigation ---

const pages = { "#/": recordings, "#/status": statusPage, "#/settings": settingsPage, "#/setup": setupPage };
let refresh;

async function updateAlarm() {
  const status = await api("status");
  $("nav").hidden = status.setup;
  $("alarm").hidden = !status.mail_error && !status.instances.some((i) => Object.keys(i.problems).length);
  return status;
}

async function route() {
  clearInterval(refresh);
  generation++;
  if (player.open) player.close();
  try {
    const status = await updateAlarm();
    let hash = pages[location.hash] ? location.hash : "#/";
    if (status.setup) hash = "#/setup";
    else if (hash === "#/setup") hash = "#/";
    document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("on", a.getAttribute("href") === hash));
    await pages[hash]();
    refresh = setInterval(() => {
      if (document.hidden || status.setup) return;
      (hash === "#/status" ? Promise.all([statusPage(), updateAlarm()]) : updateAlarm()).catch(() => {});
    }, 10000);
  } catch (err) {
    main.replaceChildren(h("p", { className: "note bad" }, "Cannot reach the backup server: " + err.message));
  }
}
addEventListener("hashchange", route);
route();
