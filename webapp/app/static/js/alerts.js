/* Alerts page: live checks of the alert pipeline, incident statistics, notification history, what is still missing.
 * SECURITY: every value comes from the API as data and is shown with textContent (see common.js); nothing is parsed as HTML. */
"use strict";

(() => {
  const { el, clear, api, utc, number } = SO;
  const $ = (id) => document.getElementById(id);
  const PILL = { ok: "OK", warn: "À surveiller", fail: "En panne", off: "Inconnu", done: "Fait", partial: "Partiel", missing: "Manquant" };
  const SEV_LABEL = { low: "Faible", medium: "Moyenne", high: "Élevée", critical: "Critique" };
  const SEV_COLOR = { low: "#3b8ea5", medium: "#e8a33d", high: "#d9534f", critical: "#8b1e3f" };
  const RULES = { "failed-logins-per-ip": "5 échecs par IP", "login-from-disallowed-country": "Pays non autorisé" };
  const BANNER = {
    ok: ["Le système d’alerte fonctionne.", "Détection, notification et livraison répondent."],
    warn: ["Le système d’alerte fonctionne, avec des points à surveiller.", "Voir les contrôles en orange."],
    fail: ["Le système d’alerte est défaillant.", "Au moins un contrôle est en panne : des incidents peuvent ne pas être signalés."],
    off: ["État inconnu.", "Aucun service d’alerte n’a donné signe de vie."],
  };
  let charts = {};

  const pill = (state) => el("span", { class: `pill pill-${state}` }, PILL[state] || state);
  const duration = (seconds) => {
    if (seconds === null || seconds === undefined) return "—";
    if (seconds < 90) return `${seconds} s`;
    if (seconds < 5400) return `${Math.round(seconds / 60)} min`;
    return `${(seconds / 3600).toFixed(1)} h`;
  };

  function banner(data) {
    const [title, text] = BANNER[data.overall] || BANNER.off;
    const box = $("banner");
    clear(box);
    box.append(el("div", { class: "flex flex-wrap items-center gap-3" }, pill(data.overall),
      el("strong", {}, title), el("span", { class: "text-sm text-slate-600" }, text),
      el("span", { class: "ml-auto text-xs text-slate-500" }, `Mis à jour ${utc(data.generated_at)} UTC`)));
  }

  function kpis(stats, health) {
    const rate = health.notifications.success_rate;
    const cards = [
      ["Incidents ouverts", number(stats.by_status.open), "à qualifier"],
      ["Pris en charge", number(stats.by_status.acknowledged), "en cours"],
      ["Résolus", number(stats.by_status.resolved), "sur 30 jours"],
      ["MTTA (médiane)", duration(stats.mtta.median_s), `${stats.mtta.count} prise(s) en charge`],
      ["MTTR (médiane)", duration(stats.mttr.median_s), `${stats.mttr.count} résolution(s)`],
      ["Notifications livrées", rate === null ? "—" : `${Math.round(rate * 100)} %`, "sur 24 h"],
    ];
    const box = $("kpis");
    clear(box);
    for (const [label, value, note] of cards) box.append(el("div", { class: "card kpi" }, el("span", {}, label), el("strong", {}, value), el("span", {}, note)));
  }

  function checks(list) {
    const box = $("checks");
    clear(box);
    for (const item of list) {
      box.append(el("div", { class: `check-card is-${item.status}`, "data-check": item.id },
        el("div", { class: "flex items-center gap-2 mb-1" }, el("strong", {}, item.label), el("span", { class: "ml-auto" }, pill(item.status))),
        el("p", { class: "text-sm text-slate-600" }, item.detail)));
    }
  }

  function todo(items) {
    const box = $("todo");
    clear(box);
    if (!items.length) return box.append(el("p", { class: "text-sm" }, "Rien à signaler : tous les contrôles sont verts et toutes les exigences sont couvertes."));
    const runtime = items.filter((i) => i.kind === "runtime"), capability = items.filter((i) => i.kind === "capability");
    const group = (title, rows, state) => {
      if (!rows.length) return;
      box.append(el("h3", { class: "text-sm font-semibold mt-2 mb-1" }, `${title} (${rows.length})`),
        el("ul", { class: "text-sm space-y-1" }, rows.map((r) => el("li", { class: "flex gap-2 items-start" }, pill(r.severity || state), el("span", {}, r.text)))));
    };
    group("À corriger maintenant", runtime, "warn");
    group("Fonctionnalités pas encore implémentées", capability, "missing");
  }

  function coverage(data) {
    $("coverage-counts").textContent = `${data.counts.done} fait(s) · ${data.counts.partial} partiel(s) · ${data.counts.missing} manquant(s) sur ${data.total}`;
    const body = $("coverage").querySelector("tbody");
    clear(body);
    for (const item of data.items) body.append(el("tr", { class: "border-t" }, el("td", { class: "py-1 pr-2" }, item.group), el("td", { class: "pr-2" }, item.requirement), el("td", { class: "pr-2" }, pill(item.status)), el("td", { class: "text-slate-600" }, item.detail)));
  }

  function notifications(items) {
    const body = $("notifications").querySelector("tbody");
    clear(body);
    if (!items.length) return body.append(el("tr", {}, el("td", { colspan: 6, class: "py-2 text-slate-500" }, "Aucune notification pour le moment.")));
    const STATE = { sent: ["ok", "Envoyée"], pending: ["warn", "En attente"], failed: ["fail", "Abandonnée"], suppressed: ["off", "Silence (refroidissement)"], sending: ["warn", "Envoi en cours"] };
    for (const n of items) {
      const [state, label] = STATE[n.status] || ["off", n.status];
      const subject = n.test ? "Notification de test" : `${RULES[n.rule] || n.rule} · ${n.source_ip || "?"}`;
      const link = n.incident_id ? el("a", { class: "underline", href: `/incidents/${encodeURIComponent(n.incident_id)}` }, subject) : subject;
      body.append(el("tr", { class: "border-t" }, el("td", { class: "py-1 pr-2" }, utc(n.created_at)), el("td", { class: "pr-2" }, n.channel === "email" ? "E-mail" : "Webhook"),
        el("td", { class: "pr-2" }, link), el("td", { class: "pr-2" }, el("span", { class: `pill pill-${state}` }, label)), el("td", { class: "pr-2" }, String(n.attempts)),
        el("td", { class: "text-slate-600", title: n.attempt_log.map((a) => `${utc(a.at)} UTC : ${a.ok ? "envoyée" : a.error}`).join("\n") },
          n.last_error || (n.next_attempt_at ? `Prochain essai ${utc(n.next_attempt_at)} UTC` : "—"))));
    }
  }

  function draw(id, config) {
    charts[id]?.destroy();
    if (typeof Chart === "undefined") return;
    config.options = { ...config.options, animation: false }; // redrawn every 30 s: no replayed animation
    charts[id] = new Chart($(id), config);
  }

  function chartsFrom(stats) {
    const labels = stats.per_day.map((d) => d.date.slice(5));
    draw("chart-days", { type: "bar", data: { labels, datasets: Object.keys(SEV_LABEL).map((s) => ({ label: SEV_LABEL[s], backgroundColor: SEV_COLOR[s], data: stats.per_day.map((d) => d[s]) })) },
      options: { maintainAspectRatio: false, scales: { x: { stacked: true }, y: { stacked: true, beginAtZero: true, ticks: { precision: 0 } } } } });
    draw("chart-rules", { type: "bar", data: { labels: stats.top_rules.map((r) => RULES[r.rule] || r.rule), datasets: [{ label: "Incidents", backgroundColor: "#1d5c73", data: stats.top_rules.map((r) => r.count) }] },
      options: { indexAxis: "y", maintainAspectRatio: false, plugins: { legend: { display: false } }, scales: { x: { beginAtZero: true, ticks: { precision: 0 } } } } });
  }

  function testButtons(health) {
    const box = $("test-buttons");
    if (!$("test-hint")) return; // only roles allowed to send a test see the buttons
    for (const node of box.querySelectorAll("button")) node.remove();
    const active = health.checks.find((c) => c.id === "channels")?.active || [];
    for (const channel of ["email", "webhook"]) {
      box.append(el("button", { type: "button", class: "btn btn-secondary", disabled: !active.includes(channel), title: active.includes(channel) ? "" : "Canal non configuré",
        onclick: () => sendTest(channel) }, channel === "email" ? "Tester l’e-mail" : "Tester le webhook"));
    }
  }

  async function sendTest(channel) {
    const out = $("test-result");
    out.textContent = "Envoi du test…";
    const started = await api("/api/v1/alerts/notifications/test", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ channel }) });
    if (!started.ok) return void (out.textContent = `Test impossible : ${started.error}`);
    for (let attempt = 0; attempt < 15; attempt += 1) {
      await new Promise((resolve) => setTimeout(resolve, 2000));
      const result = await api(`/api/v1/alerts/notifications/${encodeURIComponent(started.data.id)}`);
      const status = result.data?.status;
      if (status === "sent") return void (out.textContent = `Test réussi : la notification (${channel}) est bien partie.`, refresh());
      if (status === "failed") return void (out.textContent = `Test échoué : ${result.data.last_error || "erreur inconnue"}`, refresh());
    }
    out.textContent = "Le test est toujours en attente : le service de notification ne répond pas.";
  }

  async function refresh() {
    const [health, stats, recent] = await Promise.all([api("/api/v1/alerts/health"), api("/api/v1/alerts/stats?days=30"), api("/api/v1/alerts/notifications?limit=15")]);
    if (!health.ok) return SO.state($("banner"), "error", health.error || "Impossible de lire l’état des alertes.", refresh);
    banner(health.data);
    checks(health.data.checks);
    todo(health.data.todo);
    coverage(health.data.coverage);
    testButtons(health.data);
    if (stats.ok) { kpis(stats.data, health.data); chartsFrom(stats.data); }
    if (recent.ok) notifications(recent.data.items);
  }

  refresh();
  setInterval(() => { if (!document.hidden) refresh(); }, 30000);
})();
