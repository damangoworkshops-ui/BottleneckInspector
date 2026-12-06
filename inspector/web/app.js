const historyBuf = [];
const MAX_HISTORY = 120;
let lastHeavyRenderMs = 0;

const $ = (id) => document.getElementById(id);

function fmtBytes(bytes) {
  if (bytes == null) return "—";
  const gb = bytes / (1024 ** 3);
  if (gb >= 1) return `${gb.toFixed(1)} GiB`;
  return `${(bytes / (1024 ** 2)).toFixed(0)} MB`;
}

function coreColor(pct) {
  if (pct >= 85) return "rgba(239,68,68,0.28)";
  if (pct >= 55) return "rgba(245,158,11,0.24)";
  if (pct >= 20) return "rgba(56,189,248,0.16)";
  return "var(--surface-2)";
}

// Tabs
document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    $(`tab-${btn.dataset.tab}`).classList.add("active");
    if (btn.dataset.tab === "ssd-wear") { loadSmart(); loadFirmware(); }
    if (btn.dataset.tab === "benchmarks") loadBenchStatus();
    if (btn.dataset.tab === "offenders") { loadOffenders(); loadLakeStats(); }
    if (btn.dataset.tab === "roi") { loadRoi(); loadRuns(); }
    if (btn.dataset.tab === "isolation") loadIsolation();
  });
});

function renderTimeline() {
  const canvas = $("timeline-canvas");
  const ctx = canvas.getContext("2d");
  const w = canvas.width;
  const h = canvas.height;
  ctx.clearRect(0, 0, w, h);

  // grid
  ctx.strokeStyle = "#1e293b";
  ctx.lineWidth = 1;
  for (let y = 0; y <= 4; y++) {
    const py = (h / 4) * y;
    ctx.beginPath(); ctx.moveTo(0, py); ctx.lineTo(w, py); ctx.stroke();
  }
  if (historyBuf.length < 2) return;

  const drawSeries = (getter, color, maxVal = 100) => {
    ctx.strokeStyle = color;
    ctx.lineWidth = 2;
    ctx.beginPath();
    historyBuf.forEach((s, idx) => {
      const x = (idx / (MAX_HISTORY - 1)) * w;
      const val = Math.min(maxVal, Math.max(0, getter(s)));
      const y = h - (val / maxVal) * (h - 10) - 5;
      if (idx === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();
  };

  drawSeries((s) => s.cpu.total_pct, "#38bdf8", 100);
  drawSeries((s) => s.cpu.max_core_pct, "#f59e0b", 100);
  drawSeries((s) => s.psi.io.some_delta_pct, "#ef4444", 100);
  drawSeries((s) => {
    const lat = Math.max(0, ...s.storage.map((d) => Math.max(d.avg_read_latency_ms, d.avg_write_latency_ms)));
    return lat * 2.0;
  }, "#a78bfa", 100);
}

function renderSnapshot(s, diagnoses, activeRunId, activeSpans, recentSpans) {
  historyBuf.push(s);
  if (historyBuf.length > MAX_HISTORY) historyBuf.shift();

  // Badges
  const modeBadge = $("sampling-badge");
  modeBadge.textContent = s.sampling_mode === "burst" ? `MODE: BURST (${s.interval_sec}s)` : `MODE: NORMAL (${s.interval_sec}s)`;
  modeBadge.className = s.sampling_mode === "burst" ? "badge burst" : "badge";

  $("run-badge").textContent = activeRunId ? `Run aktiv: ${activeRunId}` : "Kein aktiver Run";
  $("btn-run-stop").disabled = !activeRunId;

  // KPIs
  $("kpi-cpu").textContent = `${s.cpu.total_pct.toFixed(1)}% / ${s.cpu.max_core_pct.toFixed(1)}%`;
  $("kpi-cpu-sub").textContent = `Core #${s.cpu.max_core_id} Peak · Load ${s.cpu.load_1m.toFixed(2)} · Ctxt ${s.cpu.ctxt_switches_per_sec.toFixed(0)}/s`;

  $("kpi-psi").textContent = `${s.psi.cpu.some_delta_pct.toFixed(1)}% · ${s.psi.memory.some_delta_pct.toFixed(1)}% · ${s.psi.io.some_delta_pct.toFixed(1)}%`;
  $("kpi-psi-sub").textContent = `IO full=${s.psi.io.full_delta_pct.toFixed(1)}% · runnable=${s.cpu.procs_running} · blocked=${s.cpu.procs_blocked}`;

  $("kpi-ram").textContent = `${fmtBytes(s.memory.used_bytes)} / ${fmtBytes(s.memory.total_bytes)}`;
  $("kpi-ram-sub").textContent = `Cache ${fmtBytes(s.memory.cached_bytes)} · Dirty ${fmtBytes(s.memory.dirty_bytes)} · MajFault ${s.memory.major_faults_per_sec.toFixed(1)}/s`;

  const totIops = s.storage.reduce((a, d) => a + d.read_iops + d.write_iops, 0);
  const totMb = s.storage.reduce((a, d) => a + d.read_mb_s + d.write_mb_s, 0);
  const maxQd = Math.max(0, ...s.storage.map((d) => d.queue_depth));
  $("kpi-disk").textContent = `${totIops.toFixed(0)} IOPS · ${totMb.toFixed(1)} MB/s`;
  $("kpi-disk-sub").textContent = `Max Queue Depth ${maxQd} · ${s.storage.length} Block-Devices`;

  $("kpi-net").textContent = `${(s.network.external_rx_mb_s + s.network.external_tx_mb_s).toFixed(2)} / ${s.network.loopback_mb_s.toFixed(2)} MB/s`;
  $("kpi-net-sub").textContent = `Retrans ${s.network.tcp_retrans_per_sec.toFixed(1)}/s · ESTAB ${s.network.tcp_established} · TW ${s.network.tcp_time_wait}`;

  const g0 = s.gpus[0];
  $("kpi-gpu").textContent = g0 ? `GPU ${g0.busy_pct ?? "—"}% · ${s.npu.present ? "NPU ON" : "NPU N/A"}` : "Keine GPU";
  $("kpi-gpu-sub").textContent = g0
    ? `VRAM ${fmtBytes(g0.vram_used_bytes)} · GTT ${fmtBytes(g0.gtt_used_bytes)} · Pkg ${s.cpu.package_power_watts ?? "—"} W`
    : `Pkg Power ${s.cpu.package_power_watts ?? "—"} W`;

  // Roofline gauges (lightweight)
  const totDiskMb = s.storage.reduce((a, d) => a + d.read_mb_s + d.write_mb_s, 0);
  const diskPct = Math.min(100, (totDiskMb / 6500.0) * 100);
  const netPct = Math.max(0, ...s.network.interfaces.filter((n) => n.kind !== "loopback").map((n) => n.line_rate_pct || 0));
  const roofItems = [
    ["CPU Gesamt", s.cpu.total_pct],
    ["Single-Core Peak", s.cpu.max_core_pct],
    ["RAM Belegt", s.memory.used_pct],
    ["Storage vs 6.5GB/s", diskPct],
    ["NIC Line-Rate", netPct],
  ];
  $("roofline-bars").innerHTML = roofItems.map(([lbl, val]) => {
    const cls = val >= 85 ? "crit" : val >= 55 ? "warn" : "";
    return `<div class="roof-item"><div class="roof-label"><span>${lbl}</span><b>${val.toFixed(1)}%</b></div><div class="roof-track"><div class="roof-fill ${cls}" style="width:${Math.min(100, val).toFixed(1)}%"></div></div></div>`;
  }).join("");

  renderTimeline();

  // Throttle heavy DOM tables during 100ms burst mode to keep browser & CPU snappy
  const nowMs = performance.now();
  if (nowMs - lastHeavyRenderMs < 450 && s.sampling_mode === "burst") {
    return;
  }
  lastHeavyRenderMs = nowMs;

  // CCD summary & core heatmap
  $("ccd-summary").textContent = s.cpu.ccd_domains.map((d) => `CCD${d.domain_id}: Ø ${d.avg_usage_pct}%`).join(" | ");
  $("core-heatmap").innerHTML = s.cpu.per_core.map((c) => `
    <div class="core-cell" style="background:${coreColor(c.usage_pct)}">
      <div class="cid">C${c.core_id} · CCD${c.l3_domain ?? 0}</div>
      <div class="cpct">${c.usage_pct.toFixed(0)}%</div>
      <div class="cfreq">${c.freq_mhz ? `${(c.freq_mhz / 1000).toFixed(2)}G` : "—"}</div>
    </div>
  `).join("");

  // Storage
  $("storage-list").innerHTML = s.storage.map((d) => `
    <div class="item-box ${d.pcie_slot_bottleneck ? "warn" : "ok"}">
      <div class="item-title">
        <span>${d.device} — ${d.model || d.transport}</span>
        <span>${d.temp_c != null ? `${d.temp_c} °C` : ""}</span>
      </div>
      <div class="item-meta">
        R ${d.read_mb_s.toFixed(1)} MB/s (${d.read_iops.toFixed(0)} IOPS, ${d.avg_read_latency_ms.toFixed(2)}ms) ·
        W ${d.write_mb_s.toFixed(1)} MB/s (${d.write_iops.toFixed(0)} IOPS, ${d.avg_write_latency_ms.toFixed(2)}ms) ·
        QD ${d.queue_depth} · Util ${d.util_pct.toFixed(0)}%
      </div>
      <div class="item-meta">
        PCIe: ${d.pcie_current_speed || "?"} x${d.pcie_current_width || "?"} (SSD Max: ${d.pcie_max_speed || "?"}, Root: ${d.pcie_root_max_speed || "?"})
        ${d.pcie_slot_bottleneck ? " · <b>SLOT-CAP erkannt!</b>" : ""}
      </div>
    </div>
  `).join("");

  // Network & Thermals
  $("network-list").innerHTML = s.network.interfaces.map((n) => `
    <div class="item-box info">
      <div class="item-title">
        <span>${n.interface} [${n.kind}]</span>
        <span>${n.operstate}${n.speed_mbps ? ` · ${n.speed_mbps} Mbps` : ""}</span>
      </div>
      <div class="item-meta">
        RX ${n.rx_mb_s.toFixed(3)} MB/s (${n.rx_pps.toFixed(0)} pps) · TX ${n.tx_mb_s.toFixed(3)} MB/s (${n.tx_pps.toFixed(0)} pps)
        ${n.line_rate_pct != null ? ` · Line ${n.line_rate_pct.toFixed(1)}%` : ""}
      </div>
    </div>
  `).join("");
  $("thermal-pills").innerHTML = s.thermals.slice(0, 12).map((t) => `<span class="pill">${t.chip}/${t.label}: ${t.temp_c}°C</span>`).join("");

  // Groups
  $("groups-tbody").innerHTML = s.workload_groups.map((g) => `
    <tr>
      <td><b>${g.group}</b></td>
      <td>${g.process_count} (${g.thread_count}T)</td>
      <td>${g.cpu_pct.toFixed(1)}%</td>
      <td>${fmtBytes(g.rss_bytes)}</td>
      <td>${g.read_mb_s.toFixed(2)} / ${g.write_mb_s.toFixed(2)}</td>
      <td>${g.ccd_spread}</td>
    </tr>
  `).join("");

  // Procs
  $("procs-tbody").innerHTML = s.top_processes.map((p) => `
    <tr>
      <td>${p.pid}</td>
      <td title="${p.cmdline}">${p.name}</td>
      <td>${p.workload_group}</td>
      <td>${p.cpu_pct.toFixed(1)}%</td>
      <td>#${p.last_cpu}</td>
      <td>${fmtBytes(p.rss_bytes)}</td>
      <td>${p.read_mb_s.toFixed(2)} / ${p.write_mb_s.toFixed(2)}</td>
    </tr>
  `).join("");

  // Diagnoses & Spans
  $("diag-feed").innerHTML = diagnoses.length
    ? diagnoses.map((d) => `
      <div class="item-box ${d.severity}">
        <div class="item-title"><span>[${d.severity.toUpperCase()}] ${d.title}</span><span class="muted">${d.iso_time.slice(11, 19)}</span></div>
        <div class="item-meta">${d.summary}</div>
        <div class="item-meta"><b>Fix:</b> ${d.recommendation}</div>
      </div>
    `).join("")
    : `<div class="muted">Aktuell keine aktiven Bottleneck-Diagnosen.</div>`;

  const allSpans = [...activeSpans, ...recentSpans];
  $("spans-feed").innerHTML = allSpans.length
    ? allSpans.map((sp) => `
      <div class="item-box ${sp.status === "running" ? "info" : "ok"}">
        <div class="item-title"><span>${sp.name} (${sp.workload_group})</span><span>${sp.duration_ms != null ? `${sp.duration_ms} ms` : "RUNNING"}</span></div>
        <div class="item-meta">Score: ${sp.efficiency_score ?? "—"} · ${sp.bottleneck_summary || ""}</div>
      </div>
    `).join("")
    : `<div class="muted">Noch keine App-Spans empfangen. Nutze inspector.sdk.BottleneckClient().</div>`;
}

async function loadSmart() {
  const res = await fetch("/api/v1/smart");
  const data = await res.json();
  $("smart-cards").innerHTML = data.latest.map((s) => `
    <div class="item-box ${s.available ? "ok" : "warn"}">
      <div class="item-title"><span>${s.device} — ${s.model}</span><span>${s.source}</span></div>
      ${s.available ? `
        <div class="item-meta">Wear: <b>${s.percentage_used ?? "—"}%</b> · Spare: ${s.available_spare_pct ?? "—"}% · Temp: ${s.temperature_c ?? "—"} °C</div>
        <div class="item-meta">SMART Written: ${s.bytes_written_smart ? fmtBytes(s.bytes_written_smart) : "—"} · WAF: <b>${s.estimated_waf ?? "noch 2 Samples noetig"}</b></div>
        <div class="item-meta">Media Errors: ${s.media_errors ?? 0} · Power-On: ${s.power_on_hours ?? "—"}h · ${s.trim_status}</div>
      ` : `
        <div class="item-meta">Temp: ${s.temperature_c ?? "—"} °C · Host Writes: ${fmtBytes(s.host_written_bytes_kernel)}</div>
        <div class="item-meta">TRIM: ${s.trim_status} · Hinweis: ${s.error}</div>
      `}
    </div>
  `).join("");
}

async function loadFirmware() {
  const res = await fetch("/api/v1/firmware");
  const fw = await res.json();
  const sys = fw.system || {};
  const blocks = [];
  blocks.push(`
    <div class="item-box info">
      <div class="item-title"><span>System &amp; BIOS: ${sys.vendor || ""} ${sys.product || ""} (${sys.board || ""})</span><span>Kernel ${sys.kernel || ""}</span></div>
      <div class="item-meta">BIOS Version: <b>${sys.bios_version || "—"}</b> (${sys.bios_date || ""}) · fwupdmgr: ${sys.fwupdmgr_available ? "vorhanden" : "fehlt"}</div>
    </div>
  `);
  if (fw.nvme && fw.nvme.length) {
    blocks.push(...fw.nvme.map((n) => `
      <div class="item-box ${n.amd_raid_remapped ? "warn" : "ok"}">
        <div class="item-title"><span>NVMe ${n.device} — ${n.model}</span><span>FW <b>${n.firmware}</b></span></div>
        <div class="item-meta">Treiber: ${n.driver} · PCI-ID: ${n.pci_id} · Link: ${n.pcie_current} (Max ${n.pcie_max})</div>
        <div class="item-meta">${n.note}</div>
      </div>
    `));
  }
  if (fw.gpus && fw.gpus.length) {
    blocks.push(...fw.gpus.map((g) => `
      <div class="item-box info">
        <div class="item-title"><span>GPU ${g.device} (${g.driver})</span><span>VBIOS ${g.vbios_version || "—"}</span></div>
        <div class="item-meta">PCI-ID: ${g.pci_id} · Build: ${g.vbios_build || "—"} · FW-Module: ${Object.keys(g.fw_versions || {}).length}</div>
      </div>
    `));
  }
  if (fw.nics && fw.nics.length) {
    blocks.push(`
      <div class="item-box">
        <div class="item-title"><span>Netzwerk-Controller (Treiber &amp; Firmware)</span></div>
        <table class="tbl">
          <thead><tr><th>Interface</th><th>Treiber</th><th>Firmware</th><th>PCIe-Link</th><th>Status</th></tr></thead>
          <tbody>${fw.nics.map((n) => `<tr><td><b>${n.interface}</b></td><td>${n.driver} (${n.driver_version})</td><td>${n.firmware_version || "—"}</td><td>${n.pcie_link}</td><td>${n.operstate}</td></tr>`).join("")}</tbody>
        </table>
      </div>
    `);
  }
  $("firmware-audit").innerHTML = blocks.join("");
}

$("btn-fw-refresh").addEventListener("click", loadFirmware);

async function loadRoi() {
  const res = await fetch("/api/v1/roi?hours=24");
  const d = await res.json();
  if (d.status !== "ok") {
    $("roi-content").innerHTML = `<div class="item-box info">${d.message}</div>`;
    return;
  }
  const verdictsHtml = d.verdicts.map((v) => `
    <div class="item-box info">
      <div class="item-title"><span>${v.subsystem}: ${v.headline}</span><span class="muted">${v.rating}</span></div>
      <div class="item-meta">${v.detail}</div>
      <div class="item-meta"><b>Kauf-/Sizing-Empfehlung:</b> ${v.buying_advice}</div>
    </div>
  `).join("");
  const scalingHtml = d.scaling_curve.length ? `
    <div class="item-box">
      <div class="item-title"><span>Parallelitaets-Scaling-Kurve (Agenten vs. PSI)</span></div>
      <table class="tbl">
        <thead><tr><th>Agent-Procs</th><th>Samples</th><th>CPU Ø %</th><th>PSI IO Ø %</th><th>PSI CPU Ø %</th><th>Disk Lat ms</th></tr></thead>
        <tbody>${d.scaling_curve.map((r) => `<tr><td>${r.agent_procs}</td><td>${r.samples}</td><td>${r.avg_cpu_pct}</td><td>${r.avg_psi_io}</td><td>${r.avg_psi_cpu}</td><td>${r.avg_disk_lat_ms}</td></tr>`).join("")}</tbody>
      </table>
    </div>
  ` : "";
  $("roi-content").innerHTML = verdictsHtml + scalingHtml;
}

async function loadRuns() {
  const res = await fetch("/api/v1/runs");
  const data = await res.json();
  const opts = data.runs.map((r) => `<option value="${r.run_id}">${r.label} (${r.run_id})</option>`).join("");
  $("diff-run-a").innerHTML = opts;
  $("diff-run-b").innerHTML = opts;
}

async function loadIsolation() {
  const res = await fetch("/api/v1/isolation");
  const d = await res.json();
  $("isolation-content").innerHTML = `
    <div class="item-box ok">
      <div class="item-title"><span>Erkannte L3/CCD-Topologie</span></div>
      <div class="item-meta">Trading-Core Cores: <b>${d.trading_cores}</b> · Research-Agent Cores: <b>${d.agent_cores}</b></div>
    </div>
    <div class="item-box"><div class="item-title"><span>Trading-Core mit hoher CPU/IO-Prio (systemd-run)</span></div><pre>${d.commands.trading_systemd_run}</pre></div>
    <div class="item-box"><div class="item-title"><span>Recherche-Agenten gedeckelt (systemd-run)</span></div><pre>${d.commands.agents_systemd_run}</pre></div>
  `;
}

// Controls
$("btn-run-start").addEventListener("click", async () => {
  const label = $("run-label-input").value.trim() || `Run-${new Date().toLocaleTimeString()}`;
  await fetch("/api/v1/runs/start", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ label }),
  });
});

$("btn-run-stop").addEventListener("click", async () => {
  await fetch("/api/v1/runs/stop", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  });
});

$("btn-smart-refresh").addEventListener("click", async () => {
  await fetch("/api/v1/smart/sample", { method: "POST" });
  await loadSmart();
});

$("btn-roi-refresh").addEventListener("click", loadRoi);
$("btn-iso-refresh").addEventListener("click", loadIsolation);

$("btn-run-diff").addEventListener("click", async () => {
  const a = $("diff-run-a").value;
  const b = $("diff-run-b").value;
  if (!a || !b) return;
  const res = await fetch(`/api/v1/runs/diff?run_a=${encodeURIComponent(a)}&run_b=${encodeURIComponent(b)}`);
  const d = await res.json();
  if (d.error) {
    $("diff-result").innerHTML = `<div class="item-box warn">${d.error}</div>`;
    return;
  }
  $("diff-result").innerHTML = `
    <table class="tbl">
      <thead><tr><th>Metrik</th><th>Run A</th><th>Run B</th><th>Delta</th><th>Status</th></tr></thead>
      <tbody>${d.diff.map((r) => `<tr><td>${r.label}</td><td>${r.run_a}</td><td>${r.run_b}</td><td>${r.delta} (${r.delta_pct}%)</td><td>${r.status}</td></tr>`).join("")}</tbody>
    </table>
  `;
});

$("btn-export-bundle").addEventListener("click", async () => {
  const res = await fetch("/api/v1/bundle?minutes=5", { method: "POST" });
  const d = await res.json();
  $("bundle-preview").textContent = d.markdown;
  $("bundle-dialog").showModal();
});
$("btn-close-modal").addEventListener("click", () => $("bundle-dialog").close());

async function loadOffenders() {
  const res = await fetch("/api/v1/offenders");
  const data = await res.json();
  $("offenders-list").innerHTML = data.offenders.length
    ? data.offenders.map((o) => `
      <div class="item-box info">
        <div class="item-title"><span>PID ${o.pid} — ${o.name}</span><span class="muted">${o.connections.length} Sockets · ${o.open_files.length} Files</span></div>
        ${o.connections.map((c) => `<div class="item-meta">[${c.proto}/${c.state}] ${c.local} -> <b>${c.remote}</b></div>`).join("")}
        ${o.open_files.map((f) => `<div class="item-meta">File: ${f}</div>`).join("")}
      </div>
    `).join("")
    : `<div class="muted">Keine offenen TCP-Sockets oder Datendateien bei den Top-Prozessen gefunden.</div>`;
}

async function loadLakeStats() {
  const res = await fetch("/api/v1/storage/stats");
  const st = await res.json();
  const rows = Object.entries(st.tables || {}).map(([name, t]) =>
    `<tr><td><b>${name}</b></td><td>${t.files}</td><td>${t.mb} MB</td></tr>`
  ).join("");
  $("lake-stats").innerHTML = `
    <div class="item-box ok">
      <div class="item-title"><span>Gesamt: ${st.total_files} Parquet-Dateien (${st.total_mb} MB)</span></div>
      <div class="item-meta">${st.data_dir}</div>
    </div>
    <table class="tbl"><thead><tr><th>Tabelle</th><th>Dateien</th><th>Groesse</th></tr></thead><tbody>${rows}</tbody></table>
  `;
}

$("btn-offenders-refresh").addEventListener("click", loadOffenders);
$("btn-lake-compact").addEventListener("click", async () => {
  $("btn-lake-compact").disabled = true;
  await fetch("/api/v1/storage/compact", { method: "POST" });
  $("btn-lake-compact").disabled = false;
  await loadLakeStats();
});

let benchPollTimer = null;
async function loadBenchStatus() {
  const res = await fetch("/api/v1/benchmarks/status");
  const st = await res.json();
  $("bench-status").textContent = st.running
    ? `LAEUFT (${st.suite}): ${st.progress}`
    : (st.last_result ? `Letzter Lauf (${st.last_result.suite}) fertig · Run: ${st.last_result.run_id}` : "Bereit.");
  document.querySelectorAll(".bench-btn").forEach((b) => { b.disabled = st.running; });
  if (st.last_result && st.last_result.results) {
    renderBenchResults(st.last_result);
  }
  if (st.running && !benchPollTimer) {
    benchPollTimer = setInterval(loadBenchStatus, 1000);
  } else if (!st.running && benchPollTimer) {
    clearInterval(benchPollTimer);
    benchPollTimer = null;
  }
}

function renderBenchResults(rep) {
  const r = rep.results || {};
  const parts = [];
  if (r.storage_cdm) {
    const p = r.storage_cdm.profiles;
    parts.push(`
      <div class="item-box ok">
        <div class="item-title"><span>CrystalDiskMark-Style Storage (${r.storage_cdm.target_dir})</span><span>O_DIRECT=${r.storage_cdm.direct_io}</span></div>
        <table class="tbl">
          <thead><tr><th>Profil</th><th>Read</th><th>Write</th><th>Details / p99 Latenz</th></tr></thead>
          <tbody>
            <tr><td>SEQ1M Q8T1</td><td><b>${p.SEQ1M_Q8T1.read_mb_s} MB/s</b></td><td><b>${p.SEQ1M_Q8T1.write_mb_s} MB/s</b></td><td>Multi-Thread Sequentiell</td></tr>
            <tr><td>SEQ1M Q1T1</td><td>${p.SEQ1M_Q1T1.read_mb_s} MB/s</td><td>${p.SEQ1M_Q1T1.write_mb_s} MB/s</td><td>Single-Thread Sequentiell</td></tr>
            <tr><td>RND4K Q32</td><td><b>${p.RND4K_Q32.read_iops} IOPS</b> (${p.RND4K_Q32.read_mb_s} MB/s)</td><td><b>${p.RND4K_Q32.write_iops} IOPS</b> (${p.RND4K_Q32.write_mb_s} MB/s)</td><td>R p99 ${p.RND4K_Q32.read_p99_ms}ms · W p99 ${p.RND4K_Q32.write_p99_ms}ms</td></tr>
            <tr><td>RND4K Q1T1</td><td>${p.RND4K_Q1T1.read_iops} IOPS</td><td>${p.RND4K_Q1T1.write_iops} IOPS</td><td>R avg ${p.RND4K_Q1T1.read_avg_ms}ms (p99 ${p.RND4K_Q1T1.read_p99_ms}ms) · W avg ${p.RND4K_Q1T1.write_avg_ms}ms</td></tr>
          </tbody>
        </table>
      </div>
    `);
  }
  if (r.cpu_cinebench) {
    const c = r.cpu_cinebench;
    parts.push(`
      <div class="item-box info">
        <div class="item-title"><span>Cinebench-Style CPU (${c.logical_cores} logische Kerne)</span><span>MP-Ratio ${c.mp_scaling_ratio}x</span></div>
        <div class="item-meta">Single-Core: <b>${c.single_core_pts} pts</b> · Multi-Core: <b>${c.multi_core_pts} pts</b> · Scaling-Effizienz: ${c.scaling_efficiency_pct}%</div>
      </div>
    `);
  }
  if (r.memory_stream) {
    const m = r.memory_stream;
    parts.push(`
      <div class="item-box info">
        <div class="item-title"><span>RAM STREAM (${m.buffer_mb} MiB Buffer &gt; L3)</span></div>
        <div class="item-meta">Copy Bandwidth: <b>${m.copy_gb_s} GB/s</b> · Checksum Read: <b>${m.read_checksum_gb_s} GB/s</b></div>
      </div>
    `);
  }
  if (r.agent_concurrency) {
    parts.push(`
      <div class="item-box warn">
        <div class="item-title"><span>Multi-Agent &amp; Trading-Loop Jitter</span></div>
        <table class="tbl">
          <thead><tr><th>Parallele Agenten</th><th>Durchsatz (ops/s)</th><th>Trading Jitter Avg</th><th>Trading Jitter p99</th></tr></thead>
          <tbody>${r.agent_concurrency.levels.map((lv) => `<tr><td>${lv.agents}</td><td>${lv.throughput_ops_s}</td><td>${lv.trading_jitter_avg_ms} ms</td><td><b>${lv.trading_jitter_p99_ms} ms</b></td></tr>`).join("")}</tbody>
        </table>
      </div>
    `);
  }
  $("bench-results").innerHTML = parts.join("");
}

document.querySelectorAll(".bench-btn").forEach((btn) => {
  btn.addEventListener("click", async () => {
    const suite = btn.dataset.suite;
    const tdir = $("bench-path").value.trim() || null;
    await fetch("/api/v1/benchmarks/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ suite, target_dir: tdir }),
    });
    await loadBenchStatus();
  });
});

function connectWs() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws/live`);
  ws.onopen = () => $("ws-dot").classList.add("online");
  ws.onclose = () => {
    $("ws-dot").classList.remove("online");
    setTimeout(connectWs, 1500);
  };
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.type === "telemetry" && msg.snapshot) {
      renderSnapshot(msg.snapshot, msg.diagnoses || [], msg.active_run_id, msg.active_spans || [], msg.recent_spans || []);
    }
  };
}

connectWs();
