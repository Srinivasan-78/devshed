// Poll the resources fragment so status changes (pending -> provisioning ->
// active) appear without a manual reload. Replaces the SPA's on-action refresh.
(function () {
  "use strict";
  var INTERVAL_MS = 5000;
  var lastHtml = null;

  async function poll() {
    try {
      var res = await fetch("/resources/fragment", { credentials: "same-origin" });
      if (!res.ok || res.redirected) return; // redirected = session expired -> login page
      var html = (await res.text()).trim();
      var current = document.getElementById("resources");
      if (!current) return;
      if (lastHtml === null) lastHtml = current.outerHTML.trim();
      if (html === lastHtml) return;
      if (current.contains(document.activeElement)) return;
      current.outerHTML = html;
      lastHtml = html;
      var status = document.getElementById("resources-status");
      if (status) status.textContent = "Resources list updated.";
    } catch (e) {
      // transient network error — keep the last rendered view, try again next tick
    }
  }

  setInterval(poll, INTERVAL_MS);
})();
