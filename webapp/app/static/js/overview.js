/* Vue SOC: KPI cards, charts and latest events. Everything shown comes from the API; text nodes only. */
"use strict";

(() => {
  const $ = (id) => document.getElementById(id);
  const charts = {};
  let timer = null;
  let paused = false;
  let pending = null;
  const searchUrl = (params) => `${document.querySelector(".soc-workspace").dataset.searchUrl}?${new URLSearchParams(params)}`;
  const seriesOptions = {
    maintainAspectRatio: false,
    animation: false,
    plugins: { legend: { labels: { color: "#c0cfdb" } } },
  };

  function drawChart(id, config) {
    if (typeof Chart === "undefined") {
      const status = $(id).nextElementSibling;
      status.textContent = "Graphique indisponible.";
      status.hidden = false;
      $(id).hidden = true;
      return;
    }
    if (charts[id]) {
      charts[id].data = config.data;
      charts[id].options = config.options;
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
    const outcomes = Object.fromEntries(stats.series.by_outcome.map(({ key, count }) => [key, count]));
    const knownOutcomes = outcomes.success + outcomes.failure;
    $("kpi-success").textContent = knownOutcomes
      ? new Intl.NumberFormat("fr-FR", { style: "percent", maximumFractionDigits: 1 }).format(outcomes.success / knownOutcomes)
      : "—";

    const days = stats.series.logs_per_day;
    const picker = $("soc-event-day");
    const selected = picker.value;
    picker.replaceChildren(new Option("Choisir une date", ""), ...days.map(({ date }) => new Option(date, date)));
    if (days.some(({ date }) => date === selected)) picker.value = selected;
    picker.disabled = !days.length;
    drawSources(stats.series.top_failing_ips, stats.window.from, stats.window.to);
    drawChart("trend", {
      type: "bar",
      data: {
        labels: days.map((d) => `${d.date.slice(8)}/${d.date.slice(5, 7)}`),
        datasets: [
          { label: "Succès", data: days.map((d) => d.successes), backgroundColor: "#8bc8dd" },
          { label: "Échecs", data: days.map((d) => d.failures), backgroundColor: "#e58b89" },
        ],
      },
      options: {
        ...seriesOptions,
        onClick: (_, points) => {
          const date = days[points[0]?.index]?.date;
          if (date) location.assign(searchUrl({ from: date, to: date }));
        },
        scales: {
          x: { ticks: { color: "#a8b8c5", maxTicksLimit: 10 }, grid: { display: false } },
          y: { beginAtZero: true, ticks: { color: "#a8b8c5", precision: 0 }, grid: { color: "#293744" } },
        },
      },
    });
    const colours = { DEBUG: "#94a3b8", INFO: "#2f74a8", WARN: "#c9821f", ERROR: "#b24a4a", CRITICAL: "#7f1d1d" };
    const levels = stats.series.by_level;
    drawChart("levels", {
      type: "doughnut",
      data: { labels: levels.map((l) => l.key), datasets: [{ data: levels.map((l) => l.count), backgroundColor: levels.map((l) => colours[l.key] || "#64748b") }] },
      options: seriesOptions,
    });
  }

  function drawSources(sources, from, to) {
    const container = $("failing-ips");
    if (!sources.length) {
      SO.state(container, "empty", "Aucune source associée aux échecs sur cette période.");
      return;
    }
    container.replaceChildren(SO.el("ul", { class: "soc-ip-list" }, sources.slice(0, 5).map(({ ip, count }) =>
      SO.el("li", {}, SO.el("a", { href: searchUrl({ ip, outcome: "failure", from, to }) }, ip),
        SO.el("span", {}, SO.number(count))))));
  }

  function showLatest(items) {
    const container = $("latest");
    if (!items.length) {
      SO.state(container, "empty", "Aucun événement sur cette période.");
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
    pending?.abort();
    const request = new AbortController();
    pending = request;
    const days = Number($("soc-days").value);
    const today = new Date();
    today.setUTCHours(0, 0, 0, 0);
    const from = new Date(today.getTime() - (days - 1) * 86400000).toISOString().slice(0, 10);
    const options = { signal: request.signal };
    const [stats, latest] = await Promise.all([
      SO.api(`/api/v1/stats?days=${days}`, options),
      SO.api(`/api/v1/logs?record=false&from=${from}`, options),
    ]);
    if (pending !== request) return;
    pending = null;
    if (stats.ok) {
      showStats(stats.data);
      $("refresh-info").textContent = `Données du ${SO.dateTime(stats.data.generated_at)}` + (stats.data.warnings.length ? ` · partielles : ${stats.data.warnings.join(", ")}` : "");
    } else {
      $("refresh-info").textContent = `Indicateurs indisponibles · ${stats.error}`;
      $("soc-event-day").disabled = true;
      for (const chart of Object.values(charts)) chart.clear();
      SO.state($("failing-ips"), "error", "Classement indisponible.", load);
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
  $("soc-days").addEventListener("change", load);
  $("soc-event-day").addEventListener("change", (event) => {
    const date = event.target.value;
    if (date) location.assign(searchUrl({ from: date, to: date }));
  });
  $("pause").addEventListener("click", () => {
    paused = !paused;
    $("pause").setAttribute("aria-pressed", String(paused));
    $("pause").textContent = paused ? "Reprendre" : "Suspendre";
    schedule();
  });
  SO.state($("latest"), "loading", "Chargement…");
  load();
  schedule();
})();
