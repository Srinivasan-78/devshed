/* DevShed shared color-scheme & iframe sync controller */
(function () {
  "use strict";

  const STORAGE_KEY = "devshed-color-scheme";
  const ALLOWED_SCHEMES = ["light", "dark", "light dark"];

  function getMeta() {
    return document.querySelector('meta[name="color-scheme"]');
  }

  function systemPrefersDark() {
    return Boolean(window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
  }

  function isRenderedDark() {
    const meta = getMeta();
    const content = meta ? meta.content : "light dark";
    if (content === "dark") return true;
    if (content === "light") return false;
    return systemPrefersDark();
  }

  function syncToggleLabel(isDark) {
    const toggle = document.getElementById("theme-toggle");
    if (toggle) {
      toggle.setAttribute("aria-label", isDark ? "Switch to light theme" : "Switch to dark theme");
    }
  }

  function applyContent(content) {
    const meta = getMeta();
    if (meta) meta.content = content;
    const isDark = content === "dark" || (content === "light dark" && systemPrefersDark());
    document.documentElement.setAttribute("data-theme", isDark ? "dark" : "light");
    syncToggleLabel(isDark);
    const frame = document.getElementById("tool-frame");
    if (frame && frame.contentWindow) {
      frame.contentWindow.postMessage({ type: "devshed-color-scheme", content }, window.location.origin);
    }
  }

  function readStored() {
    try {
      const val = localStorage.getItem(STORAGE_KEY);
      return ALLOWED_SCHEMES.includes(val) ? val : "dark";
    } catch (e) {
      return "dark";
    }
  }

  function toggleTheme() {
    // Dark is the default, as on srinidevops.com; light is stored only as a choice.
    const next = isRenderedDark() ? "light" : "dark";
    try {
      if (next === "dark") localStorage.removeItem(STORAGE_KEY);
      else localStorage.setItem(STORAGE_KEY, next);
    } catch (e) {}
    applyContent(next);
  }

  try {
    if (window.self !== window.top) {
      document.documentElement.classList.add("in-shell");
    }
  } catch (e) {
    document.documentElement.classList.add("in-shell");
  }

  applyContent(readStored());

  document.addEventListener("DOMContentLoaded", () => {
    syncToggleLabel(isRenderedDark());
  });

  window.addEventListener("storage", (e) => {
    if (e.key === STORAGE_KEY) {
      const val = ALLOWED_SCHEMES.includes(e.newValue) ? e.newValue : "dark";
      applyContent(val);
    }
  });

  window.addEventListener("message", (e) => {
    if (e.origin !== window.location.origin) return;
    if (e.data && e.data.type === "devshed-color-scheme") {
      const content = ALLOWED_SCHEMES.includes(e.data.content) ? e.data.content : "light dark";
      applyContent(content);
    }
  });

  if (window.matchMedia) {
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    mq.addEventListener("change", () => applyContent(readStored()));
  }

  window.DevShedTheme = { applyContent, toggleTheme, readStored, isRenderedDark };
})();
