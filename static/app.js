(() => {
  "use strict";

  // ------------------------------------------------------------------
  // Shared helpers (used by both the Live and History views)
  // ------------------------------------------------------------------

  const STATUS_COLORS = {
    "2xx": "#57d38c",
    "3xx": "#4fd6ff",
    "4xx": "#f2c14e",
    "5xx": "#ff6b6b",
    other: "#8b93a5",
    pending: "#454b58",
  };

  const STATUS_KEYS = ["2xx", "3xx", "4xx", "5xx", "other", "pending"];

  const STATUS_CLASS = {
    "2xx": "status-2xx",
    "3xx": "status-3xx",
    "4xx": "status-4xx",
    "5xx": "status-5xx",
  };

  function statusClass(code) {
    const n = Number(code);
    if (!Number.isFinite(n)) return "";
    if (n < 300) return STATUS_CLASS["2xx"];
    if (n < 400) return STATUS_CLASS["3xx"];
    if (n < 500) return STATUS_CLASS["4xx"];
    return STATUS_CLASS["5xx"];
  }

  function cell(text, className) {
    const td = document.createElement("td");
    if (className) td.className = className;
    td.textContent = text === null || text === undefined ? "" : String(text);
    return td;
  }

  function renderEntryRow(entry) {
    const tr = document.createElement("tr");
    const time = new Date(entry.time);
    tr.appendChild(
      cell(
        time.toLocaleTimeString([], { hour12: false }) +
          "." +
          String(time.getMilliseconds()).padStart(3, "0"),
        "dim",
      ),
    );
    tr.appendChild(
      cell(entry.status_code ?? "", statusClass(entry.status_code)),
    );
    tr.appendChild(cell(entry.method || ""));
    const pathTd = cell(entry.path || "");
    pathTd.className = "path-cell";
    tr.appendChild(pathTd);
    tr.appendChild(cell(entry.user_agent || "", "dim"));
    const rid = entry.request_id ? entry.request_id.split("-")[0] : "";
    tr.appendChild(cell(rid, "dim"));
    return tr;
  }

  function renderEntriesInto(tbody, emptyEl, entries) {
    tbody.innerHTML = "";
    if (!entries.length) {
      emptyEl.classList.add("visible");
      return;
    }
    emptyEl.classList.remove("visible");

    // API returns oldest-first; show newest-first so new lines appear at
    // the top without needing to auto-scroll the panel.
    const frag = document.createDocumentFragment();
    for (const entry of entries.slice().reverse()) {
      frag.appendChild(renderEntryRow(entry));
    }
    tbody.appendChild(frag);
  }

  function paramsFromFilters(filterEls) {
    const params = new URLSearchParams();
    for (const [key, el] of Object.entries(filterEls)) {
      const value = el.value.trim();
      if (value) params.set(key, value);
    }
    return params;
  }

  function setIndicator(el, kind) {
    el.className = "status-indicator" + (kind ? " " + kind : "");
  }

  function makeStatusChart(canvas) {
    return new Chart(canvas, {
      data: {
        labels: [],
        datasets: STATUS_KEYS.map((key) => ({
          type: "bar",
          label: key,
          data: [],
          backgroundColor: STATUS_COLORS[key],
          stack: "status",
          yAxisID: "y",
        })),
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: false,
        interaction: { mode: "index", intersect: false },
        plugins: { legend: { labels: { color: "#8b93a5", boxWidth: 12 } } },
        scales: {
          x: {
            stacked: true,
            ticks: { color: "#8b93a5", maxRotation: 0, autoSkip: true },
            grid: { color: "#2a2e38" },
          },
          y: {
            stacked: true,
            beginAtZero: true,
            ticks: { color: "#8b93a5", precision: 0 },
            grid: { color: "#2a2e38" },
            title: { display: true, text: "requests", color: "#8b93a5" },
          },
        },
      },
    });
  }

  function updateStatusChart(chart, stats, formatLabel) {
    chart.data.labels = stats.buckets.map((b) => formatLabel(b.t));
    STATUS_KEYS.forEach((key, i) => {
      chart.data.datasets[i].data = stats.buckets.map(
        (b) => b.status[key] || 0,
      );
    });
    chart.update();
  }

  function makeResponseTimeChart(canvas) {
    return new Chart(canvas, {
      type: "bar",
      data: {
        labels: [],
        datasets: [
          {
            label: "response time (ms)",
            data: [],
            backgroundColor: "#4fd6ff",
            borderRadius: 2,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: { labels: { color: "#8b93a5", boxWidth: 12 } },
          tooltip: {
            callbacks: {
              title: (items) => {
                const routes = items[0]?.dataset.routes || [];
                return routes[items[0].dataIndex] || "";
              },
              label: (item) => "response time (ms): " + item.parsed.y,
            },
          },
        },
        scales: {
          x: {
            ticks: { color: "#8b93a5", maxRotation: 0, autoSkip: true },
            grid: { color: "#2a2e38" },
          },
          y: {
            beginAtZero: true,
            ticks: { color: "#8b93a5" },
            grid: { color: "#2a2e38" },
            title: { display: true, text: "ms", color: "#8b93a5" },
          },
        },
      },
    });
  }

  function updateResponseTimeChart(chart, entries, formatLabel) {
    chart.data.labels = entries.map((e) => formatLabel(e.time));
    chart.data.datasets[0].data = entries.map((e) => e.duration_ms ?? null);
    chart.data.datasets[0].routes = entries.map((e) =>
      [e.method, e.path].filter(Boolean).join(" "),
    );
    chart.update();
  }

  function updateSummary(els, stats) {
    els.total.textContent = stats.total.toLocaleString();
    els.errors.textContent = stats.error_total.toLocaleString();
    const rate = stats.total ? (100 * stats.error_total) / stats.total : 0;
    els.errorRate.textContent = rate.toFixed(1) + "%";
    els.errorRate.className =
      "summary-value" + (rate >= 5 ? " summary-bad" : "");
    els.latency.textContent =
      stats.avg_latency_ms != null
        ? Math.round(stats.avg_latency_ms) + " ms"
        : "\u2013";
  }

  // ==================================================================
  // Live view
  // ==================================================================

  (function initLiveView() {
    const state = { manualPaused: false, tabActive: true, timer: null };
    const isPaused = () => state.manualPaused || !state.tabActive;

    const els = {
      refreshInterval: document.getElementById("refresh-interval"),
      windowMinutes: document.getElementById("window-minutes"),
      pauseBtn: document.getElementById("pause-btn"),
      statusIndicator: document.getElementById("status-indicator"),
      clearFiltersBtn: document.getElementById("clear-filters-btn"),
      logBody: document.getElementById("log-body"),
      emptyState: document.getElementById("empty-state"),
      filters: {
        path: document.getElementById("filter-path"),
        status: document.getElementById("filter-status"),
        user_agent: document.getElementById("filter-user-agent"),
      },
      summary: {
        total: document.getElementById("stat-total"),
        errors: document.getElementById("stat-errors"),
        errorRate: document.getElementById("stat-error-rate"),
        latency: document.getElementById("stat-latency"),
      },
    };

    const chart = makeStatusChart(document.getElementById("chart-main"));
    const responseTimeChart = makeResponseTimeChart(
      document.getElementById("chart-latency"),
    );

    function formatBucketLabel(iso) {
      const d = new Date(iso);
      return d.toLocaleTimeString([], {
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      });
    }

    async function pollEntries() {
      if (isPaused()) return;
      const params = paramsFromFilters(els.filters);
      params.set("event", "response");
      params.set("limit", "75");

      try {
        const res = await fetch("/api/entries?" + params.toString());
        if (!res.ok) throw new Error("HTTP " + res.status);
        const data = await res.json();
        renderEntriesInto(els.logBody, els.emptyState, data.entries);
        updateResponseTimeChart(
          responseTimeChart,
          data.entries,
          formatBucketLabel,
        );
        setIndicator(els.statusIndicator, "");
      } catch (err) {
        console.error("Failed to poll /api/entries", err);
        setIndicator(els.statusIndicator, "error");
      }
    }

    async function pollStats() {
      if (isPaused()) return;
      const params = paramsFromFilters(els.filters);
      params.set("window_minutes", els.windowMinutes.value);
      params.set("bucket_seconds", "30");

      try {
        const res = await fetch("/api/stats?" + params.toString());
        if (!res.ok) throw new Error("HTTP " + res.status);
        const data = await res.json();
        updateStatusChart(chart, data, formatBucketLabel);
        updateSummary(els.summary, data);
        setIndicator(els.statusIndicator, "");
      } catch (err) {
        console.error("Failed to poll /api/stats", err);
        setIndicator(els.statusIndicator, "error");
      }
    }

    async function pollAll() {
      await Promise.all([pollStats(), pollEntries()]);
    }

    function restartTimer() {
      if (state.timer) clearInterval(state.timer);
      const interval = Number(els.refreshInterval.value) || 3000;
      state.timer = setInterval(pollAll, interval);
    }

    els.pauseBtn.addEventListener("click", () => {
      state.manualPaused = !state.manualPaused;
      els.pauseBtn.textContent = state.manualPaused ? "Resume" : "Pause";
      setIndicator(els.statusIndicator, isPaused() ? "stale" : "");
    });

    els.refreshInterval.addEventListener("change", restartTimer);
    els.windowMinutes.addEventListener("change", pollStats);

    els.clearFiltersBtn.addEventListener("click", () => {
      for (const el of Object.values(els.filters)) el.value = "";
      pollAll();
    });

    for (const el of Object.values(els.filters)) {
      el.addEventListener("change", pollAll);
    }

    pollAll();
    restartTimer();

    window.__liveView = {
      setActive: (active) => {
        state.tabActive = active;
        if (active && !state.manualPaused) {
          pollAll();
        }
        setIndicator(els.statusIndicator, isPaused() ? "stale" : "");
      },
    };
  })();

  // ==================================================================
  // History view
  // ==================================================================

  (function initHistoryView() {
    const state = { timer: null, loaded: false };

    const els = {
      range: document.getElementById("history-range"),
      granularity: document.getElementById("history-granularity"),
      refreshInterval: document.getElementById("history-refresh-interval"),
      refreshBtn: document.getElementById("history-refresh-btn"),
      statusIndicator: document.getElementById("history-status-indicator"),
      clearFiltersBtn: document.getElementById("history-clear-filters-btn"),
      logBody: document.getElementById("history-log-body"),
      emptyState: document.getElementById("history-empty-state"),
      topPathsBody: document.getElementById("history-top-paths-body"),
      topPathsEmpty: document.getElementById("history-top-paths-empty"),
      topAgentsBody: document.getElementById("history-top-agents-body"),
      topAgentsEmpty: document.getElementById("history-top-agents-empty"),
      filters: {
        path: document.getElementById("history-filter-path"),
        status: document.getElementById("history-filter-status"),
        user_agent: document.getElementById("history-filter-user-agent"),
      },
      summary: {
        total: document.getElementById("history-stat-total"),
        errors: document.getElementById("history-stat-errors"),
        errorRate: document.getElementById("history-stat-error-rate"),
        latency: document.getElementById("history-stat-latency"),
      },
      p50: document.getElementById("history-stat-p50"),
      p95: document.getElementById("history-stat-p95"),
      p99: document.getElementById("history-stat-p99"),
    };

    const statusChart = makeStatusChart(
      document.getElementById("history-chart-main"),
    );

    const latencyChart = new Chart(
      document.getElementById("history-chart-latency"),
      {
        type: "line",
        data: {
          labels: [],
          datasets: [
            {
              label: "avg latency (ms)",
              data: [],
              borderColor: "#4fd6ff",
              backgroundColor: "rgba(79, 214, 255, 0.15)",
              pointRadius: 0,
              tension: 0.2,
              spanGaps: true,
              fill: true,
            },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          animation: false,
          interaction: { mode: "index", intersect: false },
          plugins: { legend: { labels: { color: "#8b93a5", boxWidth: 12 } } },
          scales: {
            x: {
              ticks: { color: "#8b93a5", maxRotation: 0, autoSkip: true },
              grid: { color: "#2a2e38" },
            },
            y: {
              beginAtZero: true,
              ticks: { color: "#8b93a5" },
              grid: { color: "#2a2e38" },
              title: { display: true, text: "ms", color: "#8b93a5" },
            },
          },
        },
      },
    );

    // Candidate bucket sizes (seconds) to pick from when granularity is "auto".
    const AUTO_BUCKET_CANDIDATES = [
      60, 300, 900, 1800, 3600, 10800, 21600, 43200, 86400,
    ];

    function pickAutoBucketSeconds(windowMinutes) {
      const windowSeconds = windowMinutes * 60;
      const targetBuckets = 120;
      let best = AUTO_BUCKET_CANDIDATES[AUTO_BUCKET_CANDIDATES.length - 1];
      for (const candidate of AUTO_BUCKET_CANDIDATES) {
        if (windowSeconds / candidate <= targetBuckets) {
          best = candidate;
          break;
        }
      }
      return best;
    }

    function currentBucketSeconds() {
      const windowMinutes = Number(els.range.value);
      if (els.granularity.value === "auto") {
        return pickAutoBucketSeconds(windowMinutes);
      }
      return Number(els.granularity.value);
    }

    function formatBucketLabel(iso, bucketSeconds) {
      const d = new Date(iso);
      if (bucketSeconds >= 3600) {
        return d.toLocaleString([], {
          month: "numeric",
          day: "numeric",
          hour: "2-digit",
          minute: "2-digit",
        });
      }
      return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    }

    function formatLatency(ms) {
      return ms != null ? Math.round(ms) + " ms" : "\u2013";
    }

    function renderTopPaths(rows) {
      els.topPathsBody.innerHTML = "";
      if (!rows.length) {
        els.topPathsEmpty.classList.add("visible");
        return;
      }
      els.topPathsEmpty.classList.remove("visible");
      const frag = document.createDocumentFragment();
      for (const row of rows) {
        const tr = document.createElement("tr");
        const pathTd = cell(row.path || "");
        pathTd.className = "path-cell";
        tr.appendChild(pathTd);
        tr.appendChild(cell(row.count.toLocaleString()));
        tr.appendChild(cell(row.error_count.toLocaleString()));
        tr.appendChild(
          cell(
            row.error_rate.toFixed(1) + "%",
            row.error_rate >= 5 ? "status-4xx" : "dim",
          ),
        );
        tr.appendChild(cell(formatLatency(row.avg_latency_ms), "dim"));
        frag.appendChild(tr);
      }
      els.topPathsBody.appendChild(frag);
    }

    function renderTopAgents(rows) {
      els.topAgentsBody.innerHTML = "";
      if (!rows.length) {
        els.topAgentsEmpty.classList.add("visible");
        return;
      }
      els.topAgentsEmpty.classList.remove("visible");
      const frag = document.createDocumentFragment();
      for (const row of rows) {
        const tr = document.createElement("tr");
        const uaTd = cell(row.user_agent || "");
        uaTd.className = "path-cell";
        tr.appendChild(uaTd);
        tr.appendChild(cell(row.count.toLocaleString()));
        tr.appendChild(cell(row.error_count.toLocaleString()));
        tr.appendChild(
          cell(
            row.error_rate.toFixed(1) + "%",
            row.error_rate >= 5 ? "status-4xx" : "dim",
          ),
        );
        frag.appendChild(tr);
      }
      els.topAgentsBody.appendChild(frag);
    }

    function updateLatencyChart(stats, bucketSeconds) {
      latencyChart.data.labels = stats.buckets.map((b) =>
        formatBucketLabel(b.t, bucketSeconds),
      );
      latencyChart.data.datasets[0].data = stats.buckets.map(
        (b) => b.avg_latency_ms,
      );
      latencyChart.update();
    }

    function updatePercentiles(stats) {
      const pct = stats.latency_percentiles || {};
      els.p50.textContent = formatLatency(pct.p50);
      els.p95.textContent = formatLatency(pct.p95);
      els.p99.textContent = formatLatency(pct.p99);
    }

    async function pollStats() {
      const windowMinutes = Number(els.range.value);
      const bucketSeconds = currentBucketSeconds();
      const params = paramsFromFilters(els.filters);
      params.set("window_minutes", String(windowMinutes));
      params.set("bucket_seconds", String(bucketSeconds));
      params.set("max_rows", "300000");

      try {
        const res = await fetch("/api/stats?" + params.toString());
        if (!res.ok) throw new Error("HTTP " + res.status);
        const data = await res.json();
        updateStatusChart(statusChart, data, (iso) =>
          formatBucketLabel(iso, bucketSeconds),
        );
        updateLatencyChart(data, bucketSeconds);
        updateSummary(els.summary, data);
        updatePercentiles(data);
        renderTopPaths(data.top_paths || []);
        renderTopAgents(data.top_user_agents || []);
        setIndicator(els.statusIndicator, "");
      } catch (err) {
        console.error("Failed to poll /api/stats (history)", err);
        setIndicator(els.statusIndicator, "error");
      }
    }

    async function pollEntries() {
      const windowMinutes = Number(els.range.value);
      const end = new Date();
      const start = new Date(end.getTime() - windowMinutes * 60 * 1000);
      const params = paramsFromFilters(els.filters);
      params.set("event", "response");
      params.set("limit", "200");
      params.set("start", start.toISOString());
      params.set("end", end.toISOString());

      try {
        const res = await fetch("/api/entries?" + params.toString());
        if (!res.ok) throw new Error("HTTP " + res.status);
        const data = await res.json();
        renderEntriesInto(els.logBody, els.emptyState, data.entries);
        setIndicator(els.statusIndicator, "");
      } catch (err) {
        console.error("Failed to poll /api/entries (history)", err);
        setIndicator(els.statusIndicator, "error");
      }
    }

    async function pollAll() {
      state.loaded = true;
      await Promise.all([pollStats(), pollEntries()]);
    }

    function restartTimer() {
      if (state.timer) clearInterval(state.timer);
      const interval = Number(els.refreshInterval.value) || 0;
      if (interval > 0) {
        state.timer = setInterval(pollAll, interval);
      }
    }

    els.refreshBtn.addEventListener("click", pollAll);
    els.refreshInterval.addEventListener("change", restartTimer);
    els.range.addEventListener("change", pollAll);
    els.granularity.addEventListener("change", pollAll);

    els.clearFiltersBtn.addEventListener("click", () => {
      for (const el of Object.values(els.filters)) el.value = "";
      pollAll();
    });

    for (const el of Object.values(els.filters)) {
      el.addEventListener("change", pollAll);
    }

    restartTimer();

    window.__historyView = {
      ensureLoaded: () => {
        if (!state.loaded) pollAll();
      },
    };
  })();

  // ==================================================================
  // Tab switching
  // ==================================================================

  (function initTabs() {
    const buttons = document.querySelectorAll("#view-tabs .tab-btn");
    const views = {
      live: document.getElementById("view-live"),
      history: document.getElementById("view-history"),
    };

    buttons.forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.dataset.view;
        buttons.forEach((b) => b.classList.toggle("active", b === btn));
        for (const [key, section] of Object.entries(views)) {
          section.classList.toggle("active", key === target);
        }
        if (window.__liveView) window.__liveView.setActive(target === "live");
        if (target === "history" && window.__historyView) {
          window.__historyView.ensureLoaded();
        }
      });
    });
  })();
})();
