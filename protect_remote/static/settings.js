// The settings page and the setup assistant.
import { act, api, cameras, h, icon, kindName, lang, number, segments, t, toast } from "./ui.js";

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
    if (type === "number") Object.assign(input, { min: 0, step: "any", ...attrs });
    if (type === "password") {
      input.autocomplete = "new-password";
      if (obj.has_password) input.placeholder = t("stored, leave empty to keep");
    }
  }
  return h("label", { className: "field" + (wide ? " wide" : "") }, label, input, hint && h("small", {}, hint));
}

const onOff = (checked, onchange, label) => h("input", { type: "checkbox", className: "switch", role: "switch", checked, ariaLabel: label,
  onchange: (e) => onchange(e.target.checked) });
const switchRow = (label, checked, onchange) => h("label", { className: "check" }, onOff(checked, onchange, label), h("span", {}, label));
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

/** What to save: a default for the console, and for each camera whether it is backed up and with which events. */
function cameraForm(inst, kinds) {
  const known = inst.known_cameras || [];
  const ids = new Set([...inst.cameras.ids, ...Object.keys(inst.camera_events)]);
  const gone = [...ids].filter((id) => !known.some((c) => c.id === id))
    .map((id) => ({ id, name: t("Unknown camera {id}", { id: id.slice(-6) }) }));
  const wanted = (id) => inst.cameras.ids.includes(id) === (inst.cameras.mode === "include");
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

  const node = h("div", {},
    h("h3", {}, t("Default for all cameras of this console")),
    kindPills(inst.events, kinds, () => { update(); node.querySelectorAll("details[open]").forEach((d) => d.dispatchEvent(new Event("toggle"))); }),
    warning,
    h("h3", {}, t("Cameras")),
    known.length + gone.length ? h("div", { className: "cameras" }, [...known, ...gone].map(camera))
      : h("p", { className: "muted" }, t("The cameras appear here after the first connection.")),
    switchRow(t("Back up new cameras automatically"), inst.cameras.mode === "exclude", (on) => {
      // Keep the same cameras backed up when switching, instead of inverting the choice.
      inst.cameras.ids = [...known, ...gone].map((c) => c.id).filter((id) => wanted(id) !== on);
      inst.cameras.mode = on ? "exclude" : "include";
      update();
    }));
  update();
  return node;
}

const rangeForm = (inst) => h("div", { className: "fields" },
  field(inst, "backfill_days", t("Fetch existing recordings, days back"), { type: "number", hint: t("On first contact and after changes") }),
  field(inst, "retention_days", t("Keep recordings, days"), { type: "number", hint: t("0 keeps everything. Counted from the newest recording, so nothing expires after a console is lost.") }));

const loadForm = (inst) => h("div", { className: "fields" },
  field(inst, "parallel_downloads", t("Parallel downloads"), { type: "number", min: 1, max: 16, step: 1, hint: t("Set 1 if the console is at its limit") }),
  field(inst, "max_mbit", t("Bandwidth limit, Mbit/s"), { type: "number", hint: t("For all downloads of this console together. 0 is unlimited.") }),
  field(inst, "pause_seconds", t("Pause between downloads, seconds"), { type: "number" }),
  field(inst, "poll_seconds", t("Regular check, seconds"), { type: "number", hint: t("Safety net. New events are reported live.") }));

const alertForm = (inst) => h("div", { className: "fields" },
  field(inst.alerts, "to", t("Send alerts to"), { type: "emails", wide: true, placeholder: "you@example.com, admin@example.com" }),
  field(inst.alerts, "no_video_hours", t("No new recordings for, hours"), { type: "number", hint: t("0 turns this alert off") }),
  field(inst.alerts, "offline_minutes", t("No connection for, minutes"), { type: "number", hint: t("0 turns this alert off") }));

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
      field(cfg, "language", t("Language of e-mails"), { options: { en: "English", de: "Deutsch" } })),
    h("div", { className: "actions" }, h("input", { type: "email", ariaLabel: t("Test recipient"), placeholder: t("Test recipient"), value: probe.to, oninput: (e) => (probe.to = e.target.value) }),
      h("button", { onclick: act(async () => { await api("test-mail", "POST", { smtp, to: probe.to }); toast(t("Test e-mail sent.")); }) }, t("Send test"))));
}

const storageForm = (cfg) => h("div", { className: "fields" }, field(cfg, "storage", t("Folder for recordings"), { wide: true, placeholder: "/backup",
  hint: t("Absolute path on this server: a local disk or an SMB/NFS share that is already mounted") }));

// --- settings page ---

// Unsaved changes survive a visit to another page or a change of the language.
let draft = null;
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

  const save = act(async () => {
    await api("config", "PUT", cfg);
    draft = null;
    toast(t("Saved."));
    await settingsPage(main, [...main.querySelectorAll("details.console[open]")].map((d) => d.dataset.id));
  });
  const discard = () => { draft = null; settingsPage(main); };
  const bar = h("div", { className: "selection" }, h("span", {}, t("Unsaved changes")),
    h("button", { className: "primary", onclick: save }, t("Save")), h("button", { onclick: discard }, t("Discard")));
  const update = () => (bar.hidden = !dirty());

  const card = (inst) => {
    const connection = connectionForm(inst);
    const part = (title, brief, open, ...content) => {
      const text = h("span", { className: "muted" });
      const box = h("details", { className: "part", open }, h("summary", {}, h("strong", {}, title), text), ...content);
      const draw = () => (text.textContent = brief());
      box.addEventListener("input", draw);
      box.addEventListener("change", draw);
      draw();
      return box;
    };
    const remove = act(async () => {
      if (!confirm(t("Remove {name}? The backup stops at once. Its recordings are kept.", { name: inst.name }))) return;
      await api("instances/" + inst.id, "DELETE");
      for (const c of [cfg, saved]) c.instances = c.instances.filter((i) => i.id !== inst.id);
      toast(t("{name} was removed. Its recordings are kept.", { name: inst.name }));
      await settingsPage(main);
    });
    const days = (n) => (n ? t("{n} days", { n: number(n, 1) }) : t("everything"));
    const box = h("details", { className: "card console", open: opened?.includes(inst.id) ?? cfg.instances.length === 1 },
      h("summary", {}, onOff(inst.enabled, (on) => (inst.enabled = on), t("Backup of {name} is active", { name: inst.name })),
        h("strong", { className: "name" }, inst.name), h("span", { className: "muted" }, inst.host)),
      part(t("Cameras and events"), () => {
        const off = (inst.known_cameras || []).filter((c) => inst.cameras.ids.includes(c.id) !== (inst.cameras.mode === "include")).length;
        return t("{n} of {cameras}", { n: (inst.known_cameras || []).length - off, cameras: cameras((inst.known_cameras || []).length) });
      }, true, cameraForm(inst, kinds)),
      part(t("Time range"), () => t("keep {time}", { time: days(inst.retention_days) }), false, rangeForm(inst)),
      part(t("E-mail alerts"), () => inst.alerts.to.join(", ") || t("off"), false, alertForm(inst)),
      part(t("Load on the console"), () => t("{n} parallel, {limit}", { n: inst.parallel_downloads,
        limit: inst.max_mbit ? `${number(inst.max_mbit, 1)} Mbit/s` : t("unlimited") }), false, loadForm(inst)),
      part(t("Connection"), () => `${inst.username}@${inst.host}`, false, connection.node,
        h("div", { className: "actions" },
          h("button", { onclick: act(async () => { await connection.submit(() => testConnection(inst)); update(); }) }, t("Test connection")))),
      h("div", { className: "actions" }, h("button", { className: "danger", onclick: remove }, icon("trash"), t("Remove console"))));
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
      await settingsPage(main, [id]);
      main.querySelector(`[data-id="${id}"]`).scrollIntoView({ block: "start" });
    });
    adding.replaceChildren(h("section", { className: "card" }, h("h2", {}, t("Add console")), connection.node,
      h("div", { className: "actions" }, h("button", { className: "primary", onclick: connect }, t("Connect and start backup")),
        h("button", { onclick: () => adding.replaceChildren(addButton) }, t("Cancel")))));
    adding.querySelector("input").focus();
  }
  const addButton = h("button", { className: "add", onclick: add }, icon("plus"), t("Add console"));
  adding.append(addButton);

  const page = h("div", { oninput: update, onchange: update, onclick: () => setTimeout(update) },
    h("h1", {}, t("Settings")), cfg.instances.map(card), adding,
    h("section", { className: "card" }, h("h2", {}, t("Storage")), storageForm(cfg)),
    h("section", { className: "card" }, h("h2", {}, t("E-mail account")), smtpForm(cfg)), bar);
  main.replaceChildren(page);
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
      smtpForm(cfg), h("h3", {}, t("When and to whom")), alertForm(inst)]],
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
