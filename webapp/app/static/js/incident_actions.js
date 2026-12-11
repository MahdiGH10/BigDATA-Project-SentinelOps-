/* Incident page actions: acknowledge, resolve, comment. The server records who did it and when; this only sends the request.
 * SECURITY: nothing from the API is parsed as HTML (see common.js). */
"use strict";

(() => {
  const panel = document.getElementById("incident-actions");
  if (!panel) return; // read-only roles have no actions
  const base = `/api/v1/incidents/${encodeURIComponent(panel.dataset.incidentId)}`;
  const MESSAGES = { 403: "Votre rôle ne permet pas cette action.", 404: "Incident introuvable.", 409: "Quelqu’un d’autre vient de le modifier : la page va être rechargée." };

  async function send(path, body) {
    for (const button of panel.querySelectorAll("button")) button.disabled = true;
    const result = await SO.api(`${base}/${path}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    if (result.ok) return location.reload();
    SO.notify("error", MESSAGES[result.status] ? `${MESSAGES[result.status]} (${result.error})` : result.error);
    if (result.status === 409) setTimeout(() => location.reload(), 1500);
    else for (const button of panel.querySelectorAll("button")) button.disabled = false;
  }

  panel.addEventListener("click", (event) => {
    const action = event.target?.dataset?.action;
    if (action === "acknowledge") send("acknowledge", {});
    else if (action === "resolve") send("resolve", { note: document.getElementById("resolve-note").value });
    else if (action === "comment") {
      const text = document.getElementById("comment-text").value.trim();
      if (!text) return SO.notify("warning", "Écrivez un commentaire avant de l’ajouter.");
      send("comments", { text });
    }
  });
})();
