/* ML monitoring: verdict, health checks, accuracy against the rules, drift, anomalies and their drill-down.
 * SECURITY: every value comes from the API as data and is shown with textContent (see common.js); nothing is parsed as HTML. */
"use strict";

(() => {
  const { el, clear, api, utc, number } = SO;
  const FEATURE = { total_logins: "Connexions", failed_logins: "Échecs", failure_ratio: "Taux d’échec", distinct_users: "Comptes distincts" };
  const $ = (id) => document.getElementById(id);
  const PILL = { ok: "OK", warn: "À surveiller", fail: "Bloquant", off: "Non évaluable", done: "Fait", partial: "Partiel", missing: "Manquant" };
  const VERDICT = { healthy: ["ok", "Sain"], watch: ["warn", "À surveiller"], not_ready: ["fail", "Pas prêt"], down: ["fail", "Arrêté"] };
  let charts = {}, current = null;

  const pill = (state, text) => el("span", { class: `pill pill-${state}` }, text || PILL[state] || state);
  const pct = (value) => (value === null || value === undefined ? "—" : `${Math.round(value * 100)} %`);
  const fixed = (value, digits = 2) => (value === null || value === undefined ? "—" : Number(value).toFixed(digits).replace(".", ","));

  function verdict(data) {
    const [state, label] = VERDICT[data.verdict.status] || ["off", data.verdict.status];
    const box = $("verdict");
    clear(box);
    box.append(el("div", { class: "flex flex-wrap items-center gap-3" }, pill(state, label), el("strong", {}, data.verdict.headline),
      el("span", { class: "pill pill-off" }, "Mode observation : aucune alerte créée"), el("span", { class: "ml-auto text-xs text-slate-500" }, `Mis à jour ${utc(data.generated_at)} UTC`)),
      el("p", { class: "text-sm text-slate-600 mt-2" }, data.verdict.text));
  }

  function kpis(data) {
    const k = data.kpis, a = data.agreement;
    const cards = [
      ["Fenêtres notées", number(k.windows), `${number(k.ips)} IP`], ["Signalées par le modèle", number(k.flagged), k.flag_per_1000 === null ? "—" : `${fixed(k.flag_per_1000, 1)} ‰`],
      ["Incidents de la règle", number(k.rule_incidents), "5 échecs par IP"], ["Rappel vs règle", pct(a.recall), "incidents retrouvés"],
      ["Précision vs règle", pct(a.precision), "signalements confirmés"], ["Score médian", fixed(k.score_median, 3), `seuil ${fixed(data.model?.threshold, 3)}`],
    ];
    const box = $("kpis");
    clear(box);
    for (const [label, value, note] of cards) box.append(el("div", { class: "card kpi" }, el("span", {}, label), el("strong", {}, value), el("span", {}, note)));
  }

  function checks(list) {
    const box = $("checks");
    clear(box);
    for (const item of list) box.append(el("div", { class: `check-card is-${item.status}`, "data-check": item.id },
      el("div", { class: "flex items-center gap-2 mb-1" }, el("strong", {}, item.label), el("span", { class: "ml-auto" }, pill(item.status))), el("p", { class: "text-sm text-slate-600" }, item.detail)));
  }

  function draw(id, config) {
    charts[id]?.destroy();
    config.options = { ...config.options, animation: false }; // redrawn every 30 s: no replayed animation
    if (typeof Chart !== "undefined") charts[id] = new Chart($(id), config);
  }

  const thresholdLine = { id: "thresholdLine", afterDatasetsDraw(chart, _args, options) {
    if (options.position === undefined || options.position === null) return;
    const { ctx, chartArea, scales } = chart, x = scales.x.getPixelForValue(options.position);
    ctx.save(); ctx.strokeStyle = "#dc2626"; ctx.lineWidth = 2; ctx.beginPath(); ctx.moveTo(x, chartArea.top); ctx.lineTo(x, chartArea.bottom); ctx.stroke(); ctx.restore();
  } };

  function timelineChart(rows, threshold) {
    const labels = rows.map((r) => utc(r.start).slice(0, 16));
    // Signals get their own axis: a handful of flags must not vanish under hundreds of scored windows.
    draw("chart-timeline", { data: { labels, datasets: [
      { type: "bar", label: "Signalées par le modèle", data: rows.map((r) => r.flagged), backgroundColor: "#e8a33d", yAxisID: "y" },
      { type: "bar", label: "Incidents de la règle", data: rows.map((r) => r.rule_incidents), backgroundColor: "#8b1e3f", yAxisID: "y" },
      { type: "line", label: "Fenêtres notées (axe de droite)", data: rows.map((r) => r.windows), borderColor: "#9bb8c3", borderWidth: 1, pointRadius: 0, yAxisID: "y2" },
    ] }, options: { maintainAspectRatio: false, interaction: { mode: "index", intersect: false },
      scales: { y: { beginAtZero: true, suggestedMax: 4, ticks: { precision: 0 }, title: { display: true, text: "Signalements" } },
        y2: { position: "right", beginAtZero: true, grid: { drawOnChartArea: false }, title: { display: true, text: "Fenêtres" } }, x: { ticks: { maxTicksLimit: 12 } } } } });
    draw("chart-score", { data: { labels, datasets: [
      { type: "line", label: "Score le plus bas de l’intervalle", data: rows.map((r) => r.min_score), borderColor: "#1d5c73", borderWidth: 1.5, pointRadius: 0, spanGaps: true },
      { type: "line", label: "Seuil de signalement", data: rows.map(() => threshold), borderColor: "#dc2626", borderDash: [5, 4], borderWidth: 1.5, pointRadius: 0 },
    ] }, options: { maintainAspectRatio: false, interaction: { mode: "index", intersect: false }, scales: { x: { ticks: { maxTicksLimit: 12 } } } } });
  }

  function histogramChart(hist) {
    if (!hist.bins.length) return draw("chart-hist", { type: "bar", data: { labels: [], datasets: [] } });
    const labels = hist.bins.map((b) => fixed((b.lo + b.hi) / 2, 2));
    let position = null;
    if (hist.threshold !== null) {
      const first = hist.bins[0].lo, width = hist.bins[0].hi - hist.bins[0].lo;
      position = (hist.threshold - first) / width - 0.5;
    }
    draw("chart-hist", { type: "bar", plugins: [thresholdLine], data: { labels, datasets: [{ label: "Fenêtres", data: hist.bins.map((b) => b.count), backgroundColor: "#1d5c73" }] },
      options: { maintainAspectRatio: false, plugins: { legend: { display: false }, thresholdLine: { position } }, scales: { y: { type: "logarithmic", ticks: { precision: 0 }, title: { display: true, text: "Fenêtres (échelle log)" } } } } });
  }

  function driftChart(rows) {
    draw("chart-drift", { type: "bar", data: { labels: rows.map((r) => r.label), datasets: [{ label: "Écart (écarts-types)", data: rows.map((r) => r.shift ?? 0),
      backgroundColor: rows.map((r) => ({ ok: "#059669", warn: "#d97706", fail: "#dc2626", off: "#94a3b8" })[r.status]) }] },
      options: { indexAxis: "y", maintainAspectRatio: false, plugins: { legend: { display: false }, tooltip: { callbacks: { afterLabel: (c) => rows[c.dataIndex].status === "off" ? "Pas assez de données" : `Moyenne ${rows[c.dataIndex].current_mean} (entraînement ${rows[c.dataIndex].baseline_mean})` } } }, scales: { x: { beginAtZero: true, suggestedMax: 1.2 } } } });
  }

  function agreement(a) {
    const box = $("agreement");
    clear(box);
    const cell = (value, label, state) => el("td", { class: "p-2 text-center" }, el("div", { class: `pill pill-${state}`, style: "font-size:1rem" }, number(value)), el("div", { class: "text-xs text-slate-500 mt-1" }, label));
    const parts = [el("table", { class: "w-full", "aria-label": "Matrice d’accord" }, el("thead", {}, el("tr", {}, el("th", {}), el("th", { class: "text-xs" }, "Règle : incident"), el("th", { class: "text-xs" }, "Règle : rien"))),
      el("tbody", {}, el("tr", {}, el("th", { class: "text-xs text-left" }, "Modèle : signalé"), cell(a.tp, "d’accord", "ok"), cell(a.fp, "modèle seul", "warn")),
        el("tr", {}, el("th", { class: "text-xs text-left" }, "Modèle : rien"), cell(a.fn, "raté par le modèle", a.fn ? "fail" : "ok"), cell(a.tn, "d’accord", "off")))),
      el("p", { class: "text-sm mt-2" }, `Rappel ${pct(a.recall)} · précision ${pct(a.precision)}`),
      a.unscored_rule_incidents ? el("p", { class: "text-sm text-slate-600" }, `${a.unscored_rule_incidents} incident(s) de règle sans fenêtre notée (le scoreur ne les a pas vus).`) : null,
      el("p", { class: "text-xs text-slate-500 mt-1" }, a.note)];
    box.append(...parts.filter(Boolean)); // native append would print "null" for an absent part
  }

  function benchmark(b) {
    const box = $("benchmark");
    clear(box);
    if (!b) return box.append(el("p", { class: "text-sm text-slate-500" }, "Aucun résultat hors ligne publié."));
    const row = (label, r) => el("tr", { class: "border-t" }, el("th", { class: "text-left py-1 pr-2" }, label), el("td", { class: "pr-2" }, `${r.caught}/${r.incidents}`),
      el("td", { class: "pr-2" }, fixed(r.false_alerts_per_1000_windows, 2)), el("td", {}, r.median_delay_s === null ? "—" : `${fixed(r.median_delay_s, 0)} s`));
    box.append(el("table", { class: "w-full text-sm" }, el("thead", {}, el("tr", { class: "text-left text-xs" }, el("th", {}, ""), el("th", {}, "Incidents détectés"), el("th", {}, "Fausses alertes / 1000"), el("th", {}, "Délai médian"))),
      el("tbody", {}, row("Règle des 5 échecs", b.rule), row("Isolation Forest", b.model))),
      el("p", { class: "text-xs text-slate-500 mt-2" }, `${b.scenario}. ${number(b.test_windows)} fenêtres de test. Mesuré à la construction de l’image, sur données synthétiques : ce n’est pas une garantie sur du trafic réel.`));
  }

  function top(rows) {
    const body = $("top").querySelector("tbody");
    clear(body);
    if (!rows.length) return body.append(el("tr", {}, el("td", { colspan: 8, class: "py-2 text-slate-500" }, "Aucune fenêtre notée sur la période.")));
    for (const r of rows) {
      body.append(el("tr", { class: "border-t cursor-pointer hover:bg-slate-50", tabindex: 0, role: "button", "aria-label": `Détail de ${r.ip}`,
        onclick: () => openDetail(r.ip, r.window_start), onkeydown: (e) => { if (e.key === "Enter") openDetail(r.ip, r.window_start); } },
        el("td", { class: "py-1 pr-2" }, utc(r.window_start)), el("td", { class: "pr-2" }, r.ip), el("td", { class: "pr-2" }, fixed(r.score, 3)),
        el("td", { class: "pr-2" }, r.flagged ? pill("warn", "Oui") : pill("off", "Non")), el("td", { class: "pr-2" }, r.rule_incident ? pill("ok", "Oui") : "—"),
        el("td", { class: "pr-2" }, number(r.features.total_logins)), el("td", { class: "pr-2" }, number(r.features.failed_logins)), el("td", {}, number(r.features.distinct_users))));
    }
  }

  async function openDetail(ip, start) {
    const panel = $("detail"), body = $("detail-body");
    panel.classList.remove("hidden");
    SO.state(body, "loading", "Chargement du détail…");
    panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
    const result = await api(`/api/v1/ml/window?${new URLSearchParams({ ip, start })}`);
    if (!result.ok) return SO.state(body, "error", result.error);
    const d = result.data;
    clear(body);
    const devs = Object.entries(d.deviations).map(([name, v]) => el("li", {}, `${FEATURE[name] || name} : ${fixed(v.value, 2)} (normale ${fixed(v.baseline_mean, 2)}, écart ${fixed(v.z, 1)} σ)`));
    body.append(el("div", { class: "grid gap-3 lg:grid-cols-2" },
      el("div", {}, el("p", { class: "text-sm" }, `${d.ip} · ${utc(d.window_start)} → ${utc(d.window_end)} UTC`), el("p", { class: "text-sm" }, `Score ${fixed(d.score, 3)} · seuil ${fixed(d.threshold, 3)} · `, d.flagged ? pill("warn", "Signalé") : pill("off", "Non signalé")),
        d.rule_incident ? el("p", { class: "text-sm" }, "Incident de règle : ", el("a", { class: "underline", href: `/incidents/${encodeURIComponent(d.rule_incident)}` }, "ouvrir")) : el("p", { class: "text-sm text-slate-500" }, "Aucun incident de règle sur cette fenêtre."),
        el("h3", { class: "text-sm font-semibold mt-2" }, "Écart des variables à la normale"), el("ul", { class: "text-sm list-disc pl-5" }, devs),
        el("h3", { class: "text-sm font-semibold mt-2" }, "Causes probables"), el("ul", { class: "text-sm list-disc pl-5" }, d.causes.map((c) => el("li", {}, c))),
        el("p", { class: "text-xs text-slate-500" }, "Pistes déduites des quatre variables du modèle, pas un diagnostic."), el("p", { class: "mt-2" }, el("a", { class: "underline", href: d.search }, "Ouvrir ces logs dans l’explorateur"))),
      el("div", {}, el("h3", { class: "text-sm font-semibold" }, "Contexte : fenêtres voisines de cette IP"), el("div", { style: "height:160px" }, el("canvas", { id: "chart-context", "aria-label": "Scores des fenêtres voisines" })),
        el("h3", { class: "text-sm font-semibold mt-2" }, "Logs de la fenêtre"), el("div", { id: "detail-logs", class: "text-sm" }))));
    draw("chart-context", { type: "line", data: { labels: d.context.map((c) => utc(c.window_start).slice(11, 16)), datasets: [{ label: "Score", data: d.context.map((c) => c.score), borderColor: "#1d5c73",
      pointBackgroundColor: d.context.map((c) => (c.current ? "#dc2626" : "#1d5c73")), pointRadius: d.context.map((c) => (c.current ? 6 : 3)) }] }, options: { maintainAspectRatio: false, plugins: { legend: { display: false } } } });
    const logs = await api(`/api/v1/logs?${new URLSearchParams({ ip: d.ip, from: d.window_start, to: d.window_end, record: "false", sort: "timestamp" })}`);
    const box = $("detail-logs");
    if (!logs.ok) return box.append(logs.status === 403 ? "Votre rôle ne permet pas de lire les logs." : `Logs indisponibles : ${logs.error}`);
    if (!logs.data.items.length) return box.append("Aucun log indexé pour cette fenêtre.");
    box.append(...[el("ul", { class: "space-y-1" }, logs.data.items.slice(0, 10).map((e) => el("li", { class: "truncate", title: e.message }, `${utc(e["@timestamp"])} · ${e.event?.outcome || "?"} · ${e.user?.name || "—"} · ${e.message || ""}`))),
      logs.data.total > 10 ? el("p", { class: "text-xs text-slate-500" }, `${number(logs.data.total)} logs au total.`) : null].filter(Boolean));
  }

  function coverage(c) {
    $("coverage-counts").textContent = `${c.counts.done} fait(s) · ${c.counts.partial} partiel(s) · ${c.counts.missing} manquant(s) sur ${c.total}`;
    const body = $("coverage").querySelector("tbody");
    clear(body);
    for (const i of c.items) body.append(el("tr", { class: "border-t" }, el("td", { class: "py-1 pr-2" }, i.requirement), el("td", { class: "pr-2" }, pill(i.status)), el("td", { class: "text-slate-600" }, i.detail)));
  }

  async function refresh() {
    const result = await api(`/api/v1/ml/overview?hours=${$("range").value}`);
    if (!result.ok) return SO.state($("verdict"), "error", result.error || "Impossible de lire l’état du modèle.", refresh);
    current = result.data;
    verdict(current); kpis(current); checks(current.checks); timelineChart(current.timeline, current.model?.threshold ?? null); histogramChart(current.histogram); driftChart(current.drift);
    agreement(current.agreement); benchmark(current.benchmark); top(current.top); coverage(current.coverage);
  }

  $("range").addEventListener("change", refresh);
  $("detail-close").addEventListener("click", () => $("detail").classList.add("hidden"));
  refresh();
  setInterval(() => { if (!document.hidden) refresh(); }, 30000);
})();
