/**
 * TrafficRL — Akademik Vitrin & İnteraktif Simülasyon Oynatıcısı
 * Gerçek Eclipse SUMO (Cologne-3) yörünge ve benchmark verilerini görselleştirir.
 */

(function () {
  "use strict";

  const MODES = ["fixed", "actuated", "maxpressure", "dqn", "graph", "graph-dqn"];

  const MODE_LABELS = {
    fixed: { name: "1. Sabit Süreli (Fixed-Time)", badge: "Baz Çizgi", rowClass: "" },
    actuated: { name: "2. Sensörlü (Actuated)", badge: "Klasik", rowClass: "" },
    maxpressure: { name: "3. Max-Pressure", badge: "Adaptif", rowClass: "" },
    dqn: { name: "4. Yerel DQN", rowClass: "" },
    graph: { name: "5. Hibrit Graph", rowClass: "bg-violet-500/10" },
    "graph-dqn": { name: "6. Graph-DQN", rowClass: "bg-sky-500/10" },
  };

  const state = {
    playback: null,
    benchmark: null,
    roadLayer: null,
    theme: "dark",
    charts: { benchmark: null, learning: null },
    visibleModes: new Set(MODES),
    frameIndex: 0,
    totalFrames: 0,
    isPlaying: false,
    speed: 1,
    lastTs: 0,
    accumulatorMs: 0,
    baseFrameIntervalMs: 200, // 1x = 5 simülasyon saniyesi / gerçek saniye
  };

  // DOM referansları
  const el = {
    btnThemeToggle: document.getElementById("btn-theme-toggle"),
    txtTheme: document.getElementById("txt-theme"),
    btnPlayPause: document.getElementById("btn-play-pause"),
    txtPlay: document.getElementById("txt-play"),
    btnReset: document.getElementById("btn-reset"),
    speedBtns: document.querySelectorAll(".speed-btn"),
    viewBtns: document.querySelectorAll(".view-btn"),
    simCards: document.querySelectorAll(".sim-card"),
    scrubber: document.getElementById("timeline-scrubber"),
    simClock: document.getElementById("sim-clock"),
    simTotal: document.getElementById("sim-total"),
    modes: Object.fromEntries(
      MODES.map((m) => [
        m,
        {
          canvas: document.getElementById("canvas-" + m),
          queue: document.getElementById(m + "-queue"),
          completed: document.getElementById(m + "-completed"),
          co2: document.getElementById(m + "-co2"),
        },
      ])
    ),
    duration: document.getElementById("benchmark-duration"),
    tbody: document.getElementById("benchmark-tbody"),
    chartBenchmark: document.getElementById("chart-benchmark"),
    chartLearning: document.getElementById("chart-learning"),
  };

  function applyTheme(theme) {
    state.theme = theme === "light" ? "light" : "dark";
    const root = document.documentElement;
    if (state.theme === "light") {
      root.classList.add("light");
      root.classList.remove("dark");
    } else {
      root.classList.add("dark");
      root.classList.remove("light");
    }

    try {
      localStorage.setItem("trafficrl-theme", state.theme);
    } catch (_) {
      // Ignore storage restrictions
    }

    if (el.txtTheme) {
      el.txtTheme.textContent = state.theme === "light" ? "Koyu Tema" : "Açık Tema";
    }
    const themeIcon = el.btnThemeToggle ? el.btnThemeToggle.querySelector("svg, i") : null;
    if (themeIcon && window.lucide) {
      themeIcon.setAttribute("data-lucide", state.theme === "light" ? "moon" : "sun");
      window.lucide.createIcons();
    }

    if (state.playback) {
      buildRoadLayer(state.playback.lanes, state.playback.meta.width, state.playback.meta.height);
      renderFrame(state.frameIndex);
    }
    if (state.benchmark) {
      renderBenchmarkChart(state.benchmark[el.duration.value]);
      renderLearningChart(state.benchmark.learning_curve);
    }
  }

  async function init() {
    let savedTheme = "dark";
    try {
      savedTheme = localStorage.getItem("trafficrl-theme") || "dark";
    } catch (_) {
      savedTheme = "dark";
    }
    applyTheme(savedTheme);
    bindControls();

    try {
      const responses = await Promise.all([
        fetch("data/benchmark_data.json"),
        fetch("data/cologne3_map.json"),
        ...MODES.map((m) => fetch("data/playback_" + m + ".json")),
      ]);

      if (responses.some((r) => !r.ok)) {
        throw new Error("Veri dosyaları yüklenemedi.");
      }

      const [benchData, mapData, ...modeFrames] = await Promise.all(responses.map((r) => r.json()));
      const playData = {
        meta: mapData.meta,
        lanes: mapData.lanes,
        stop_points: mapData.stop_points,
      };
      MODES.forEach((m, i) => {
        playData[m] = modeFrames[i];
      });

      state.benchmark = benchData;
      state.playback = playData;
      state.totalFrames = Math.min(...MODES.map((m) => (playData[m] ? playData[m].length : 0)));

      buildRoadLayer(playData.lanes, playData.meta.width, playData.meta.height);
      if (el.simTotal && playData.meta && playData.meta.duration) {
        el.simTotal.textContent = playData.meta.duration + "s";
      }
      if (el.scrubber && state.totalFrames > 0) {
        el.scrubber.max = String(state.totalFrames - 1);
      }

      const local = benchData.benchmark.find(row => row.mode === "dqn");
      const learned = benchData.benchmark.find(row => row.mode === "graph-dqn");
      const change = 100 * (learned.wait_mean / local.wait_mean - 1);
      document.getElementById("kpi-wait").textContent = learned.wait_mean.toFixed(2) + " sn";
      document.getElementById("kpi-difference").textContent = local.wait_mean
        ? (change > 0 ? "+" : "") + change.toFixed(1) + "%" : "—";
      document.getElementById("kpi-queue").textContent = learned.queue_mean.toFixed(2);
      document.getElementById("kpi-trips").textContent = learned.completed_mean.toFixed(1);
      el.duration.addEventListener("change", showExperiment);
      showExperiment();
      renderLearningChart(benchData.learning_curve);
      renderFrame(0);
    } catch (err) {
      console.error("Veri yükleme hatası:", err);
      MODES.forEach((m) => drawFallbackNotice(el.modes[m].canvas, err.message));
    }
  }

  function drawFallbackNotice(canvas, msg) {
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "#060a13";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.fillStyle = "#f43f5e";
    ctx.font = "bold 20px Inter, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText("Simülasyon verisi yüklenemedi (" + msg + ")", canvas.width / 2, canvas.height / 2 - 12);
    ctx.fillStyle = "#94a3b8";
    ctx.font = "15px JetBrains Mono, monospace";
    ctx.fillText("Lütfen web/siteyi_baslat.bat ile yerel sunucudan açın.", canvas.width / 2, canvas.height / 2 + 20);
  }

  function buildRoadLayer(lanes, width, height) {
    const offscreen = document.createElement("canvas");
    offscreen.width = width;
    offscreen.height = height;
    const ctx = offscreen.getContext("2d");
    const isLight = state.theme === "light";

    // Arka plan
    ctx.fillStyle = isLight ? "#f1f5f9" : "#050912";
    ctx.fillRect(0, 0, width, height);

    // İnce arka plan ızgarası
    ctx.strokeStyle = isLight ? "rgba(148, 163, 184, 0.24)" : "rgba(30, 41, 59, 0.28)";
    ctx.lineWidth = 1;
    for (let x = 0; x <= width; x += 50) {
      ctx.beginPath();
      ctx.moveTo(x, 0);
      ctx.lineTo(x, height);
      ctx.stroke();
    }
    for (let y = 0; y <= height; y += 50) {
      ctx.beginPath();
      ctx.moveTo(0, y);
      ctx.lineTo(width, y);
      ctx.stroke();
    }

    ctx.lineCap = "round";
    ctx.lineJoin = "round";

    // Şerit dış bordürleri
    for (const lane of lanes) {
      if (!lane.pts || lane.pts.length < 2) continue;
      ctx.beginPath();
      ctx.moveTo(lane.pts[0][0], lane.pts[0][1]);
      for (let i = 1; i < lane.pts.length; i++) {
        ctx.lineTo(lane.pts[i][0], lane.pts[i][1]);
      }
      ctx.strokeStyle = isLight ? "#94a3b8" : "#1e293b";
      ctx.lineWidth = 10;
      ctx.stroke();
    }

    // Asfalt iç yüzeyi
    for (const lane of lanes) {
      if (!lane.pts || lane.pts.length < 2) continue;
      ctx.beginPath();
      ctx.moveTo(lane.pts[0][0], lane.pts[0][1]);
      for (let i = 1; i < lane.pts.length; i++) {
        ctx.lineTo(lane.pts[i][0], lane.pts[i][1]);
      }
      ctx.strokeStyle = isLight ? "#e2e8f0" : "#0f172a";
      ctx.lineWidth = 7;
      ctx.stroke();
    }

    // Merkez şerit çizgileri
    ctx.setLineDash([4, 6]);
    for (const lane of lanes) {
      if (!lane.pts || lane.pts.length < 2) continue;
      ctx.beginPath();
      ctx.moveTo(lane.pts[0][0], lane.pts[0][1]);
      for (let i = 1; i < lane.pts.length; i++) {
        ctx.lineTo(lane.pts[i][0], lane.pts[i][1]);
      }
      ctx.strokeStyle = isLight ? "rgba(71, 85, 105, 0.35)" : "rgba(100, 116, 139, 0.25)";
      ctx.lineWidth = 1;
      ctx.stroke();
    }
    ctx.setLineDash([]);

    state.roadLayer = offscreen;
  }

  function signalColor(char) {
    if (char === "G" || char === "g") return "#10b981";
    if (char === "y" || char === "Y") return "#f59e0b";
    return "#ef4444";
  }

  function drawScene(canvas, frame) {
    if (!canvas || !frame || !state.playback) return;
    const ctx = canvas.getContext("2d");

    if (state.roadLayer) {
      ctx.drawImage(state.roadLayer, 0, 0);
    } else {
      ctx.clearRect(0, 0, canvas.width, canvas.height);
    }

    // Durma çizgisi trafik ışıkları
    const stops = state.playback.stop_points || [];
    const lightStr = frame.l || "";
    const count = Math.min(stops.length, lightStr.length);
    for (let i = 0; i < count; i++) {
      const pt = stops[i];
      const color = signalColor(lightStr[i]);

      ctx.beginPath();
      ctx.arc(pt.x, pt.y, 4.2, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.fill();

      ctx.beginPath();
      ctx.arc(pt.x, pt.y, 7.5, 0, Math.PI * 2);
      ctx.fillStyle = color + "33";
      ctx.fill();
    }

    // Araçlar: [nx, ny, angle_deg, is_halted]
    const vehicles = frame.v || [];
    for (let i = 0; i < vehicles.length; i++) {
      const [vx, vy, angleDeg, halted] = vehicles[i];
      ctx.save();
      ctx.translate(vx, vy);
      ctx.rotate((angleDeg * Math.PI) / 180);

      // Gövde
      const w = 5.2;
      const h = 10.4;
      ctx.fillStyle = halted ? "#f43f5e" : "#34d399";
      ctx.beginPath();
      ctx.roundRect(-w / 2, -h / 2, w, h, 1.5);
      ctx.fill();

      // Ön cam / yön göstergesi (-Y tarafı burun)
      ctx.fillStyle = halted ? "#ffe4e6" : "#ecfdf5";
      ctx.fillRect(-w / 2 + 0.9, -h / 2 + 1.2, w - 1.8, 2.1);

      ctx.restore();
    }
  }

  function formatClock(seconds) {
    return String(seconds).padStart(3, "0") + "s";
  }

  function renderFrame(idx) {
    if (!state.playback || state.totalFrames <= 0) return;
    const maxIdx = state.totalFrames - 1;
    const clamped = Math.max(0, Math.min(idx, maxIdx));
    state.frameIndex = clamped;

    let clockSec = null;
    for (const mode of MODES) {
      const frames = state.playback[mode];
      const frame = frames ? frames[clamped] : null;
      const ui = el.modes[mode];
      if (!frame || !ui) continue;

      if (clockSec === null) {
        clockSec = frame.t;
      }

      if (state.visibleModes.has(mode)) {
        drawScene(ui.canvas, frame);
      }

      ui.queue.textContent = String(frame.q);
      if (mode === "graph" || mode === "graph-dqn") {
        document.getElementById(mode + "-departures").textContent = frame.departures;
      }
      if (mode === "graph") {
        document.getElementById("graph-changes").textContent = frame.changes;
      }
      ui.completed.textContent = String(frame.arrived);
      ui.co2.textContent = frame.co2.toFixed(1) + " kg";
    }

    if (clockSec !== null && el.simClock) {
      el.simClock.textContent = formatClock(clockSec);
    }

    if (el.scrubber) {
      el.scrubber.value = String(clamped);
    }
  }

  function applyViewFilter(viewSpec) {
    if (viewSpec === "all") {
      state.visibleModes = new Set(MODES);
    } else {
      state.visibleModes = new Set(viewSpec.split(",").filter((m) => MODES.includes(m)));
    }

    el.simCards.forEach((card) => {
      const mode = card.dataset.mode;
      if (state.visibleModes.has(mode)) {
        card.classList.remove("hidden");
      } else {
        card.classList.add("hidden");
      }
    });

    el.viewBtns.forEach((btn) => {
      const active = btn.dataset.view === viewSpec;
      btn.className = active
        ? "view-btn px-3 py-1 rounded-lg font-medium bg-emerald-500/20 border border-emerald-500/40 text-emerald-300 cursor-pointer"
        : "view-btn px-3 py-1 rounded-lg font-medium bg-slate-900 border border-slate-800 text-slate-400 hover:text-white cursor-pointer";
    });

    renderFrame(state.frameIndex);
  }

  function setPlaying(playing) {
    state.isPlaying = playing;
    if (el.txtPlay) {
      el.txtPlay.textContent = playing ? "Duraklat" : "Başlat";
    }
    const iconEl = el.btnPlayPause ? el.btnPlayPause.querySelector("svg, i") : null;
    if (iconEl && window.lucide) {
      iconEl.setAttribute("data-lucide", playing ? "pause" : "play");
      window.lucide.createIcons();
    }

    if (playing) {
      if (state.playback && state.frameIndex >= state.totalFrames - 1) {
        state.frameIndex = 0;
      }
      state.lastTs = performance.now();
      state.accumulatorMs = 0;
      requestAnimationFrame(tick);
    }
  }

  function tick(ts) {
    if (!state.isPlaying || !state.playback) return;
    const dt = ts - state.lastTs;
    state.lastTs = ts;
    state.accumulatorMs += dt;

    const stepMs = state.baseFrameIntervalMs / state.speed;
    if (state.accumulatorMs >= stepMs) {
      const steps = Math.floor(state.accumulatorMs / stepMs);
      state.accumulatorMs -= steps * stepMs;
      const nextIdx = state.frameIndex + steps;

      if (nextIdx >= state.totalFrames - 1) {
        renderFrame(state.totalFrames - 1);
        setPlaying(false);
        return;
      }
      renderFrame(nextIdx);
    }

    requestAnimationFrame(tick);
  }

  function bindControls() {
    if (el.btnPlayPause) {
      el.btnPlayPause.addEventListener("click", () => {
        setPlaying(!state.isPlaying);
      });
    }

    if (el.btnReset) {
      el.btnReset.addEventListener("click", () => {
        setPlaying(false);
        renderFrame(0);
      });
    }

    el.speedBtns.forEach((btn) => {
      btn.addEventListener("click", () => {
        const speed = Number(btn.dataset.speed) || 1;
        state.speed = speed;
        el.speedBtns.forEach((b) => {
          b.className =
            "speed-btn px-2.5 py-1 rounded text-xs font-mono text-slate-400 hover:text-white cursor-pointer";
        });
        btn.className =
          "speed-btn px-2.5 py-1 rounded text-xs font-mono bg-emerald-500/20 text-emerald-300 font-bold cursor-pointer";
      });
    });

    el.viewBtns.forEach((btn) => {
      btn.addEventListener("click", () => {
        applyViewFilter(btn.dataset.view || "all");
      });
    });

    if (el.btnThemeToggle) {
      el.btnThemeToggle.addEventListener("click", () => {
        applyTheme(state.theme === "dark" ? "light" : "dark");
      });
    }

    document.addEventListener("keydown", (e) => {
      const tag = (e.target && e.target.tagName) || "";
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (e.key === "t" || e.key === "T") {
        applyTheme(state.theme === "dark" ? "light" : "dark");
      } else if (e.code === "Space" && tag !== "BUTTON" && tag !== "A") {
        e.preventDefault();
        setPlaying(!state.isPlaying);
      }
    });

    if (el.scrubber) {
      el.scrubber.addEventListener("input", (e) => {
        setPlaying(false);
        renderFrame(Number(e.target.value));
      });
    }
  }

  function showExperiment() {
    const rows = state.benchmark[el.duration.value];
    const minutes = el.duration.value === "hour" ? 60 : 30;
    document.getElementById("table-duration").textContent = minutes;
    const wait = mode => rows.find(row => row.mode === mode).wait_mean.toFixed(2);
    document.getElementById("graph-result").textContent =
      `${minutes} dk ortalama bekleme · Yerel DQN ${wait("dqn")} sn · Hibrit Graph ${wait("graph")} sn · Graph-DQN ${wait("graph-dqn")} sn`;
    renderBenchmarkTable(rows);
    renderBenchmarkChart(rows);
  }

  function renderBenchmarkTable(rows) {
    if (!el.tbody || !rows) return;
    el.tbody.innerHTML = rows
      .map((row) => {
        const meta = MODE_LABELS[row.mode] || { name: row.mode, badge: "", rowClass: "" };
        const isDqn = row.mode === "graph-dqn";
        const collisions = Math.round(row.collisions_mean * 5);
        const teleports = Math.round(row.teleports_mean * 5);

        let safetyBadge = "";
        if (collisions === 0 && teleports === 0) {
          safetyBadge = `<span class="inline-flex items-center gap-1 rounded-full bg-emerald-500/15 border border-emerald-500/30 px-2.5 py-0.5 text-xs font-mono text-emerald-300">0 araç · 0 Teleport</span>`;
        } else {
          safetyBadge = `<span class="inline-flex items-center gap-1 rounded-full bg-amber-500/15 border border-amber-500/30 px-2.5 py-0.5 text-xs font-mono text-amber-300">${collisions} araç · ${teleports} Teleport</span>`;
        }

        return `
          <tr class="${meta.rowClass} hover:bg-slate-800/40 transition">
            <td class="px-6 py-4 font-semibold ${isDqn ? "text-emerald-300" : "text-white"}">
              <div class="flex items-center gap-2">
                <span>${meta.name}</span>
              </div>
            </td>
            <td class="px-6 py-4 font-mono ${isDqn ? "text-emerald-300 font-bold" : "text-slate-200"}">${row.wait_mean.toFixed(2)} ± ${row.wait_std.toFixed(2)}s</td>
            <td class="px-6 py-4 font-mono text-slate-300">${row.queue_mean.toFixed(2)} ± ${row.queue_std.toFixed(2)}</td>
            <td class="px-6 py-4 font-mono text-slate-300">${row.travel_mean.toFixed(2)}s</td>
            <td class="px-6 py-4 font-mono text-slate-300">${row.co2_mean.toFixed(1)} kg</td>
            <td class="px-6 py-4 font-mono ${isDqn ? "text-white font-bold" : "text-slate-300"}">${Math.round(row.completed_mean)}</td>
            <td class="px-6 py-4">${safetyBadge}</td>
          </tr>
        `;
      })
      .join("");
  }

  function renderBenchmarkChart(rows) {
    if (!el.chartBenchmark || !rows || typeof Chart === "undefined") return;
    if (state.charts.benchmark) {
      state.charts.benchmark.destroy();
    }

    const isLight = state.theme === "light";
    const textCol = isLight ? "#334155" : "#cbd5e1";
    const tickCol = isLight ? "#475569" : "#94a3b8";
    const gridCol = isLight ? "rgba(148, 163, 184, 0.35)" : "rgba(51, 65, 85, 0.35)";
    const queueCol = isLight ? "#0284c7" : "#38bdf8";

    const labels = ["Fixed-Time", "Actuated", "Max-Pressure", "DQN", "Hibrit", "Graph-DQN"];
    const waitMeans = rows.map((r) => r.wait_mean);
    const queueMeans = rows.map((r) => r.queue_mean);

    state.charts.benchmark = new Chart(el.chartBenchmark, {
      type: "bar",
      data: {
        labels,
        datasets: [
          {
            label: "Ort. Bekleme Süresi (sn)",
            data: waitMeans,
            backgroundColor: [
              "rgba(244, 63, 94, 0.78)",
              "rgba(251, 146, 60, 0.78)",
              "rgba(245, 158, 11, 0.78)",
              "rgba(16, 185, 129, 0.88)",
              "rgba(139, 92, 246, 0.82)",
              "rgba(14, 165, 233, 0.85)",
            ],
            borderColor: ["#e11d48", "#ea580c", "#d97706", "#059669", "#8b5cf6", "#0ea5e9"],
            borderWidth: 1.5,
            borderRadius: 6,
            yAxisID: "y",
          },
          {
            label: "Ort. Koridor Kuyruğu (araç)",
            data: queueMeans,
            backgroundColor: isLight ? "rgba(2, 132, 199, 0.45)" : "rgba(56, 189, 248, 0.55)",
            borderColor: queueCol,
            borderWidth: 1.5,
            borderRadius: 6,
            yAxisID: "y1",
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: {
            labels: { color: textCol, font: { family: "Inter", size: 12 } },
          },
        },
        scales: {
          x: {
            ticks: { color: tickCol, font: { family: "JetBrains Mono", size: 11 } },
            grid: { color: gridCol },
          },
          y: {
            position: "left",
            title: { display: true, text: "Bekleme (sn)", color: tickCol },
            ticks: { color: tickCol },
            grid: { color: gridCol },
          },
          y1: {
            position: "right",
            title: { display: true, text: "Kuyruk (araç)", color: queueCol },
            ticks: { color: queueCol },
            grid: { drawOnChartArea: false },
          },
        },
      },
    });
  }

  function renderLearningChart(curve) {
    if (!el.chartLearning || !curve || typeof Chart === "undefined") return;
    if (state.charts.learning) {
      state.charts.learning.destroy();
    }

    const isLight = state.theme === "light";
    const textCol = isLight ? "#334155" : "#cbd5e1";
    const tickCol = isLight ? "#475569" : "#94a3b8";
    const gridCol = isLight ? "rgba(148, 163, 184, 0.35)" : "rgba(51, 65, 85, 0.35)";

    const labels = curve.map((c) => "Ep " + c.ep);
    const completionValues = curve.map((c) => c.completion);
    const bestVals = curve.map((c) => c.best);

    state.charts.learning = new Chart(el.chartLearning, {
      type: "line",
      data: {
        labels,
        datasets: [
          {
            label: "Tamamlanma (%)",
            data: completionValues,
            borderColor: isLight ? "#0284c7" : "#38bdf8",
            backgroundColor: isLight ? "rgba(2, 132, 199, 0.12)" : "rgba(56, 189, 248, 0.12)",
            borderWidth: 2,
            pointRadius: 2,
            tension: 0.28,
            fill: true,
          },
          {
            label: "En iyi (%)",
            data: bestVals,
            borderColor: isLight ? "#059669" : "#10b981",
            borderDash: [5, 4],
            borderWidth: 2,
            pointRadius: 0,
            tension: 0.2,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: {
            labels: { color: textCol, font: { family: "Inter", size: 12 } },
          },
        },
        scales: {
          x: {
            ticks: { color: tickCol, maxTicksLimit: 10, font: { family: "JetBrains Mono", size: 11 } },
            grid: { color: gridCol },
          },
          y: {
            title: { display: true, text: "Tamamlanma (%)", color: tickCol },
            ticks: { color: tickCol },
            grid: { color: gridCol },
          },
        },
      },
    });
  }

  document.addEventListener("DOMContentLoaded", init);
})();
