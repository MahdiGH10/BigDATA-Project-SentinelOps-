"use strict";

(async () => {
  const frame = document.getElementById("kibana-dashboard");
  const status = document.getElementById("kibana-status");
  const dashboardUrl = new URL(frame.dataset.src);

  try {
    // A cross-origin probe distinguishes an unreachable port from an iframe load event.
    await fetch(new URL("/api/status", dashboardUrl), {
      mode: "no-cors",
      cache: "no-store",
      signal: AbortSignal.timeout(5000),
    });
  } catch {
    status.textContent = "Ce navigateur ne parvient pas à charger le tableau de bord. Vérifiez la connexion puis actualisez.";
    return;
  }

  frame.addEventListener("load", () => {
    status.hidden = true;
  }, { once: true });
  frame.hidden = false;
  frame.src = dashboardUrl.href;
})();
