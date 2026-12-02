/* Historique: recent searches from /api/v1/search-history, with a link to run each one again. Text nodes only. */
"use strict";

(() => {
  const container = document.getElementById("history-list");
  const LABELS = { level: "niveau", service: "service", ip: "IP", user: "utilisateur", outcome: "résultat", file_id: "fichier" };

  function searchLink(entry) {
    const params = new URLSearchParams();
    if (entry.query) params.set("q", entry.query);
    for (const key of Object.keys(LABELS)) {
      const value = entry.filters?.[key];
      const flat = Array.isArray(value) ? value.join(",") : value;
      if (flat) params.set(key, flat);
    }
    for (const key of ["from", "to"]) if (entry.filters?.[key]) params.set(key, entry.filters[key].slice(0, 10));
    return `/search?${params}`;
  }

  function describe(filters = {}) {
    const parts = Object.entries(LABELS)
      .map(([key, label]) => {
        const value = Array.isArray(filters[key]) ? filters[key].join(", ") : filters[key];
        return value ? `${label} : ${value}` : null;
      })
      .filter(Boolean);
    if (filters.from && filters.to) parts.push(`${filters.from.slice(0, 10)} → ${filters.to.slice(0, 10)}`);
    return parts.join(" · ") || "aucun filtre";
  }

  async function load() {
    SO.state(container, "loading", "Chargement…");
    const result = await SO.api("/api/v1/search-history?limit=50");
    if (!result.ok) {
      SO.state(container, "error", result.error, load);
      return;
    }
    if (!result.data.items.length) {
      SO.state(container, "empty", "Aucune recherche enregistrée : lancez une recherche depuis Explorer.");
      return;
    }
    const rows = result.data.items.map((entry) => SO.el("tr", {},
      SO.el("td", { class: "whitespace-nowrap" }, SO.dateTime(entry.created_at)),
      SO.el("td", {}, entry.query || "—"),
      SO.el("td", {}, describe(entry.filters)),
      SO.el("td", {}, SO.number(entry.hits)),
      SO.el("td", { class: "whitespace-nowrap" }, `${entry.took_ms} ms`),
      SO.el("td", {}, SO.el("a", { class: "btn btn-secondary", href: searchLink(entry) }, "Relancer"))));
    SO.clear(container);
    container.append(SO.el("table", { class: "data-table" },
      SO.el("thead", {}, SO.el("tr", {}, ["Date", "Texte", "Filtres", "Résultats", "Durée", "Action"].map((h) => SO.el("th", { scope: "col" }, h)))),
      SO.el("tbody", {}, rows)));
  }

  load();
})();
