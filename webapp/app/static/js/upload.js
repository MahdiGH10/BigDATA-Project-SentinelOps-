/* Importer: choose a file, preview 10 rows, upload with progress, follow the REAL status, browse past uploads.
 * "Success" is only shown once the reconciler says the documents are in Elasticsearch (status indexed).
 * File names and rows are untrusted: text nodes only.
 */
"use strict";

(() => {
  const $ = (id) => document.getElementById(id);
  const maxBytes = Number($("upload-panel").dataset.maxBytes);
  const EXTENSIONS = { csv: "csv", jsonl: "jsonl", txt: "txt" };
  // the API serialises JSON with sorted keys, so the preview restores the log column order itself
  const FIELD_ORDER = ["ts", "level", "service", "host_name", "action", "outcome", "src_ip", "user", "dst_port", "url_path", "msg"];
  let selected = null;
  let table = null;
  let follow = 0; // generation counter: a new upload stops the previous polling

  // ---- choosing a file ------------------------------------------------------------------------------------
  function problemWith(file) {
    const ext = file.name.split(".").pop().toLowerCase();
    if (ext === "json") return "Les tableaux JSON ne sont pas acceptés : utilisez JSON Lines (.jsonl).";
    if (!Object.hasOwn(EXTENSIONS, ext)) return "Format non accepté : .csv, .jsonl ou .txt.";
    if (file.size === 0) return "Le fichier est vide.";
    if (file.size > maxBytes - 4096) return `Fichier trop volumineux : ${SO.bytes(file.size)} (maximum ${SO.bytes(maxBytes)}).`;
    const declared = $("format").value;
    if (declared && declared !== EXTENSIONS[ext]) return `Le type choisi (${declared}) ne correspond pas à l'extension .${ext}.`;
    return null;
  }

  function choose(file) {
    selected = file || null;
    follow += 1;
    $("preview-section").classList.add("hidden");
    SO.clear($("tracking"));
    const problem = selected ? problemWith(selected) : null;
    $("file-info").textContent = selected ? `${selected.name} · ${SO.bytes(selected.size)}${problem ? ` — ${problem}` : ""}` : "Aucun fichier sélectionné.";
    $("file-info").style.color = problem ? "var(--red)" : "";
    $("preview-button").disabled = $("upload-button").disabled = !selected || Boolean(problem);
  }

  function formData() {
    const body = new FormData();
    if ($("format").value) body.append("format", $("format").value);
    body.append("file", selected);
    return body;
  }

  // ---- preview --------------------------------------------------------------------------------------------
  function showPreview(data) {
    $("preview-section").classList.remove("hidden");
    $("preview-title").textContent = `Aperçu · ${data.filename} · ${SO.number(data.rows_total)} lignes, ${SO.number(data.rows_invalid)} invalide(s)`;
    SO.clear($("preview-warnings"));
    for (const w of data.warnings) $("preview-warnings").append(SO.el("div", { class: "notice notice-warning" }, `Ligne ${w.line} : ${w.problem}`));
    const rows = data.preview;
    const found = new Set(rows.filter((r) => !("_invalid_line" in r)).flatMap((r) => Object.keys(r)));
    const columns = data.format === "txt" ? ["line", "raw"]
      : [...FIELD_ORDER.filter((c) => found.has(c)), ...[...found].filter((c) => !FIELD_ORDER.includes(c))];
    const cell = (value) => (value !== null && typeof value === "object" ? JSON.stringify(value) : value ?? "");
    const body = rows.map((r) => ("_invalid_line" in r
      ? SO.el("tr", {}, SO.el("td", { colspan: columns.length }, SO.el("span", { class: "badge status-failed" }, `ligne ${r._invalid_line} invalide`), " ", r.raw))
      : SO.el("tr", {}, columns.map((c) => SO.el("td", {}, cell(r[c]))))));
    SO.clear($("preview"));
    $("preview").append(SO.el("table", { class: "data-table" },
      SO.el("thead", {}, SO.el("tr", {}, columns.map((c) => SO.el("th", { scope: "col" }, c)))),
      SO.el("tbody", {}, body)));
  }

  async function preview() {
    $("preview-section").classList.remove("hidden");
    SO.state($("preview"), "loading", "Vérification du fichier…");
    SO.clear($("preview-warnings"));
    const result = await SO.api("/api/v1/files/validate", { method: "POST", body: formData() });
    if (result.ok) showPreview(result.data);
    else {
      $("preview-title").textContent = "Fichier refusé";
      SO.state($("preview"), "error", result.error);
    }
  }

  // ---- upload and follow ----------------------------------------------------------------------------------
  function send() {
    $("upload-button").disabled = true;
    $("progress-box").classList.remove("hidden");
    $("progress").value = 0;
    const request = new XMLHttpRequest(); // fetch cannot report upload progress
    request.open("POST", "/api/v1/files");
    request.upload.addEventListener("progress", (event) => {
      if (!event.lengthComputable) return;
      const percent = Math.round((event.loaded / event.total) * 100);
      $("progress").value = percent;
      $("progress-label").textContent = `Envoi… ${percent} %`;
    });
    const failed = (message) => {
      $("progress-box").classList.add("hidden");
      $("upload-button").disabled = false;
      SO.notify("error", `Import impossible : ${message}`);
    };
    request.addEventListener("error", () => failed("connexion interrompue."));
    request.addEventListener("load", () => {
      let body = null;
      try { body = JSON.parse(request.responseText); } catch { /* not JSON */ }
      if (request.status !== 202 || !body) return failed(body?.detail || `erreur HTTP ${request.status}`);
      $("progress").value = 100;
      $("progress-label").textContent = "Fichier reçu.";
      SO.notify("warning", `${body.filename} reçu : ingestion en cours, le succès sera confirmé par Elasticsearch.`);
      table?.ajax.reload(null, false);
      track(body.id, body.filename);
    });
    request.send(formData());
  }

  async function track(fileId, name) {
    const generation = ++follow;
    const deadline = Date.now() + 5 * 60 * 1000;
    let announced = null;
    while (generation === follow && Date.now() < deadline) {
      const result = await SO.api(`/api/v1/files/${fileId}`);
      if (generation !== follow) return;
      if (result.ok) {
        const f = result.data;
        SO.clear($("tracking"));
        $("tracking").append(SO.el("p", { class: "text-sm" }, `${name} : `, SO.statusBadge(f.status),
          ` ${SO.number(f.rows_indexed ?? 0)} / ${SO.number(f.rows_total)} événements confirmés`,
          f.rows_rejected ? ` · ${f.rows_rejected} ligne(s) rejetée(s)` : "", f.error ? ` · ${f.error}` : ""));
        if (f.status !== announced && ["indexed", "partial", "failed"].includes(f.status)) {
          announced = f.status;
          table?.ajax.reload(null, false);
          if (f.status === "indexed") SO.notify("success", `${name} : ${SO.number(f.rows_indexed)} événements indexés.`);
          else SO.notify("error", `${name} : ${f.status === "partial" ? "ingestion partielle" : "ingestion en échec"}${f.error ? ` (${f.error})` : ""}.`);
        }
        if (f.status === "indexed") return;
      } else {
        SO.state($("tracking"), "error", `Statut indisponible : ${result.error}`);
      }
      await new Promise((resolve) => setTimeout(resolve, 2000));
    }
  }

  // ---- history --------------------------------------------------------------------------------------------
  // a file's events can be old: search the widest window the API allows (90 days)
  const logsLink = (fileId) => `/search?${new URLSearchParams({ file_id: fileId, from: new Date(Date.now() - 89 * 86400000).toISOString().slice(0, 10) })}`;
  const SORTABLE = ["original_name", "created_at", "size_bytes", "status", "rows_total"];
  const column = (fill) => ({ data: null, defaultContent: "", createdCell: (td, _data, row) => td.replaceChildren(...[fill(row)].flat()) });

  async function fetchPage(request, callback) {
    const order = request.order[0] || { column: 1, dir: "desc" };
    const params = new URLSearchParams({
      page: String(Math.floor(request.start / request.length) + 1),
      page_size: String(request.length),
      sort: `${order.dir === "desc" ? "-" : ""}${SORTABLE[order.column]}`,
    });
    for (const [key, id] of [["status", "filter-status"], ["from", "filter-from"], ["to", "filter-to"]]) {
      if ($(id).value) params.set(key, $(id).value);
    }
    const result = await SO.api(`/api/v1/files?${params}`);
    if (!result.ok) SO.notify("error", `Liste des fichiers indisponible : ${result.error}`);
    const total = result.ok ? result.data.total : 0;
    callback({ draw: request.draw, data: result.ok ? result.data.items : [], recordsTotal: total, recordsFiltered: total });
  }

  function buildTable() {
    if (typeof DataTable === "undefined") {
      SO.notify("error", "Bibliothèque de tableaux indisponible (CDN).");
      return;
    }
    table = new DataTable("#history", {
      serverSide: true, processing: true, searching: false, lengthChange: false, pageLength: 10, autoWidth: false,
      order: [[1, "desc"]], ajax: fetchPage,
      columns: [
        column((r) => document.createTextNode(r.original_name)),
        column((r) => document.createTextNode(SO.dateTime(r.created_at))),
        column((r) => document.createTextNode(SO.bytes(r.size_bytes))),
        column((r) => SO.statusBadge(r.status)),
        column((r) => document.createTextNode(`${SO.number(r.rows_indexed ?? 0)} / ${SO.number(r.rows_total)}${r.rows_rejected ? ` · ${r.rows_rejected} rejetée(s)` : ""}`)),
        { ...column((r) => SO.el("a", { class: "underline", href: logsLink(r.file_id) }, "voir les logs")), orderable: false },
      ],
      language: {
        thousands: "\u202f", // French digit grouping
        emptyTable: "Aucun fichier pour ces filtres.", processing: "Chargement…", info: "_START_–_END_ sur _TOTAL_ fichiers",
        infoEmpty: "0 fichier", paginate: { first: "«", previous: "‹", next: "›", last: "»" },
      },
    });
  }

  // ---- wiring ---------------------------------------------------------------------------------------------
  $("file").addEventListener("change", (event) => choose(event.target.files[0]));
  $("format").addEventListener("change", () => choose(selected));
  const zone = $("dropzone");
  for (const name of ["dragenter", "dragover"]) zone.addEventListener(name, (e) => { e.preventDefault(); zone.classList.add("bg-teal-50"); });
  for (const name of ["dragleave", "drop"]) zone.addEventListener(name, (e) => { e.preventDefault(); zone.classList.remove("bg-teal-50"); });
  zone.addEventListener("drop", (e) => choose(e.dataTransfer.files[0]));
  $("preview-button").addEventListener("click", preview);
  $("upload-button").addEventListener("click", send);
  for (const id of ["filter-status", "filter-from", "filter-to"]) $(id).addEventListener("change", () => table?.ajax.reload());
  $("filter-reset").addEventListener("click", () => {
    for (const id of ["filter-status", "filter-from", "filter-to"]) $(id).value = "";
    table?.ajax.reload();
  });
  buildTable();
})();
