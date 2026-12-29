/* Reports: choose a period, preview the figures, download the PDF, see who generated what.
 * SECURITY: every value comes from the API as data and is shown with textContent (see common.js); nothing is parsed as HTML. */
"use strict";

(() => {
  const { el, clear, api, utc, number, csrfToken } = SO;
  const $ = (id) => document.getElementById(id);
  const percent = (value) => (value === null || value === undefined ? "—" : `${(value * 100).toFixed(1).replace(".", ",")} %`);
  const TAGS = { info: ["ok", "Info"], warn: ["warn", "Attention"], alert: ["fail", "Alerte"] };

  const selection = () => {
    const kind = $("kind").value;
    return { kind, period: kind === "daily" ? $("day").value : $("month").value };
  };
  const status = (text) => { $("report-status").textContent = text; };
  const busy = (flag) => { for (const id of ["preview-button", "generate-button"]) if ($(id)) $(id).disabled = flag; };

  function showKind() {
    const daily = $("kind").value === "daily";
    $("day-box").classList.toggle("hidden", !daily);
    $("month-box").classList.toggle("hidden", daily);
    $("preview").classList.add("hidden");
    status("");
  }

  async function preview() {
    const choice = selection();
    if (!choice.period) return status("Choisissez une période.");
    busy(true);
    status("Calcul des chiffres…");
    const result = await api(`/api/v1/reports/compliance/preview?${new URLSearchParams(choice)}`);
    busy(false);
    if (!result.ok) return status(`Aperçu impossible : ${result.error}`);
    status("");
    const { figures: f, findings } = result.data;
    $("preview").classList.remove("hidden");
    $("preview-title").textContent = `Aperçu : ${f.label}${f.partial ? " (période en cours)" : ""}`;
    const cards = [["Événements", number(f.events.total)], ["Authentifications", number(f.auth.attempts)], ["Taux de réussite", percent(f.auth.success_rate)],
      ["Échecs", number(f.auth.failure)], ["Incidents", number(f.incidents.total)], ["Connexions hors pays autorisés", number(f.geo.foreign_success_total)]];
    const kpis = $("preview-kpis");
    clear(kpis);
    for (const [label, value] of cards) kpis.append(el("div", { class: "card kpi" }, el("span", {}, label), el("strong", {}, value)));
    const list = $("preview-findings");
    clear(list);
    for (const item of findings) {
      const [state, tag] = TAGS[item.level] || ["off", item.level];
      list.append(el("li", { class: "flex gap-2 items-start" }, el("span", { class: `pill pill-${state}` }, tag), el("span", {}, item.text)));
    }
  }

  async function generate(event) {
    event.preventDefault();
    const choice = selection();
    if (!choice.period) return status("Choisissez une période.");
    busy(true);
    status("Génération du PDF…");
    try {
      const response = await fetch("/api/v1/reports/compliance", { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrfToken() }, body: JSON.stringify(choice) });
      if (response.status === 401) return location.assign(`/login?next=${encodeURIComponent("/reports")}`);
      if (!response.ok) {
        const problem = await response.json().catch(() => null);
        return status(`Génération impossible : ${problem?.detail || `erreur HTTP ${response.status}`}`);
      }
      const name = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") || "")?.[1] || "rapport.pdf";
      const url = URL.createObjectURL(await response.blob());
      const link = el("a", { href: url, download: name });
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
      status(`Rapport ${response.headers.get("X-Report-Id")} téléchargé (${response.headers.get("X-Report-Pages")} pages).`);
      history();
    } catch {
      status("Génération impossible : serveur injoignable.");
    } finally {
      busy(false);
    }
  }

  async function history() {
    const result = await api("/api/v1/reports");
    const body = $("history").querySelector("tbody");
    clear(body);
    if (!result.ok) return body.append(el("tr", {}, el("td", { colspan: 7, class: "py-2 text-slate-500" }, result.error)));
    if (!result.data.items.length) return body.append(el("tr", {}, el("td", { colspan: 7, class: "py-2 text-slate-500" }, "Aucun rapport généré pour le moment.")));
    for (const r of result.data.items) {
      body.append(el("tr", { class: "border-t" }, el("td", { class: "py-1 pr-2" }, utc(r.created_at)), el("td", { class: "pr-2" }, r.kind === "daily" ? "Quotidien" : "Mensuel"),
        el("td", { class: "pr-2" }, r.partial ? `${r.label} (en cours)` : r.label), el("td", { class: "pr-2" }, `${r.by} (${r.role})`), el("td", { class: "pr-2" }, number(r.pages)),
        el("td", { class: "pr-2" }, r.report_id), el("td", { class: "text-xs text-slate-500", title: r.sha256 }, `${(r.sha256 || "").slice(0, 16)}…`)));
    }
  }

  $("kind").addEventListener("change", showKind);
  $("preview-button").addEventListener("click", preview);
  $("report-form").addEventListener("submit", generate);
  showKind();
  history();
})();
