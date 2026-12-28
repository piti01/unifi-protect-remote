// What takes up the storage of a console: a ring by camera or by kind of event, and the same as a list.
import { api, h, kindName, lang, number, segments, size, svg, t, toast } from "./ui.js";

const MOST = 6; // more parts than this cannot be told apart, the smallest become "Other"
const GAP = 0.6; // percent of the ring between two parts
const charts = new Map(); // console id -> chart; kept, so that updating the status does not disturb it

/** `i` is a console of the status, `order` the kinds of events in their fixed order. */
export function usageChart(i, order) {
  let chart = charts.get(i.id);
  if (chart?.lang !== lang) charts.set(i.id, (chart = create(i.id, order, chart?.by)));
  const version = `${i.clips.done?.count} ${i.clips.done?.size}`;
  if (chart.version !== version) {
    chart.version = version;
    chart.load().catch((err) => { chart.version = ""; toast(err.message, true); });
  }
  return chart.node;
}

function create(id, order, by = "camera") {
  const ring = svg("svg", { viewBox: "0 0 120 120", "aria-hidden": "true" });
  const middle = h("div", { className: "middle" });
  const list = h("ul");
  let data = { camera: [], kind: [] };

  function parts() {
    const all = data[by].filter((p) => p.size > 0).sort((a, b) => b.size - a.size);
    const place = (p) => (by === "kind" ? String((order.indexOf(p.id) + 1 || 99) + 100) : p.id);
    // Not by size: a part keeps its color while the sizes change.
    const shown = all.slice(0, all.length > MOST + 1 ? MOST : MOST + 1).sort((a, b) => (place(a) < place(b) ? -1 : 1))
      .map((p, n) => ({ name: by === "kind" ? kindName(p.id) : p.name, size: p.size, color: "s" + (n + 1) }));
    const rest = all.slice(shown.length).reduce((sum, p) => sum + p.size, 0);
    return rest ? [...shown, { name: t("Other"), size: rest, color: "rest" }] : shown;
  }

  function draw() {
    const found = parts();
    const total = found.reduce((sum, p) => sum + p.size, 0);
    const percent = (p) => (p.size / total < 0.01 ? "< 1 %" : `${number((100 * p.size) / total)} %`);
    const marks = [];
    /** Point at one part, or at none. */
    const point = (n) => {
      marks.forEach((pair, i) => pair.forEach((el) => el.classList.toggle("dim", n >= 0 && i !== n)));
      const p = found[n];
      middle.replaceChildren(h("strong", {}, p ? percent(p) : size(total)), h("small", {}, p ? p.name : t("Recordings")));
    };
    let start = 0;
    found.forEach((p, n) => {
      const share = (100 * p.size) / total;
      const length = found.length > 1 ? Math.max(share - GAP, 0.4) : 100;
      const arc = svg("circle", { cx: 60, cy: 60, r: 49, pathLength: 100, class: p.color,
        "stroke-dasharray": `${length} ${100 - length}`, "stroke-dashoffset": -start });
      const row = h("li", {}, h("i", { className: p.color }), h("span", { className: "name", title: p.name }, p.name),
        h("span", { className: "num" }, size(p.size)), h("span", { className: "num" }, percent(p)));
      for (const el of [arc, row]) {
        el.addEventListener("pointerenter", () => point(n));
        el.addEventListener("pointerleave", () => point(-1));
      }
      marks.push([arc, row]);
      start += share;
    });
    ring.replaceChildren(...marks.map(([arc]) => arc));
    list.replaceChildren(...marks.map(([, row]) => row));
    point(-1);
    node.hidden = !total;
  }

  const node = h("div", { className: "usage", hidden: true },
    h("div", { className: "row" }, h("h3", { className: "grow" }, t("Space used by recordings")),
      segments([["camera", t("By camera")], ["kind", t("By event")]], by, (value) => { chart.by = by = value; draw(); })),
    h("div", { className: "shares" }, h("div", { className: "ring" }, ring, middle), list));
  const chart = { node, lang, by, version: "", load: async () => { data = await api("usage/" + id); draw(); } };
  return chart;
}
