/* ==========================================================================
   Studio Task Manager — Frontend UI Plugin Loader (window.TaskManagerUI)
   Fetches /ui/manifest, mounts dynamic plugin nav + mode switcher + slots,
   and loads plugin-registered CSS/JS overlays cleanly.
   ========================================================================== */
(function () {
  "use strict";

  const MODE_KEY = "stm_ui_mode";
  const target =
    (document.documentElement && document.documentElement.dataset.uiTarget) ||
    inferTarget(window.location.pathname);

  function inferTarget(path) {
    if (path.startsWith("/dashboard")) return "dashboard";
    if (path.startsWith("/plugins") || path.startsWith("/ui/plugins")) return "plugins";
    if (path.startsWith("/jobs") || path.startsWith("/ui/jobs")) return "jobs";
    if (path.startsWith("/ui")) return "ui";
    if (path.includes("qc-studio")) return "qc_studio";
    return "app";
  }

  function escapeHtml(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function getMode() {
    return localStorage.getItem(MODE_KEY) || "artist";
  }

  function setMode(mode) {
    localStorage.setItem(MODE_KEY, mode);
    document.documentElement.setAttribute("data-ui-mode", mode);
    window.dispatchEvent(new CustomEvent("stm:mode-change", { detail: { mode } }));
  }

  function ensureToastHost() {
    let host = document.getElementById("stm-toast-host");
    if (!host) {
      host = document.createElement("div");
      host.id = "stm-toast-host";
      host.className = "stm-toast-host";
      document.body.appendChild(host);
    }
    return host;
  }

  function toast(message, level = "info", durationMs = 3500) {
    const host = ensureToastHost();
    const el = document.createElement("div");
    el.className = `stm-toast stm-toast-${level}`;
    el.textContent = String(message);
    host.appendChild(el);
    setTimeout(() => {
      el.classList.add("stm-toast-hide");
      setTimeout(() => el.remove(), 220);
    }, durationMs);
  }

  function modeAllowed(modes, currentMode) {
    if (!modes || !modes.length) return true;
    return modes.includes(currentMode);
  }

  function renderNav(manifest, currentMode) {
    let bar = document.getElementById("stm-plugin-nav");
    if (!bar) {
      bar = document.createElement("nav");
      bar.id = "stm-plugin-nav";
      bar.className = "stm-plugin-nav";
      const mountPoint = document.getElementById("ui-shell-nav");
      if (mountPoint) {
        mountPoint.replaceWith(bar);
      } else {
        document.body.insertBefore(bar, document.body.firstChild);
      }
    }

    const items = (manifest.nav || []).filter((n) => modeAllowed(n.modes, currentMode));
    const linksHtml = items
      .map((item) => {
        const active = item.target === target ? " active" : "";
        const ext = item.external ? ' target="_blank" rel="noopener"' : "";
        const badge = item.badge ? `<span class="stm-nav-badge">${escapeHtml(item.badge)}</span>` : "";
        return `<a class="stm-nav-link${active}" href="${escapeHtml(item.href)}"${ext}>${escapeHtml(item.label)}${badge}</a>`;
      })
      .join("");

    const modes = manifest.modes || [];
    const modeOptions = modes
      .map(
        (m) =>
          `<option value="${escapeHtml(m.id)}"${m.id === currentMode ? " selected" : ""}>${escapeHtml(m.label)} Mode</option>`
      )
      .join("");

    bar.innerHTML = `
      <div class="stm-nav-brand">Studio Task Manager</div>
      <div class="stm-nav-links">${linksHtml}</div>
      <div class="stm-nav-spacer"></div>
      <div class="stm-nav-slot" data-ui-slot="header.right"></div>
      <select id="stm-mode-select" class="stm-mode-select" title="Switch UI Mode (Artist / Develop / Debug)">
        ${modeOptions}
      </select>
    `;

    const sel = bar.querySelector("#stm-mode-select");
    if (sel) {
      sel.addEventListener("change", (e) => {
        setMode(e.target.value);
        renderNav(manifest, e.target.value);
        renderSlots(manifest, e.target.value);
        toast(`Switched to ${e.target.value} mode`, "info", 2000);
      });
    }
  }

  function renderSlots(manifest, currentMode) {
    const slots = (manifest.slots || []).filter((s) => modeAllowed(s.modes, currentMode));
    const grouped = {};
    for (const s of slots) {
      if (!grouped[s.slot]) grouped[s.slot] = [];
      grouped[s.slot].push(s);
    }
    document.querySelectorAll("[data-ui-slot]").forEach((container) => {
      const slotName = container.getAttribute("data-ui-slot");
      const entries = grouped[slotName] || [];
      container.innerHTML = entries.map((e) => e.html || "").join("");
    });
  }

  function loadAssets(manifest, currentMode) {
    const assets = (manifest.assets || []).filter((a) => modeAllowed(a.modes, currentMode));
    for (const a of assets) {
      if (a.kind === "css") {
        if (!document.querySelector(`link[data-ui-asset="${a.id}"]`)) {
          const link = document.createElement("link");
          link.rel = "stylesheet";
          link.href = a.url;
          link.setAttribute("data-ui-asset", a.id);
          document.head.appendChild(link);
        }
      } else if (a.kind === "js") {
        if (!document.querySelector(`script[data-ui-asset="${a.id}"]`)) {
          const script = document.createElement("script");
          script.src = a.url;
          script.defer = true;
          script.setAttribute("data-ui-asset", a.id);
          document.body.appendChild(script);
        }
      }
    }
  }

  async function boot() {
    const currentMode = getMode();
    document.documentElement.setAttribute("data-ui-mode", currentMode);
    try {
      const res = await fetch(`/ui/manifest?target=${encodeURIComponent(target)}`, {
        headers: { Accept: "application/json" },
      });
      if (!res.ok) return;
      const manifest = await res.json();
      window.TaskManagerUI.manifest = manifest;
      loadAssets(manifest, currentMode);
      renderNav(manifest, currentMode);
      renderSlots(manifest, currentMode);
      window.dispatchEvent(new CustomEvent("stm:ui-ready", { detail: { manifest, target, mode: currentMode } }));
    } catch (_err) {
      // Fail silently when feature.ui_shell is disabled
    }
  }

  window.TaskManagerUI = {
    target,
    manifest: null,
    getMode,
    setMode,
    toast,
    escapeHtml,
    reload: boot,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
