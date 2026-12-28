// The settings page and the setup assistant.
import { act, api, ask, cameras, h, icon, kindName, lang, recordings, segments, size, t, toast } from "./ui.js";

/** One line of a form: what it is on the left, the controls on the right. */
const line = (tag, label, hint, ...controls) => h(tag, { className: "field" },
  h("span", {}, label, hint && h("small", {}, hint)), h("span", { className: "control" }, ...controls));

/** Labelled input bound to obj[key]. */
function field(obj, key, label, { type = "text", hint, unit, options, ...attrs } = {}) {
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
    if (type === "number") Object.assign(input, { min: 0, step: "any", ...attrs });
    if (type === "password") {
      input.autocomplete = "new-password";
      if (obj.has_password) input.placeholder = t("stored, leave empty to keep");
    }
  }
  return line("label", label, hint, input, unit);
}

const onOff = (checked, onchange, label) => h("input", { type: "checkbox", className: "switch", role: "switch", checked, ariaLabel: label,
  onchange: (e) => onchange(e.target.checked) });
const switchRow = (label, hint, checked, onchange) => h("label", { className: "check" }, onOff(checked, onchange, label), h("span", {}, label, h("small", {}, hint)));
const toggle = (list, value, on) => { const i = list.indexOf(value); if (on && i < 0) list.push(value); if (!on && i >= 0) list.splice(i, 1); };

/** One pill per kind of event. `list` is changed in place. */
const kindPills = (list, kinds, onchange, disabled = false) => h("div", { className: "pills" }, kinds.map((k) =>
  h("label", { className: "pill" }, h("input", { type: "checkbox", disabled, checked: list.includes(k),
    onchange: (e) => { toggle(list, k, e.target.checked); onchange(); } }), icon(k), kindName(k))));

/** Connection fields. `submit(connect)` runs connect() and shows its message or error; it returns whether it worked. */
function connectionForm(inst) {
  const result = h("div");
  let again;
  async function submit(connect) {
    again = () => submit(connect);
    result.replaceChildren(h("p", { className: "muted busy" }, t("Connecting…")));
    try {
      const text = await connect();
      result.replaceChildren(h("p", { className: "note good" }, text));
      return true;
    } catch (err) {
      result.replaceChildren(h("p", { className: "note bad" }, err.message, " ",
        err.fingerprint && h("button", { onclick: () => { inst.fingerprint = err.fingerprint; again(); } }, t("Trust new certificate"))));
      return false;
    }
  }
  const node = h("div", {},
    h("div", { className: "fields" },
      field(inst, "name", t("Name"), { placeholder: t("Home") }),
      // A pinned certificate belongs to one address only.
      h("div", { className: "pinned", oninput: () => (inst.fingerprint = "") },
        field(inst, "host", t("Address"), { placeholder: "192.168.1.1", hint: t("IP or host name of the console"), spellcheck: false }),
        field(inst, "port", t("Port"), { type: "number" })),
      field(inst, "username", t("Username"), { autocomplete: "off", hint: t("Local-access-only account, without two-factor login") }),
      field(inst, "password", t("Password"), { type: "password" }),
      h("div", { className: "pinned", oninput: () => (inst.fingerprint = "") },
        field(inst, "tls", t("Certificate check"), { options: {
          pin: t("Remember this console's certificate"), verify: t("Require a public authority"), skip: t("Skip, accept any certificate") },
          hint: t("Skipping is less secure: a fake console could read the password. Use it in trusted networks or a VPN.") }))),
    result);
  return { node, submit };
}

async function testConnection(inst) {
  const found = await api("test-instance", "POST", inst);
  inst.fingerprint = found.fingerprint;
  inst.known_cameras = found.cameras;
  return t("Connected, {cameras} found.", { cameras: cameras(found.cameras.length) });
}

const backedUp = (inst, id) => inst.cameras.ids.includes(id) === (inst.cameras.mode === "include");

/** What to save: a default for the console, and for each camera whether it is backed up and with which events. */
function cameraForm(inst, kinds) {
  const known = inst.known_cameras || [];
  const ids = new Set([...inst.cameras.ids, ...Object.keys(inst.camera_events)]);
  const gone = [...ids].filter((id) => !known.some((c) => c.id === id))
    .map((id) => ({ id, name: t("Unknown camera {id}", { id: id.slice(-6) }) }));
  const wanted = (id) => backedUp(inst, id);
  const names = (list) => (list.length ? list.map(kindName).join(", ") : t("Nothing"));
  const warning = h("p", { className: "note" }, t("Continuous recording copies the full footage of cameras that record around the clock. " +
    "This needs a lot of space and bandwidth and puts constant load on the console."));
  const redraw = [() => {
    warning.hidden = ![inst.events, ...Object.values(inst.camera_events)].some((list) => list.includes("continuous"));
  }];
  const update = () => redraw.forEach((draw) => draw());

  const camera = (cam) => {
    const text = h("span", { className: "muted" });
    const body = h("div", { className: "body" });
    const drawBody = () => {
      const own = inst.camera_events[cam.id];
      body.replaceChildren(
        segments([[false, t("Console default")], [true, t("Own selection")]], !!own, (on) => {
          if (on) inst.camera_events[cam.id] = [...inst.events];
          else delete inst.camera_events[cam.id];
          drawBody();
          update();
        }),
        kindPills(own || inst.events, kinds, update, !own));
    };
    const box = h("details", { className: "camera", ontoggle: drawBody },
      h("summary", {},
        onOff(wanted(cam.id), (on) => { toggle(inst.cameras.ids, cam.id, on === (inst.cameras.mode === "include")); update(); }, t("Back up {name}", { name: cam.name })),
        h("span", { className: "name" }, cam.name), text),
      body);
    redraw.push(() => {
      const own = inst.camera_events[cam.id];
      box.classList.toggle("off", !wanted(cam.id));
      text.textContent = !wanted(cam.id) ? t("Not backed up") : cam.mode === "never" ? t("Recording is off in Protect") : own ? names(own) : t("Default");
      text.classList.toggle("own", !!own && wanted(cam.id));
    });
    return box;
  };

  const seconds = h("input", { type: "number", min: 0, max: 60, step: "any", ariaLabel: t("Skip duplicate motion recordings"),
    value: inst.skip_motion_seconds, disabled: !inst.skip_motion, oninput: (e) => (inst.skip_motion_seconds = Number(e.target.value)) });
  const duplicates = line("div", t("Skip duplicate motion recordings"),
    t("If a smart detection, such as a person, starts at about the same time on the same camera, only the detection is saved."),
    h("span", { className: "before" }, t("within")), seconds, t("seconds"),
    onOff(inst.skip_motion, (on) => { inst.skip_motion = on; seconds.disabled = !on; }, t("Skip duplicate motion recordings")));

  const node = h("div", {},
    h("h3", {}, t("Default for all cameras of this console")),
    kindPills(inst.events, kinds, () => { update(); node.querySelectorAll("details[open]").forEach((d) => d.dispatchEvent(new Event("toggle"))); }),
    warning,
    h("div", { className: "fields" }, duplicates),
    h("h3", {}, t("Cameras")),
    switchRow(t("Back up new cameras automatically"), t("Applies to cameras that you add in Protect later."), inst.cameras.mode === "exclude", (on) => {
      // Keep the same cameras backed up when switching, instead of inverting the choice.
      inst.cameras.ids = [...known, ...gone].map((c) => c.id).filter((id) => wanted(id) !== on);
      inst.cameras.mode = on ? "exclude" : "include";
      update();
    }),
    known.length + gone.length ? h("div", { className: "cameras" }, [...known, ...gone].map(camera))
      : h("p", { className: "muted" }, t("The cameras appear here after the first connection.")));
  update();
  return node;
}

const rangeForm = (inst) => h("div", { className: "fields" },
  field(inst, "backfill_days", t("Fetch existing recordings"), { type: "number", unit: t("days back"), hint: t("On first contact and after changes") }),
  field(inst, "retention_days", t("Keep recordings"), { type: "number", unit: t("days"), hint: t("0 keeps everything. Counted from the newest recording, so nothing expires after a console is lost.") }),
  field(inst, "max_gb", t("Use at most"), { type: "number", unit: "GB", hint: t("0 is unlimited. If this console needs more, its oldest recordings are deleted first.") }));

const loadForm = (inst) => h("div", { className: "fields" },
  field(inst, "parallel_downloads", t("Parallel downloads"), { type: "number", min: 1, max: 16, step: 1, hint: t("Set 1 if the console is at its limit") }),
  field(inst, "max_mbit", t("Bandwidth limit"), { type: "number", unit: "Mbit/s", hint: t("For all downloads of this console together. 0 is unlimited.") }),
  field(inst, "pause_seconds", t("Pause between downloads"), { type: "number", unit: t("seconds"), hint: t("Gives the console time to breathe") }),
  field(inst, "poll_seconds", t("Look for new recordings every"), { type: "number", unit: t("seconds"), hint: t("Safety net. New events are reported live.") }));

/** The recipients, and one line per alert with a switch and, where it has one, its limit. */
function alertForm(inst, defaults) {
  const { alerts } = inst;
  const alert = (kind, label, hint, key, before, unit) => {
    // A limit of 0 turns an alert off as well, which older configurations use.
    const on = () => alerts.send.includes(kind) && (!key || alerts[key] > 0);
    const limit = key && h("input", { type: "number", min: 0, step: "any", ariaLabel: label, value: alerts[key], disabled: !on(),
      oninput: (e) => (alerts[key] = Number(e.target.value)) });
    return line("div", label, hint, key && h("span", { className: "before" }, before), limit, key && unit, onOff(on(), (wanted) => {
      toggle(alerts.send, kind, wanted);
      if (!key) return;
      if (wanted && !alerts[key]) limit.value = alerts[key] = defaults.alerts[key];
      limit.disabled = !wanted;
    }, label));
  };
  return h("div", { className: "fields" },
    field(alerts, "to", t("Send alerts to"), { type: "emails", placeholder: "you@example.com", hint: t("Several addresses are separated by commas. Without one, this console sends no e-mails.") }),
    alert("offline", t("Connection lost"), t("The console does not answer."), "offline_minutes", t("after"), t("minutes")),
    alert("no_video", t("No new recordings"), t("Choose a longer time for quiet places."), "no_video_hours", t("after"), t("hours")),
    alert("failed", t("Recordings not fetched"), t("The console did not deliver some recordings, even after several attempts.")),
    alert("low_space", t("Storage almost full"), t("An early warning, the backup continues. The storage bar in the status changes color, too."), "low_space_percent", t("at"), t("% free")),
    alert("storage", t("Storage problem"), t("The folder is full, missing or does not respond. The backup has stopped.")));
}

function smtpForm(cfg) {
  const smtp = cfg.smtp;
  const probe = { to: cfg.instances[0]?.alerts.to[0] || "" };
  return h("div", {},
    h("div", { className: "fields" },
      field(smtp, "host", t("SMTP server"), { placeholder: "smtp.example.com" }),
      field(smtp, "port", t("Port"), { type: "number" }),
      field(smtp, "security", t("Encryption"), { options: { starttls: "STARTTLS (587)", tls: "TLS (465)", none: t("None") } }),
      field(smtp, "username", t("Username"), { autocomplete: "off", hint: t("Empty for servers without login") }),
      field(smtp, "password", t("Password"), { type: "password" }),
      field(smtp, "sender", t("From address"), { placeholder: "backup@example.com" }),
      field(cfg, "language", t("Language of e-mails"), { options: { en: "English", de: "Deutsch" } }),
      line("div", t("Send a test e-mail"), t("Uses the values above, saved or not"),
        h("input", { type: "email", ariaLabel: t("Test recipient"), placeholder: t("Test recipient"), value: probe.to, oninput: (e) => (probe.to = e.target.value) }),
        h("button", { onclick: act(async () => { await api("test-mail", "POST", { smtp, to: probe.to }); toast(t("Test e-mail sent.")); }) }, t("Send test")))));
}

const ownStorage = (inst, cfg) => field(inst, "storage", t("Folder for recordings"), { placeholder: cfg.storage, spellcheck: false,
  hint: t("Leave empty to use the default folder. After a change, existing recordings stay where they are and remain available.") });

const storageForm = (cfg) => h("div", { className: "fields" }, field(cfg, "storage", t("Folder for recordings"), { placeholder: "/backup",
  hint: t("Absolute path on this server: a local disk or an SMB/NFS share that is already mounted") }),
  field(cfg, "min_free_gb", t("Always keep free"), { type: "number", unit: "GB", hint: t("The backup stops when less than this is free.") }));

const accessForm = (cfg) => h("div", { className: "fields" }, field(cfg, "hosts", t("Names of this server"), { type: "emails", placeholder: "backup.example.com",
  spellcheck: false, hint: t("Only needed behind a reverse proxy: the names under which it publishes this page, separated by commas.") }));

// --- settings page ---

/** Number and size of the recordings of a console or of one camera. */
const amount = (instance, camera = "") => api("clips?" + new URLSearchParams({ instance, camera, limit: 1 }));
const keepOrDelete = () => [["delete", t("Delete"), "danger soft", "trash"], ["keep", t("Keep"), "primary", "check"]];

// Unsaved changes survive a visit to another page or a change of the language.
let draft = null;
const tabs = {}; // console id -> the part of its settings that is open
const plain = (cfg) => JSON.stringify(cfg, (key, value) => (key === "known_cameras" || (key === "password" && !value) ? undefined : value));
const dirty = () => !!draft && plain(draft.cfg) !== plain(draft.saved);
addEventListener("beforeunload", (e) => { if (dirty()) e.preventDefault(); });

export async function settingsPage(main, opened = null) {
  if (!dirty()) {
    const cfg = await api("config");
    draft = { cfg, saved: structuredClone(cfg) };
  }
  const { cfg, saved } = draft;
  const { kinds } = await api("status");

  /** Cameras with recordings that are backed up now, but no longer with the changed settings. */
  async function dropped() {
    const archive = await api("archive");
    return archive.filter(({ instance, id }) => {
      const [before, after] = [saved, cfg].map((c) => c.instances.find((i) => i.id === instance));
      return before && after && backedUp(before, id) && !backedUp(after, id);
    });
  }
  const save = act(async () => {
    const gone = await dropped();
    let choice = "keep";
    if (gone.length) {
      const found = await Promise.all(gone.map((c) => amount(c.instance, c.id)));
      const sum = (key) => found.reduce((all, f) => all + f[key], 0);
      choice = await ask(t("Stop backing up {names}?", { names: gone.map((c) => c.name).join(", ") }),
        t("What should happen to the existing {recordings} ({size})? Deleting cannot be undone.", { recordings: recordings(sum("count")), size: size(sum("size")) }),
        keepOrDelete());
      if (!choice) return;
    }
    await api("config", "PUT", cfg);
    draft = null;
    try {
      if (choice === "delete") for (const c of gone) await api("clips/delete", "POST", { instance: c.instance, camera: c.id });
      toast(t("Saved."));
    } catch (err) { toast(t("Saved, but the recordings are still there: {reason}", { reason: err.message }), true); }
    await settingsPage(main, [...main.querySelectorAll("details.console[open]")].map((d) => d.dataset.id));
  });
  const discard = () => { draft = null; settingsPage(main); };
  const bar = h("div", { className: "selection" }, h("span", {}, t("Unsaved changes")),
    h("button", { className: "primary", onclick: save }, t("Save")), h("button", { onclick: discard }, t("Discard")));
  const update = () => (bar.hidden = !dirty());

  const stars = [];
  const drawStars = () => stars.forEach((draw) => draw());
  /** The star of a console. Exactly one is on, so it is changed by choosing another one. */
  const star = (inst) => {
    const text = h("span", {}, t("Favorite"));
    const button = h("button", { type: "button", className: "star", title: t("The favorite is shown first under Recordings and Status."),
      ariaLabel: t("{name} is the favorite", { name: inst.name }),
      onclick: (e) => { e.preventDefault(); cfg.favorite = inst.id; drawStars(); } }, icon("star"), text);
    stars.push(() => {
      const on = cfg.favorite === inst.id;
      button.classList.toggle("on", on);
      button.ariaPressed = String(on);
      text.hidden = !on;
    });
    return button;
  };

  const card = (inst) => {
    const connection = connectionForm(inst);
    const remove = act(async () => {
      const { count, size: bytes } = await amount(inst.id);
      const choice = await ask(t("Remove {name}?", { name: inst.name }), count
        ? t("The backup stops at once. What should happen to its {recordings} ({size})? Deleting cannot be undone.", { recordings: recordings(count), size: size(bytes) })
        : t("The backup stops at once."), count ? keepOrDelete() : [["keep", t("Remove console"), "danger solid", "trash"]]);
      if (!choice) return;
      await api("instances/" + inst.id, "DELETE");
      for (const c of [cfg, saved]) {
        c.instances = c.instances.filter((i) => i.id !== inst.id);
        if (c.favorite === inst.id) c.favorite = c.instances[0]?.id || ""; // as the server does
      }
      try {
        if (choice === "delete") await api("clips/delete", "POST", { instance: inst.id });
        toast(t("{name} was removed.", { name: inst.name }));
      } catch (err) { toast(t("{name} was removed, but its recordings are still there: {reason}", { name: inst.name, reason: err.message }), true); }
      await settingsPage(main);
    });
    const about = (text) => h("p", { className: "muted" }, text);
    const parts = {
      cameras: [t("Cameras and events"), "camera", t("Cameras"), () => [cameraForm(inst, kinds)]],
      keep: [t("Storage and retention"), "storage", t("Storage"), () => [about(t("Where recordings are stored, which ones are fetched, and when they are deleted here.")),
        h("div", { className: "fields" }, ownStorage(inst, cfg)), rangeForm(inst)]],
      alerts: [t("E-mail alerts"), "ring", t("Alerts"), () => [about(t("Switched-off alerts send no e-mail, but still show up in the status.")), alertForm(inst, cfg.defaults)]],
      speed: [t("Download speed"), "speed", t("Speed"), () => [about(t("How much the backup may use of the console and the network.")), loadForm(inst)]],
      login: [t("Address and login"), "key", t("Login"), () => [about(t("How this server reaches the console.")), connection.node,
        h("div", { className: "actions" },
          h("button", { onclick: act(async () => { await connection.submit(() => testConnection(inst)); update(); }) }, t("Test connection")),
          h("button", { className: "danger", onclick: remove }, icon("trash"), t("Remove console")))]],
    };
    const panel = h("div", { className: "panel" });
    const show = (key) => { tabs[inst.id] = key; panel.replaceChildren(h("h2", {}, parts[key][0]), ...parts[key][3]()); };
    const current = tabs[inst.id] || "cameras";
    show(current);
    const box = h("details", { className: "card console", open: opened?.includes(inst.id) ?? cfg.instances.length === 1 },
      h("summary", {}, onOff(inst.enabled, (on) => (inst.enabled = on), t("Backup of {name} is active", { name: inst.name })),
        h("strong", { className: "name" }, inst.name), h("span", { className: "muted" }, inst.host), star(inst)),
      // An icon and one word fit everywhere and in every language. The full name stands above the content.
      segments(Object.entries(parts).map(([key, [title, symbol, word]]) => [key,
        [icon(symbol), h("span", { title }, word)]]), current, show, "tabs"), panel);
    box.dataset.id = inst.id;
    return box;
  };

  const adding = h("div");
  function add() {
    const inst = structuredClone(cfg.defaults);
    inst.alerts.to = [...(cfg.instances[0]?.alerts.to || [])];
    const connection = connectionForm(inst);
    const connect = act(async () => {
      let id;
      const worked = await connection.submit(async () => {
        const added = await api("instances", "POST", inst);
        id = added.id;
        toast(t("Connected, {cameras} found. The backup has started.", { cameras: cameras(added.cameras) }));
        return "";
      });
      if (!worked) return;
      const fresh = (await api("config")).instances.find((i) => i.id === id);
      cfg.instances.push(fresh);
      saved.instances.push(structuredClone(fresh));
      for (const c of [cfg, saved]) c.favorite ||= id;
      await settingsPage(main, [id]);
      main.querySelector(`[data-id="${id}"]`).scrollIntoView({ block: "start" });
    });
    adding.replaceChildren(h("section", { className: "card" }, h("h2", {}, t("Add console")), connection.node,
      h("div", { className: "fields" }, ownStorage(inst, cfg)),
      h("div", { className: "actions" }, h("button", { className: "primary", onclick: connect }, t("Connect and start backup")),
        h("button", { onclick: () => adding.replaceChildren(addButton) }, t("Cancel")))));
    adding.querySelector("input").focus();
  }
  const addButton = h("button", { className: "add", onclick: add }, icon("plus"), t("Add console"));
  adding.append(addButton);

  const page = h("div", { oninput: update, onchange: update, onclick: () => setTimeout(update) },
    h("h1", {}, t("Settings")), cfg.instances.map(card), adding,
    h("section", { className: "card" }, h("h2", {}, t("Default storage")),
      h("p", { className: "muted" }, t("For all consoles without a folder of their own.")), storageForm(cfg)),
    h("section", { className: "card" }, h("h2", {}, t("Access to this page")), accessForm(cfg)),
    h("section", { className: "card" }, h("h2", {}, t("E-mail account")), smtpForm(cfg)), bar);
  main.replaceChildren(page);
  drawStars();
  update();
}

// --- setup assistant ---

let setup = null;

export async function setupPage(main) {
  if (!setup) {
    const cfg = await api("config");
    if (!cfg.instances.length) cfg.instances.push(structuredClone(cfg.defaults));
    cfg.storage ||= "/backup";
    cfg.language = lang;
    setup = { cfg, step: 0, tested: "" };
  }
  const { cfg } = setup;
  const inst = cfg.instances[0];
  const { kinds } = await api("status");
  const connection = connectionForm(inst);
  const address = () => JSON.stringify([inst.name, inst.host, inst.port, inst.username, inst.password, inst.tls]);
  const steps = [
    [t("Connect your console"), () => [
      h("p", { className: "muted" }, t("In UniFi OS, create a user with local access only and access to Protect. Its recordings are copied to this server.")),
      connection.node]],
    [t("Choose cameras and events"), () => [cameraForm(inst, kinds)]],
    [t("Choose the time range"), () => [rangeForm(inst)]],
    [t("Choose a storage folder"), () => [storageForm(cfg)]],
    [t("Set up e-mail alerts"), () => [
      h("p", { className: "muted" }, t("Optional. You are told when the console is unreachable, recordings stop or the storage fails.")),
      smtpForm(cfg), h("h3", {}, t("When and to whom")), alertForm(inst, cfg.defaults)]],
  ];
  const next = act(async () => {
    if (setup.step === 0 && setup.tested !== address()) {
      if (!(await connection.submit(() => testConnection(inst)))) return;
      setup.tested = address();
      toast(t("Connected, {cameras} found.", { cameras: cameras(inst.known_cameras.length) }));
    }
    if (setup.step < steps.length - 1) { setup.step++; draw(); return; }
    await api("config", "PUT", cfg);
    setup = null;
    toast(t("Setup complete. The backup has started."));
    location.hash = "#/status";
  });
  function draw() {
    const { step } = setup;
    const [title, content] = steps[step];
    main.replaceChildren(
      h("div", { className: "steps", role: "img", ariaLabel: t("Step {n} of {total}", { n: step + 1, total: steps.length }) }, steps.map((_, i) => h("span", { className: i <= step ? "on" : "" }))),
      h("section", { className: "card" }, h("h1", {}, title), ...content(), h("div", { className: "actions" },
        step > 0 && h("button", { onclick: () => { setup.step--; draw(); } }, t("Back")),
        h("button", { className: "primary", onclick: next }, step === 0 ? t("Connect") : step < steps.length - 1 ? t("Continue") : t("Finish and start backup")))));
  }
  draw();
}
