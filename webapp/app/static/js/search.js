/* Explorer: filters live in the URL; results come from /api/v1/logs (50 per page).
 * Only the "Rechercher" button (or clicking an IP / user) records a search; paging, sorting and opening a link do not.
 * Every value shown here comes from logs, i.e. from an attacker: text nodes only.
 */
"use strict";

(() => {
  const $ = (id) => document.getElementById(id);
  const FORM_FIELDS = ["q", "level", "service", "from", "to"];
  const EXTRA = { ip: "IP", user: "Utilisateur", outcome: "Résultat", file_id: "Fichier" };
  const PAGE_SIZE = 50;
  const WINDOW_LIMIT = 10000; // Elasticsearch result window: pages stop there
  const SORTS = { 0: "timestamp", 1: "level", 2: "service" };
  let extra = {};
  let table = null;
  let recordNext = false;

  const isoDay = (offset) => new Date(Date.now() - offset * 86400000).toISOString().slice(0, 10);

  function filters() {
    const params = new URLSearchParams();
    for (const id of FORM_FIELDS) if ($(id).value.trim()) params.set(id, $(id).value.trim());
    for (const [key, value] of Object.entries(extra)) params.set(key, value);
    return params;
  }

  function chips() {
    SO.clear($("active-filters"));
    for (const [key, value] of Object.entries(extra)) {
      $("active-filters").append(SO.el("button", {
        type: "button", class: "badge status-queued", "aria-label": `Retirer le filtre ${EXTRA[key]}`,
        onclick: () => { delete extra[key]; run(true); },
      }, `${EXTRA[key]} : ${value} ×`));
    }
  }

  function fill(params) {
    for (const id of FORM_FIELDS) {
      let value = params.get(id) || "";
      if (id === "level") value = value.toUpperCase() === "WARN" ? "WARNING" : value.toUpperCase();
      if (id === "service" && value && ![...$("service").options].some((o) => o.value === value)) $("service").append(new Option(value, value));
      $(id).value = value;
    }
    if (!params.get("from")) $("from").value = isoDay(30);
    if (!params.get("to")) $("to").value = isoDay(0);
    extra = Object.fromEntries(Object.keys(EXTRA).filter((k) => params.get(k)).map((k) => [k, params.get(k)]));
  }

  function run(record) {
    recordNext = record;
    chips();
    const params = filters();
    history.replaceState(null, "", `${location.pathname}?${params}`);
    $("export").href = `/api/v1/logs/export?${params}`;
    if (table) table.ajax.reload();
  }

  const addFilter = (key, value) => { extra[key] = value; $("detail").close(); run(true); };
  const pivot = (key, value) => SO.el("button", { type: "button", class: "underline", title: `Filtrer sur ${value}`, onclick: () => addFilter(key, value) }, value);

  // ---- detail dialog --------------------------------------------------------------------------------------
  function flatten(value, prefix, out) {
    if (value !== null && typeof value === "object" && !Array.isArray(value)) {
      for (const [key, child] of Object.entries(value)) flatten(child, prefix ? `${prefix}.${key}` : key, out);
    } else {
      out.push([prefix, Array.isArray(value) ? value.join(", ") : String(value ?? "—")]);
    }
    return out;
  }

  function showDetail(event) {
    const rows = flatten(event, "", []).sort(([a], [b]) => a.localeCompare(b)).map(([key, value]) => SO.el("tr", {},
      SO.el("th", { scope: "row" }, key),
      SO.el("td", {}, key === "source.ip" ? pivot("ip", value) : key === "user.name" ? pivot("user", value) : key === "file.id" ? pivot("file_id", value) : value)));
    SO.clear($("detail-body"));
    $("detail-body").append(SO.el("table", { class: "data-table" }, SO.el("tbody", {}, rows)));
    $("detail").showModal();
  }

  // ---- results --------------------------------------------------------------------------------------------
  const column = (build, orderable) => ({
    data: null, defaultContent: "", orderable, createdCell: (td, _data, row) => td.replaceChildren(...[build(row)].flat()),
  });
  const text = (value) => document.createTextNode(value);

  function context(e) {
    const parts = [text(e.message || "—")];
    const meta = [];
    if (e.source?.ip) meta.push(text("IP "), pivot("ip", e.source.ip));
    if (e.user?.name) meta.push(text(meta.length ? " · " : ""), pivot("user", e.user.name));
    if (e.event?.outcome) meta.push(text(`${meta.length ? " · " : ""}${e.event.outcome}`));
    if (meta.length) parts.push(SO.el("div", { class: "text-xs text-slate-500" }, meta));
    return parts;
  }

  async function fetchPage(request, callback) {
    const order = request.order[0];
    const page = Math.floor(request.start / PAGE_SIZE) + 1;
    const params = filters();
    if (order) params.set("sort", `${order.dir === "desc" ? "-" : ""}${SORTS[order.column]}`);
    $("export").href = `/api/v1/logs/export?${params}`;
    params.set("page", String(page));
    params.set("record", String(recordNext && page === 1));
    recordNext = false;
    $("summary").textContent = "";
    const result = await SO.api(`/api/v1/logs?${params}`);
    if (!result.ok) {
      $("summary").textContent = `Recherche impossible : ${result.error}`;
      callback({ draw: request.draw, data: [], recordsTotal: 0, recordsFiltered: 0 });
      return;
    }
    const { total, took_ms: took, items } = result.data;
    const reachable = Math.min(total, WINDOW_LIMIT);
    $("summary").textContent = `${SO.number(total)} résultat(s) · ${took} ms` +
      (total > WINDOW_LIMIT ? ` · seuls les ${SO.number(WINDOW_LIMIT)} premiers sont consultables ici : affinez les filtres ou exportez` : "");
    callback({ draw: request.draw, data: items, recordsTotal: reachable, recordsFiltered: reachable });
  }

  function buildTable() {
    if (typeof DataTable === "undefined") {
      SO.notify("error", "Bibliothèque de tableaux indisponible (CDN).");
      return;
    }
    table = new DataTable("#results", {
      serverSide: true, processing: true, searching: false, lengthChange: false, pageLength: PAGE_SIZE, autoWidth: false,
      order: [], ajax: fetchPage,
      columns: [
        column((e) => text(SO.dateTime(e["@timestamp"])), true),
        column((e) => SO.levelBadge(e.log?.level), true),
        column((e) => text(e.service?.name || "—"), true),
        column(context, false),
        column((e) => SO.el("button", { type: "button", class: "btn btn-secondary", onclick: () => showDetail(e) }, "Détails"), false),
      ],
      language: {
        thousands: "\u202f", // French digit grouping
        emptyTable: "Aucun événement pour ces filtres : élargissez la période ou réinitialisez.", processing: "Recherche…",
        info: "_START_–_END_ sur _TOTAL_", infoEmpty: "0 résultat", paginate: { first: "«", previous: "‹", next: "›", last: "»" },
      },
    });
  }

  async function loadServices() {
    const result = await SO.api("/api/v1/stats?days=90");
    if (!result.ok) return;
    const current = $("service").value;
    for (const { key } of result.data.series.by_service) {
      if (![...$("service").options].some((o) => o.value === key)) $("service").append(new Option(key, key));
    }
    $("service").value = current;
  }

  $("search-form").addEventListener("submit", (event) => { event.preventDefault(); run(true); });
  $("reset").addEventListener("click", () => { fill(new URLSearchParams()); run(false); });
  $("detail-close").addEventListener("click", () => $("detail").close());
  fill(new URLSearchParams(location.search));
  run(false);
  buildTable();
  loadServices();
})();
