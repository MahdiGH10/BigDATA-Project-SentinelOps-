/* Shared helpers for every page.
 * SECURITY: log content is attacker-controlled. Nothing coming from the API is ever parsed as HTML: elements are built with
 * el() and text is set with textContent only. (A test forbids innerHTML & co. in this folder.)
 */
"use strict";

const SO = (() => {
  function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (value === null || value === undefined || value === false) continue;
      if (key === "class") node.className = value;
      else if (key.startsWith("on") && typeof value === "function") node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value === true ? "" : String(value));
    }
    for (const child of children.flat()) {
      if (child === null || child === undefined || child === false) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  const clear = (node) => node.replaceChildren();

  /** fetch that never throws: {ok, status, data, error} */
  async function api(url, options) {
    try {
      const response = await fetch(url, options);
      const data = await response.json().catch(() => null);
      return { ok: response.ok, status: response.status, data, error: response.ok ? null : data?.detail || `Erreur HTTP ${response.status}` };
    } catch {
      return { ok: false, status: 0, data: null, error: "Serveur injoignable." };
    }
  }

  function notify(kind, message, { timeout = 8000 } = {}) {
    const box = el("div", { class: `notice notice-${kind}` }, el("span", {}, message));
    box.append(el("button", { type: "button", class: "font-bold", "aria-label": "Fermer", onclick: () => box.remove() }, "×"));
    document.getElementById("notices").append(box);
    if (timeout && kind !== "error") setTimeout(() => box.remove(), timeout);
    return box;
  }

  /** Loading / empty / error states inside a container; `retry` adds a button. */
  function state(container, kind, message, retry) {
    const box = el("div", { class: "state", role: kind === "error" ? "alert" : "status" });
    if (kind === "loading") box.append(el("span", { class: "spinner", "aria-hidden": "true" }));
    box.append(message);
    if (retry) box.append(" ", el("button", { type: "button", class: "btn btn-secondary", onclick: retry }, "Réessayer"));
    clear(container);
    container.append(box);
  }

  const pad = (n) => String(n).padStart(2, "0");
  function dateTime(value) {
    const d = new Date(value);
    if (Number.isNaN(d.getTime())) return value ?? "—";
    return `${pad(d.getDate())}/${pad(d.getMonth() + 1)}/${d.getFullYear()} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }
  const number = (value) => (value === null || value === undefined ? "—" : new Intl.NumberFormat("fr-FR").format(value));
  function bytes(value) {
    if (value === null || value === undefined) return "—";
    const units = ["o", "Ko", "Mo", "Go"];
    let size = value, unit = 0;
    while (size >= 1024 && unit < units.length - 1) { size /= 1024; unit += 1; }
    return `${size.toFixed(unit ? 1 : 0)} ${units[unit]}`;
  }
  const levelBadge = (level) => el("span", { class: `badge level-${/^(DEBUG|INFO|WARN|ERROR|CRITICAL)$/.test(level) ? level : "DEBUG"}` }, level || "—");
  const STATUS_LABELS = { validated: "validé", queued: "en file", processing: "traitement", indexed: "indexé", partial: "partiel", failed: "échec" };
  const statusBadge = (status) => el("span", { class: `badge status-${Object.hasOwn(STATUS_LABELS, status) ? status : "queued"}` }, STATUS_LABELS[status] || status || "—");

  // ---- layout behaviour -----------------------------------------------------------------------------------
  async function refreshHealth() {
    const indicator = document.getElementById("health-indicator");
    const { data } = await api("/health");
    if (!data?.dependencies) {
      indicator.textContent = "● ELK injoignable";
      indicator.style.color = "#fca5a5";
      return;
    }
    const states = Object.values(data.dependencies);
    indicator.textContent = `● ELK ${states.filter((s) => s === "up").length}/${states.length}`;
    indicator.style.color = { healthy: "#6ee7b7", degraded: "#fcd34d", down: "#fca5a5" }[data.status] || "#cbd5e1";
    indicator.title = Object.entries(data.dependencies).map(([name, s]) => `${name}: ${s}`).join(" · ");
  }

  document.addEventListener("DOMContentLoaded", () => {
    const toggle = document.getElementById("menu-toggle");
    toggle.addEventListener("click", () => {
      const open = document.getElementById("sidebar").classList.toggle("hidden") === false;
      toggle.setAttribute("aria-expanded", String(open));
    });
    document.getElementById("kibana-link").href = `${location.protocol}//${location.hostname}:5601`;
    refreshHealth();
    setInterval(refreshHealth, 30000);
  });

  return { el, clear, api, notify, state, dateTime, number, bytes, levelBadge, statusBadge };
})();
