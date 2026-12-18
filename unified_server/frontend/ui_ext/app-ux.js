/* ==========================================================================
   feature.app_ux_plugin — Non-invasive UX overlay for /app
   Injects search, status filter pills, and clear-filter controls into /app
   without modifying core app.js.
   ========================================================================== */
(function () {
  "use strict";

  const STATUSES = ["all", "pending", "running", "done", "failed", "cancelled"];
  let activeStatus = "all";
  let searchText = "";

  function applyFilters() {
    const tbody = document.getElementById("job-tbody");
    if (!tbody) return;
    const q = searchText.trim().toLowerCase();
    let visible = 0;

    tbody.querySelectorAll("tr").forEach((tr) => {
      if (tr.querySelector(".empty-state")) return;
      const text = (tr.textContent || "").toLowerCase();
      const badgeEl = tr.querySelector(".badge");
      const status = badgeEl ? badgeEl.textContent.trim().toLowerCase() : "";
      const matchStatus = activeStatus === "all" || status === activeStatus;
      const matchQuery = !q || text.includes(q);
      const show = matchStatus && matchQuery;
      tr.style.display = show ? "" : "none";
      if (show) visible += 1;
    });

    const summary = document.getElementById("stm-filter-summary");
    if (summary) {
      summary.textContent = q || activeStatus !== "all" ? `Showing ${visible} matching` : "";
    }
  }

  function mountFilterBar() {
    const board = document.querySelector(".job-board");
    const refreshBar = board && board.querySelector(".refresh-bar");
    if (!board || !refreshBar || document.getElementById("stm-app-filter-bar")) return;

    const bar = document.createElement("div");
    bar.id = "stm-app-filter-bar";
    bar.className = "stm-app-filter-bar";

    const pills = STATUSES.map(
      (s) =>
        `<button type="button" class="stm-filter-pill${s === "all" ? " active" : ""}" data-status="${s}">${s === "all" ? "All" : s}</button>`
    ).join("");

    bar.innerHTML = `
      <input type="search" id="stm-app-search" class="stm-app-search" placeholder="Filter jobs by title, shot, kind, or ID..." />
      ${pills}
      <button type="button" id="stm-clear-filters" class="stm-btn">Clear</button>
      <span id="stm-filter-summary" class="stm-muted" style="font-size:12px;"></span>
    `;

    board.insertBefore(bar, refreshBar);

    const searchInput = bar.querySelector("#stm-app-search");
    searchInput.addEventListener("input", (e) => {
      searchText = e.target.value;
      applyFilters();
    });

    bar.querySelectorAll(".stm-filter-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        activeStatus = btn.getAttribute("data-status") || "all";
        bar.querySelectorAll(".stm-filter-pill").forEach((b) => b.classList.toggle("active", b === btn));
        applyFilters();
      });
    });

    bar.querySelector("#stm-clear-filters").addEventListener("click", () => {
      activeStatus = "all";
      searchText = "";
      searchInput.value = "";
      bar.querySelectorAll(".stm-filter-pill").forEach((b) => b.classList.toggle("active", b.getAttribute("data-status") === "all"));
      applyFilters();
    });

    // Re-apply filters automatically whenever app.js refreshes #job-tbody
    const tbody = document.getElementById("job-tbody");
    if (tbody) {
      const obs = new MutationObserver(() => applyFilters());
      obs.observe(tbody, { childList: true });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", mountFilterBar);
  } else {
    mountFilterBar();
  }
})();
