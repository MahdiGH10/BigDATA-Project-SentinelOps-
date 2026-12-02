/* Vue SOC: KPI cards, charts and latest events. Everything shown comes from the API; text nodes only. */
"use strict";

(() => {
  const $ = (id) => document.getElementById(id);
  const charts = {};
  let timer = null;
  let paused = false;

  function drawChart(id, config) {
    if (typeof Chart === "undefined") {
      SO.state($(id).parentElement, "error", "Bibliothèque graphique indisponible (CDN).");
      return;
    }
    if (charts[id]) {
      charts[id].data = config.data;
      charts[id].update("none");
    } else {
      charts[id] = new Chart($(id), config);
    }
  }

  function showStats(stats) {
    const k = stats.kpis;
    $("kpi-total").textContent = SO.number(k.total_logs);
    $("kpi-today").textContent = SO.number(k.logs_today);
    $("kpi-errors").textContent = SO.number(k.logs_with_errors);
    $("kpi-files").textContent = SO.number(k.files_uploaded);
    $("kpi-files-label").textContent = k.files_uploaded === null ? "Fichiers reçus (MongoDB indisponible)" : "Fichiers reçus";
    $("kpi-success").textContent = k.auth_success_rate === null ? "— (aucun résultat connu)" : `${(k.auth_success_rate * 100).toFixed(1)} %`;

    const days = stats.series.logs_per_day;
    drawChart("trend", {
      type: "bar",
      data: {
        labels: days.map((d) => `${d.date.slice(8)}/${d.date.slice(5, 7)}`),
        datasets: [
          { label: "Succès", data: days.map((d) => d.successes), backgroundColor: "#2f74a8" },
          { label: "Échecs", data: days.map((d) => d.failures), backgroundColor: "#b24a4a" },
        ],
      },
      options: { maintainAspectRatio: false, scales: { y: { beginAtZero: true } } },
    });
    const colours = { DEBUG: "#94a3b8", INFO: "#2f74a8", WARN: "#c9821f", ERROR: "#b24a4a", CRITICAL: "#7f1d1d" };
    const levels = stats.series.by_level;
    drawChart("levels", {
      type: "doughnut",
      data: { labels: levels.map((l) => l.key), datasets: [{ data: levels.map((l) => l.count), backgroundColor: levels.map((l) => colours[l.key] || "#64748b") }] },
      options: { maintainAspectRatio: false },
    });
  }

  function showLatest(items) {
    const container = $("latest");
    if (!items.length) {
      SO.state(container, "empty", "Aucun événement sur les 30 derniers jours : importez un fichier de logs.");
      return;
    }
    const rows = items.map((e) => SO.el("tr", {},
      SO.el("td", { class: "whitespace-nowrap" }, SO.dateTime(e["@timestamp"])),
      SO.el("td", {}, e.service?.name || "—"),
      SO.el("td", {}, [e.event?.action, e.event?.outcome].filter(Boolean).join(" ") || e.message || "—",
        e.source?.ip ? ` · ${e.source.ip}` : "", e.user?.name ? ` · ${e.user.name}` : ""),
      SO.el("td", {}, SO.levelBadge(e.log?.level))));
    SO.clear(container);
    container.append(SO.el("table", { class: "data-table" },
      SO.el("thead", {}, SO.el("tr", {}, ["Horodatage", "Service", "Événement", "Niveau"].map((h) => SO.el("th", { scope: "col" }, h)))),
      SO.el("tbody", {}, rows)));
  }

  async function load() {
    const [stats, latest] = await Promise.all([SO.api("/api/v1/stats?days=30"), SO.api("/api/v1/logs?record=false")]);
    if (stats.ok) {
      showStats(stats.data);
      $("refresh-info").textContent = `Données du ${SO.dateTime(stats.data.generated_at)}` + (stats.data.warnings.length ? ` · partielles : ${stats.data.warnings.join(", ")}` : "");
    } else {
      $("refresh-info").textContent = `Indicateurs indisponibles : ${stats.error}`;
      for (const id of ["kpi-total", "kpi-today", "kpi-errors", "kpi-files", "kpi-success"]) $(id).textContent = "—";
    }
    if (latest.ok) showLatest(latest.data.items.slice(0, 10));
    else SO.state($("latest"), "error", latest.error, load);
  }

  function schedule() {
    clearInterval(timer);
    if (!paused) timer = setInterval(() => { if (!document.hidden) load(); }, 30000);
  }

  $("refresh").addEventListener("click", load);
  $("pause").addEventListener("click", () => {
    paused = !paused;
    $("pause").setAttribute("aria-pressed", String(paused));
    $("pause").textContent = paused ? "Reprendre l'actualisation" : "Suspendre l'actualisation";
    schedule();
  });
  SO.state($("latest"), "loading", "Chargement…");
  load();
  schedule();
})();
