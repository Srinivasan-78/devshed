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

  document.addEventListener("submit", function (ev) {
    var form = ev.target;
    if (!form || !form.hasAttribute("data-confirm-destroy-all")) return;
    var count = form.getAttribute("data-confirm-destroy-all") || "0";
    if (!window.confirm("Queue teardown for all " + count + " active resource(s)?")) {
      ev.preventDefault();
    }
  });

  document.addEventListener("click", function (ev) {
    var btn = ev.target.closest ? ev.target.closest(".copy-ssh-btn") : null;
    if (!btn) return;
    var cmd = btn.getAttribute("data-ssh-cmd");
    if (!cmd) return;
    var announce = function () {
      var orig = btn.textContent;
      btn.textContent = "Copied!";
      var status = document.getElementById("resources-status");
      if (status) status.textContent = "Copied SSH command: " + cmd;
      setTimeout(function () {
        btn.textContent = orig;
      }, 1500);
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(cmd).then(announce).catch(function () {});
    } else {
      var ta = document.createElement("textarea");
      ta.value = cmd;
      ta.setAttribute("readonly", "");
      ta.style.position = "absolute";
      ta.style.left = "-9999px";
      document.body.appendChild(ta);
      ta.select();
      try {
        document.execCommand("copy");
        announce();
      } finally {
        document.body.removeChild(ta);
      }
    }
  });

  setInterval(poll, INTERVAL_MS);
})();
