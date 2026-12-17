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

  /* Accessible bottom-right toast stack */
  const TOAST_KINDS = ["info", "ok", "error"];
  const MAX_TOASTS = 5;
  let toastStack = null;

  function ensureToastStack() {
    if (toastStack && toastStack.isConnected) return toastStack;
    toastStack = document.getElementById("ds-toast-stack");
    if (!toastStack) {
      toastStack = document.createElement("div");
      toastStack.id = "ds-toast-stack";
      toastStack.className = "ds-toast-stack";
      toastStack.setAttribute("role", "status");
      toastStack.setAttribute("aria-live", "polite");
      toastStack.setAttribute("aria-relevant", "additions text");
      if (document.body) {
        document.body.appendChild(toastStack);
      } else {
        document.addEventListener("DOMContentLoaded", () => {
          if (toastStack && !toastStack.isConnected && document.body) {
            document.body.appendChild(toastStack);
          }
        }, { once: true });
      }
    }
    return toastStack;
  }

  function dismissToast(el) {
    if (!el || !el.isConnected || el.dataset.leaving === "1") return;
    el.dataset.leaving = "1";
    const reduced = Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
    if (reduced) {
      el.remove();
      return;
    }
    el.classList.add("is-leaving");
    window.setTimeout(() => {
      if (el.isConnected) el.remove();
    }, 170);
  }

  function showToast(message, kind, duration) {
    if (!message) return null;
    const safeKind = TOAST_KINDS.includes(kind) ? kind : "info";
    const ttl = typeof duration === "number" && duration > 0 ? duration : (safeKind === "error" ? 5000 : 3500);
    const stack = ensureToastStack();

    while (stack.children.length >= MAX_TOASTS) {
      stack.firstElementChild.remove();
    }

    const toast = document.createElement("div");
    toast.className = "ds-toast ds-toast-" + safeKind;

    const msg = document.createElement("span");
    msg.className = "ds-toast-msg";
    msg.textContent = String(message);

    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "ds-toast-close";
    closeBtn.setAttribute("aria-label", "Dismiss notification");
    closeBtn.textContent = "×";

    let timerId = 0;
    const close = () => {
      if (timerId) window.clearTimeout(timerId);
      dismissToast(toast);
    };
    closeBtn.addEventListener("click", close);

    toast.append(msg, closeBtn);
    stack.appendChild(toast);
    timerId = window.setTimeout(close, ttl);
    return toast;
  }

  window.DevShedToast = { show: showToast };

  /* Cross-tool BroadcastChannel handoff helper */
  const HANDOFF_CHANNEL = "devshed-handoff";
  function openToolHandoff(tool, extra) {
    if (!tool || typeof BroadcastChannel !== "function") return false;
    try {
      const ch = new BroadcastChannel(HANDOFF_CHANNEL);
      ch.postMessage(Object.assign({}, extra || {}, { type: "devshed-open-tool", tool: String(tool) }));
      ch.close();
      return true;
    } catch (e) {
      return false;
    }
  }

  window.DevShedHandoff = { channelName: HANDOFF_CHANNEL, openTool: openToolHandoff };
})();
