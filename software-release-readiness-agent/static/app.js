/* Unified Release Readiness Governance Platform Frontend */
const $ = (id) => document.getElementById(id);

const VIEW_TITLES = {
  dashboard: "Main Governance Dashboard",
  workspace: "Release Assessment Workspace",
  evidence: "Evidence Management & Validation",
  tests: "Test Execution Analysis",
  defects: "Defect Severity & Blocker Analysis",
  security: "Security Findings & Exception Analysis",
  gates: "Mandatory Release Gates",
  decision: "AI Decision Support & Advisory Report",
  history: "Assessment History & Audit Log",
};

const UPLOAD_SPECS = [
  {
    kind: "tests",
    title: "Test Execution Results",
    formats: "CSV, XLSX",
    accept: ".csv,.xlsx",
    cols: "release_id, build_id, suite, executed, passed, failed, run_at",
  },
  {
    kind: "defects",
    title: "Defect Tracking Export",
    formats: "CSV, XLSX",
    accept: ".csv,.xlsx",
    cols: "defect_id, release_id, build_id, severity, status, component",
  },
  {
    kind: "security",
    title: "Security Scan Findings",
    formats: "JSON",
    accept: ".json",
    cols: "release_id, finding_id, severity, exception_approved, expires_on",
  },
  {
    kind: "policies",
    title: "Release Criteria Policy",
    formats: "PDF, DOCX, MD, TXT",
    accept: ".pdf,.docx,.md,.txt",
    cols: "Checklist, Applies to environments, Applies to release types, Clauses",
  },
];

const DEFAULT_GATES = [
  { id: "G1_EVIDENCE_VALID", name: "Evidence present, valid and for the selected release/build" },
  { id: "G2_EVIDENCE_FRESH", name: "Test evidence is fresh" },
  { id: "G3_TEST_EXECUTION", name: "Required test suites executed" },
  { id: "G4_PASS_RATE", name: "Test pass rate meets threshold" },
  { id: "G5_BLOCKING_DEFECTS", name: "No open blocking defects" },
  { id: "G6_SECURITY", name: "Security findings acceptable" },
];

const state = {
  tid: null,
  liveState: null,
  historicalRecord: null,
  evidenceInventory: null,
  dashboard: null,
  history: [],
  checklists: [],
  currentView: "dashboard",
};

function esc(v) {
  return String(v ?? "").replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}

function badgeClass(status) {
  const s = String(status || "").toUpperCase();
  if (["GO", "PASS", "OK", "VALID", "APPROVED_VALID", "APPROVED_FOR_RELEASE"].includes(s)) return "badge-pass";
  if (["CONDITIONAL GO", "CONDITIONAL", "UNCONFIRMED", "MEDIUM", "DEFERRED", "STALE_REASSESSMENT_REQUIRED", "STALE — REASSESSMENT REQUIRED", "HISTORICAL_STALE", "HISTORICAL (STALE)"].includes(s)) return "badge-cond";
  if (["NO-GO", "FAIL", "ERROR", "MISSING", "MISSING EVIDENCE", "INVALID", "INVALID EVIDENCE", "WRONG_BUILD", "STALE", "STALE EVIDENCE", "EXPIRED", "UNAPPROVED", "POLICY_FORBIDDEN", "INELIGIBLE_SEVERITY", "INVALID_EXPIRY", "HOLD_RELEASE"].includes(s)) return "badge-fail";
  return "badge-neutral";
}

function badge(label, clsOverride) {
  return `<span class="badge ${clsOverride || badgeClass(label)}">${esc(label)}</span>`;
}

function showError(msg) {
  const box = $("global-error");
  if (!msg) {
    box.style.display = "none";
    box.textContent = "";
  } else {
    box.style.display = "block";
    box.textContent = msg;
  }
}

async function api(url, opts) {
  const res = await fetch(url, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error || `Request failed (${res.status})`);
  }
  return data;
}

const postJson = (url, body) =>
  api(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });

function activeAssessment() {
  if (state.historicalRecord) return state.historicalRecord;
  return state.liveState;
}

function getFormFields() {
  const keys = ["release_id", "build_id", "environment", "release_type", "checklist", "as_of"];
  return Object.fromEntries(keys.map((k) => [k, $("f-" + k).value.trim()]));
}

function setFormFields(fields) {
  if (!fields) return;
  for (const k of ["release_id", "build_id", "environment", "release_type", "checklist", "as_of"]) {
    if (fields[k] !== undefined && $("f-" + k)) {
      $("f-" + k).value = fields[k] || "";
    }
  }
}

function updateChecklists(list) {
  state.checklists = list || [];
  const sel = $("f-checklist");
  const prev = sel.value;
  sel.innerHTML =
    '<option value="">Select checklist...</option>' +
    state.checklists.map((c) => `<option value="${esc(c)}">${esc(c)}</option>`).join("");
  if (prev && state.checklists.includes(prev)) sel.value = prev;
}

function switchView(view) {
  state.currentView = view;
  document.querySelectorAll(".nav-item").forEach((b) => {
    b.classList.toggle("active", b.dataset.view === view);
  });
  document.querySelectorAll(".view-panel").forEach((p) => {
    p.classList.toggle("active", p.id === "view-" + view);
  });
  $("view-title").textContent = VIEW_TITLES[view] || "Release Governance";
  $("sidebar").classList.remove("open");
  if (view === "dashboard") loadDashboard();
  if (view === "history") loadHistory();
  if (view === "evidence") refreshEvidenceInventory();
  if (!state.historicalRecord && state.tid && ["workspace", "decision", "gates", "tests", "defects", "security"].includes(view)) {
    syncLiveThreadState();
  }
}

async function syncLiveThreadState() {
  if (!state.tid || state.historicalRecord) return;
  try {
    const info = await api(`/api/threads/${state.tid}`);
    state.liveState = info.state;
    state.evidenceInventory = info.evidence_inventory;
    updateChecklists(info.checklists);
    renderAllAssessmentViews();
  } catch (_e) {
    // Non-fatal background sync
  }
}

/* ---------- SVG Chart Helpers ---------- */
function renderDonut(slices, centerLabel, centerSub) {
  const total = slices.reduce((a, s) => a + s.value, 0);
  if (!total) {
    return '<div class="muted small">No evaluated releases recorded yet. Run an assessment to populate metrics.</div>';
  }
  const r = 46;
  const c = 2 * Math.PI * r;
  let offset = 0;
  const circles = slices
    .filter((s) => s.value > 0)
    .map((s) => {
      const len = (s.value / total) * c;
      const seg = `<circle cx="60" cy="60" r="${r}" fill="none" stroke="${s.color}" stroke-width="16" stroke-dasharray="${len} ${c - len}" stroke-dashoffset="${-offset}" transform="rotate(-90 60 60)"/>`;
      offset += len;
      return seg;
    })
    .join("");

  const legend = slices
    .map(
      (s) => `
      <div class="legend-row">
        <span><span class="legend-dot" style="background:${s.color}"></span>${esc(s.label)}</span>
        <strong>${s.value}</strong>
      </div>`
    )
    .join("");

  return `
    <div class="chart-box">
      <svg width="120" height="120" viewBox="0 0 120 120" aria-label="Distribution chart">
        <circle cx="60" cy="60" r="${r}" fill="none" stroke="var(--neutral-bg)" stroke-width="16"/>
        ${circles}
        <text x="60" y="57" text-anchor="middle" fill="var(--text)" font-size="18" font-weight="700">${esc(centerLabel)}</text>
        <text x="60" y="73" text-anchor="middle" fill="var(--text-muted)" font-size="10">${esc(centerSub)}</text>
      </svg>
      <div class="legend-list">${legend}</div>
    </div>`;
}

function renderBarList(items, emptyText) {
  if (!items.length) return `<div class="muted small">${esc(emptyText)}</div>`;
  const maxVal = Math.max(1, ...items.map((i) => i.total || i.value || 0));
  return items
    .map((i) => {
      const segs = i.segments
        ? i.segments
            .map((sg) => {
              const pct = ((sg.value / maxVal) * 100).toFixed(1);
              return `<div class="bar-seg" style="width:${pct}%;background:${sg.color}" title="${esc(sg.label)}: ${sg.value}"></div>`;
            })
            .join("")
        : `<div class="bar-seg" style="width:${(((i.value || 0) / maxVal) * 100).toFixed(1)}%;background:${i.color || "var(--primary)"}"></div>`;
      return `
        <div class="bar-row">
          <span class="small" title="${esc(i.label)}">${esc(i.shortLabel || i.label)}</span>
          <div class="bar-track">${segs}</div>
          <span class="mono" style="text-align:right">${esc(i.displayValue ?? i.value ?? i.total)}</span>
        </div>`;
    })
    .join("");
}

/* ---------- 1. Main Dashboard ---------- */
async function loadDashboard() {
  try {
    const d = await api("/api/dashboard");
    state.dashboard = d;
    renderDashboard(d);
  } catch (e) {
    showError(e.message);
  }
}

function renderDashboard(d) {
  const evValid = d.evidence_validation?.valid_assessments || 0;
  const evIssues = d.evidence_validation?.issues_assessments || 0;
  const kpis = [
    { label: "Total Assessments", value: d.total_assessments, sub: "Stored governance runs" },
    { label: "Releases Under Review", value: d.releases_under_review, sub: "Unique release IDs" },
    { label: "GO Recommendations", value: d.go_count, sub: "All mandatory gates passed", cls: "style='color:var(--go)'" },
    { label: "NO-GO Recommendations", value: d.no_go_count, sub: "Blocked or missing evidence", cls: "style='color:var(--nogo)'" },
    { label: "CONDITIONAL GO", value: d.conditional_go_count, sub: "Valid policy exceptions", cls: "style='color:var(--cond)'" },
    { label: "Pending Assessments", value: d.pending_assessments, sub: `${d.stale_threads_count || 0} stale, ${d.error_threads_count || 0} error` },
    { label: "Critical Blockers", value: d.critical_blockers, sub: "Recorded blocking findings" },
    { label: "Evidence Validation", value: `${evValid} / ${evValid + evIssues}`, sub: `${evIssues} run(s) with evidence gaps` },
  ];
  $("dash-kpis").innerHTML = kpis
    .map(
      (k) => `
      <div class="kpi-card">
        <div class="kpi-label">${esc(k.label)}</div>
        <div class="kpi-value" ${k.cls || ""}>${esc(k.value)}</div>
        <div class="kpi-sub">${esc(k.sub)}</div>
      </div>`
    )
    .join("");

  $("chart-readiness").innerHTML = renderDonut(
    [
      { label: "GO", value: d.go_count, color: "#059669" },
      { label: "CONDITIONAL GO", value: d.conditional_go_count, color: "#d97706" },
      { label: "NO-GO", value: d.no_go_count, color: "#dc2626" },
    ],
    d.total_assessments,
    "Assessments"
  );

  const gateItems = (d.gate_evaluation_summary || []).map((g) => ({
    label: g.name,
    shortLabel: g.id.replace("_", " "),
    total: (g.PASS || 0) + (g.FAIL || 0) + (g.CONDITIONAL || 0) + (g.UNCONFIRMED || 0),
    displayValue: `${g.PASS || 0}P / ${(g.FAIL || 0) + (g.UNCONFIRMED || 0)}F`,
    segments: [
      { label: "PASS", value: g.PASS || 0, color: "#059669" },
      { label: "CONDITIONAL", value: g.CONDITIONAL || 0, color: "#d97706" },
      { label: "FAIL/UNCONFIRMED", value: (g.FAIL || 0) + (g.UNCONFIRMED || 0), color: "#dc2626" },
    ],
  }));
  $("chart-gates").innerHTML = renderBarList(gateItems, "No gate evaluations recorded yet.");

  const ts = d.test_execution_stats || {};
  $("chart-tests").innerHTML = ts.executed
    ? `
      <div class="kpi-value" style="margin-bottom:8px">${ts.pass_rate ?? "—"}% <span class="small muted" style="font-weight:500">aggregate pass rate</span></div>
      ${renderBarList([
        { label: "Executed", value: ts.executed, color: "#2563eb" },
        { label: "Passed", value: ts.passed, color: "#059669" },
        { label: "Failed", value: ts.failed, color: "#dc2626" },
      ])}`
    : '<div class="muted small">No test executions aggregated yet.</div>';

  const defEntries = Object.entries(d.defect_severity_distribution || {}).map(([sev, val]) => ({
    label: sev,
    value: val,
    color: sev.toLowerCase() === "critical" ? "#dc2626" : sev.toLowerCase() === "high" ? "#d97706" : "#64748b",
  }));
  $("chart-defects").innerHTML = renderBarList(defEntries, "No open defects aggregated yet.");

  const sec = d.security_findings_distribution || {};
  $("chart-security").innerHTML =
    sec.blocking + sec.waived + sec.non_blocking > 0
      ? renderBarList([
          { label: "Blocking", value: sec.blocking || 0, color: "#dc2626" },
          { label: "Waived (Exception)", value: sec.waived || 0, color: "#d97706" },
          { label: "Non-Blocking", value: sec.non_blocking || 0, color: "#64748b" },
        ])
      : '<div class="muted small">No security findings aggregated yet.</div>';

  const recent = d.recent_activity || [];
  $("dash-recent-table").innerHTML = recent.length
    ? `<table>
        <thead><tr><th>Assessment ID</th><th>Release</th><th>Build</th><th>Environment</th><th>Recommendation</th><th>Blockers</th><th>Confidence</th><th>Human Sign-Off</th><th>Date (UTC)</th></tr></thead>
        <tbody>${recent
          .map(
            (r) => `<tr class="clickable" data-open-aid="${esc(r.assessment_id)}">
              <td class="mono">${esc(r.assessment_id)}</td>
              <td><strong>${esc(r.release_id)}</strong></td>
              <td class="mono">${esc(r.build_id)}</td>
              <td>${esc(r.environment || "—")}</td>
              <td>${badge(r.recommendation)}${r.is_stale ? ' ' + badge("HISTORICAL (STALE)") : ""}</td>
              <td>${esc(r.blockers_count)}</td>
              <td>${esc(r.confidence || "—")}</td>
              <td>${r.human_decision ? badge(r.human_decision) : '<span class="muted small">Pending</span>'}</td>
              <td class="mono muted">${esc(r.created_at)}</td>
            </tr>`
          )
          .join("")}</tbody>
      </table>`
    : '<div class="muted small">No assessments stored yet. Open <strong>Release Workspace</strong> to load evidence or evaluate a release.</div>';

  $("dash-recent-table").querySelectorAll("[data-open-aid]").forEach((row) => {
    row.onclick = () => openAssessmentDetail(row.dataset.openAid, "decision");
  });
}

/* ---------- 2. Release Workspace & Chat ---------- */
function renderWorkspace(s) {
  if (!s) return;
  const rel = s.release || {};
  $("ws-thread-id").textContent = "Thread: " + (s.thread_id || state.tid || "");
  const statusDisplay = s.readiness_status === "STALE_REASSESSMENT_REQUIRED"
    ? "STALE — REASSESSMENT REQUIRED"
    : (s.readiness_status || "AWAITING_INFORMATION");
  $("ws-status-badge").className = "badge " + badgeClass(s.recommendation || s.readiness_status);
  $("ws-status-badge").textContent = statusDisplay;

  const ev = s.evidence || {};
  const inv = state.evidenceInventory || {};
  const items = [
    { label: "Test Results", status: ev.tests?.status || inv.tests?.validation?.status || (inv.tests?.count ? "uploaded" : "missing") },
    { label: "Defects", status: ev.defects?.status || inv.defects?.validation?.status || (inv.defects?.count ? "uploaded" : "missing") },
    { label: "Security Findings", status: ev.security?.status || inv.security?.validation?.status || (inv.security?.count ? "uploaded" : "missing") },
    { label: "Release Checklist", status: rel.checklist ? "ok" : "missing" },
  ];
  const doneCount = items.filter((i) => ["ok", "uploaded"].includes(i.status)).length;
  const pct = Math.round((doneCount / items.length) * 100);
  const evReadyCount = ["tests", "defects", "security"].filter((k) => (ev[k]?.status || inv[k]?.validation?.status) === "ok" || inv[k]?.count > 0).length;
  $("nav-ev-pill").textContent = `${evReadyCount}/3`;

  $("ws-completeness").innerHTML = `
    <div style="display:flex;justify-content:space-between;margin-bottom:6px">
      <span class="small"><strong>Evidence &amp; Scope Completeness</strong></span>
      <span class="mono">${pct}%</span>
    </div>
    <div class="progress-track" style="margin-bottom:12px"><div class="progress-fill" style="width:${pct}%"></div></div>
    <div class="form-grid">
      ${items.map((i) => `<div><div class="muted small">${esc(i.label)}</div>${badge(i.status.toUpperCase())}</div>`).join("")}
    </div>
    ${s.readiness_status === "STALE_REASSESSMENT_REQUIRED" ? `<div class="alert alert-warn" style="margin-top:12px;margin-bottom:0"><strong>STALE — REASSESSMENT REQUIRED:</strong> ${esc(s.stale_reason || "Underlying evidence or policy changed.")}${s.previous_assessment?.assessment_id ? ` Previous assessment <span class="mono">${esc(s.previous_assessment.assessment_id)}</span> (${esc(s.previous_assessment.recommendation)}) is archived as historical/stale.` : ""}</div>` : ""}
    ${s.readiness_status === "ERROR" ? `<div class="alert alert-error" style="margin-top:12px;margin-bottom:0"><strong>ERROR:</strong> ${esc(s.error_message || "Assessment failed.")} No current recommendation is active.</div>` : ""}
    ${s.evidence_refresh ? `<div class="alert alert-warn" style="margin-top:12px;margin-bottom:0">${esc(s.evidence_refresh)}</div>` : ""}
    ${(s.missing_fields || []).length ? `<div class="alert alert-info" style="margin-top:12px;margin-bottom:0">Missing required inputs: <strong>${esc(s.missing_fields.join(", "))}</strong></div>` : ""}
  `;

  const msgs = s.messages || [];
  $("ws-chat-log").innerHTML = msgs.length
    ? msgs.map((m) => `<div class="chat-msg ${m.role === "user" ? "user" : "assistant"}">${esc(m.content)}</div>`).join("")
    : '<div class="muted small">No messages in this thread yet. Enter release details or ask the agent to assess readiness.</div>';
  $("ws-chat-log").scrollTop = $("ws-chat-log").scrollHeight;
}

/* ---------- 3. Evidence Management ---------- */
async function refreshEvidenceInventory() {
  if (!state.tid) return;
  try {
    const f = getFormFields();
    const q = new URLSearchParams();
    if (f.release_id) q.set("release_id", f.release_id);
    if (f.build_id) q.set("build_id", f.build_id);
    state.evidenceInventory = await api(`/api/threads/${state.tid}/evidence?${q.toString()}`);
    renderEvidence();
    renderWorkspace(state.liveState);
  } catch (e) {
    showError(e.message);
  }
}

function renderEvidence() {
  const inv = state.evidenceInventory || {};
  $("evidence-zones").innerHTML = UPLOAD_SPECS.map((spec) => {
    const info = inv[spec.kind] || { files: [], count: 0, validation: null };
    const v = info.validation;
    const statusLabel = v ? v.status.toUpperCase() : info.count ? "UPLOADED" : "MISSING";
    return `
      <div class="card" style="margin-bottom:0">
        <div class="card-header">
          <div>
            <strong>${esc(spec.title)}</strong>
            <div class="muted small">Formats: ${esc(spec.formats)}</div>
          </div>
          ${badge(statusLabel)}
        </div>
        <div class="dropzone" data-kind="${spec.kind}">
          <input type="file" id="up-${spec.kind}" accept="${spec.accept}">
          <div><strong>Drop file here</strong> or <span style="color:var(--primary)">browse</span></div>
          <div class="muted small" style="margin-top:4px">Schema: <span class="mono">${esc(spec.cols)}</span></div>
        </div>
        <div style="margin-top:10px">
          ${info.files.length
            ? info.files
                .map(
                  (f) => `
                  <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px 0;border-bottom:1px solid var(--border)">
                    <div>
                      <span class="mono"><strong>${esc(f.name)}</strong></span>
                      ${badge(f.format, "badge-neutral")}
                      <div class="muted small">${f.size_bytes} B &middot; uploaded ${esc(f.uploaded_at)}</div>
                    </div>
                    <button class="btn btn-danger-ghost" data-del-kind="${spec.kind}" data-del-file="${esc(f.name)}">Remove</button>
                  </div>`
                )
                .join("")
            : '<div class="muted small">No files uploaded for this category.</div>'}
        </div>
      </div>`;
  }).join("");

  document.querySelectorAll(".dropzone").forEach((dz) => {
    const kind = dz.dataset.kind;
    const input = $("up-" + kind);
    dz.onclick = () => input.click();
    dz.ondragover = (e) => {
      e.preventDefault();
      dz.classList.add("dragover");
    };
    dz.ondragleave = () => dz.classList.remove("dragover");
    dz.ondrop = (e) => {
      e.preventDefault();
      dz.classList.remove("dragover");
      if (e.dataTransfer.files[0]) uploadEvidenceFile(kind, e.dataTransfer.files[0]);
    };
    input.onchange = () => {
      if (input.files[0]) uploadEvidenceFile(kind, input.files[0]);
    };
  });

  document.querySelectorAll("[data-del-file]").forEach((btn) => {
    btn.onclick = () => deleteEvidenceFile(btn.dataset.delKind, btn.dataset.delFile);
  });

  const diagRows = ["tests", "defects", "security"]
    .map((k) => {
      const v = inv[k]?.validation;
      if (!v) return "";
      const ts = v.timestamps ? Object.entries(v.timestamps).map(([tk, tv]) => `${tk}: ${tv}`).join(", ") : "—";
      return `<tr>
        <td><strong>${esc(k.toUpperCase())}</strong></td>
        <td>${badge(v.status.toUpperCase())}</td>
        <td class="mono">${v.matching_rows}</td>
        <td class="mono">${v.excluded_rows}</td>
        <td class="mono">${esc(ts || "—")}</td>
        <td>${v.issues.length ? `<ul style="margin:0;padding-left:16px">${v.issues.map((i) => `<li class="small">${esc(i)}</li>`).join("")}</ul>` : '<span class="muted small">No validation errors</span>'}</td>
      </tr>`;
    })
    .filter(Boolean)
    .join("");

  $("evidence-diagnostics").innerHTML = diagRows
    ? `<div class="table-wrap"><table><thead><tr><th>Artifact</th><th>Status</th><th>Matching Rows</th><th>Excluded (Other Build)</th><th>Timestamps</th><th>Validation Errors / Notes</th></tr></thead><tbody>${diagRows}</tbody></table></div>`
    : '<div class="muted small">Enter Release ID and Build ID in Release Workspace to validate uploaded files against target scope.</div>';
}

async function uploadEvidenceFile(kind, file) {
  showError("");
  exitHistoricalMode();
  const fd = new FormData();
  fd.append("thread_id", state.tid);
  fd.append("kind", kind);
  fd.append("file", file);
  const f = getFormFields();
  if (f.release_id) fd.append("release_id", f.release_id);
  if (f.build_id) fd.append("build_id", f.build_id);
  try {
    const res = await api("/api/upload", { method: "POST", body: fd });
    updateChecklists(res.checklists);
    if (res.state) state.liveState = res.state;
    state.evidenceInventory = res.evidence_inventory;
    renderAllAssessmentViews();
    loadDashboard();
  } catch (e) {
    showError(`Upload error (${kind}): ${e.message}`);
  }
}

async function deleteEvidenceFile(kind, filename) {
  showError("");
  exitHistoricalMode();
  try {
    const res = await api(`/api/threads/${state.tid}/evidence/${kind}/${encodeURIComponent(filename)}`, { method: "DELETE" });
    updateChecklists(res.checklists);
    if (res.state) state.liveState = res.state;
    state.evidenceInventory = res.evidence_inventory;
    renderAllAssessmentViews();
    loadDashboard();
  } catch (e) {
    showError(e.message);
  }
}

/* ---------- 4. Test Analysis ---------- */
function renderTests(a) {
  const tm = a?.test_metrics;
  const gates = a?.gate_results || [];
  const gRate = gates.find((g) => g.id === "G4_PASS_RATE");
  const gFresh = gates.find((g) => g.id === "G2_EVIDENCE_FRESH");
  const gExec = gates.find((g) => g.id === "G3_TEST_EXECUTION");

  if (!tm) {
    $("tests-kpis").innerHTML = '<div class="kpi-card"><div class="kpi-label">Test Analysis</div><div class="kpi-value">Not Evaluated</div><div class="kpi-sub">Run an assessment in Release Workspace</div></div>';
    $("tests-alerts").innerHTML = "";
    $("tests-chart").innerHTML = '<div class="muted small">No test evaluation data yet.</div>';
    $("tests-policy-box").innerHTML = '<div class="muted small">Policy thresholds appear after retrieval.</div>';
    $("tests-table").innerHTML = "";
    return;
  }

  const ov = tm.overall || {};
  const gateStatus = [gExec, gFresh, gRate].some((g) => g && g.status === "FAIL")
    ? (gFresh?.display_status === "STALE EVIDENCE" ? "STALE EVIDENCE" : "FAIL")
    : gRate?.status || "NOT EVALUATED";

  $("tests-kpis").innerHTML = [
    { label: "Total Executed (Fresh)", value: ov.executed ?? 0 },
    { label: "Passed Tests", value: ov.passed ?? 0 },
    { label: "Failed Tests", value: ov.failed ?? 0 },
    { label: "Pass Percentage", value: ov.pass_rate !== null && ov.pass_rate !== undefined ? `${ov.pass_rate}%` : "N/A (0 executed)" },
    { label: "Test Gate Result", value: badge(gateStatus) },
    { label: "Stale Suites", value: (tm.stale_suites || []).length },
  ]
    .map((k) => `<div class="kpi-card"><div class="kpi-label">${esc(k.label)}</div><div class="kpi-value">${k.value}</div></div>`)
    .join("");

  const alerts = [];
  if (ov.executed === 0) {
    alerts.push('<div class="alert alert-error"><strong>Zero Executed Tests:</strong> Pass rate cannot be computed without division by zero. Zero executed tests fail mandatory test gates.</div>');
  }
  if ((tm.stale_suites || []).length) {
    alerts.push(`<div class="alert alert-error"><strong>Stale Evidence Detected:</strong> ${tm.stale_suites.map((s) => `${esc(s.suite)} (${s.age_hours}h old)`).join(", ")} exceeded policy freshness window and were excluded from pass-rate calculation.</div>`);
  }
  $("tests-alerts").innerHTML = alerts.join("");

  const suites = tm.suites || [];
  $("tests-chart").innerHTML = renderBarList(
    suites.map((s) => ({
      label: s.suite,
      value: s.pass_rate ?? 0,
      displayValue: s.pass_rate !== null ? `${s.pass_rate}%` : "0 exec",
      color: s.fresh === false || s.executed === 0 ? "#dc2626" : "#059669",
    })),
    "No test suite rows found for this release/build."
  );

  const P = a.policy_params || {};
  $("tests-policy-box").innerHTML = `
    <div class="legend-list">
      <div class="legend-row"><span class="muted">Evaluation Timestamp (as_of)</span><span class="mono">${esc(tm.as_of)}</span></div>
      <div class="legend-row"><span class="muted">Minimum Pass Rate</span><strong>${P.min_pass_rate != null ? P.min_pass_rate + "%" : "Details to be confirmed"}</strong></div>
      <div class="legend-row"><span class="muted">Max Evidence Age</span><strong>${P.max_evidence_age_hours != null ? P.max_evidence_age_hours + " hours" : "Details to be confirmed"}</strong></div>
      <div class="legend-row"><span class="muted">Required Suites</span><strong>${P.required_suites ? esc(P.required_suites.join(", ")) : "Details to be confirmed"}</strong></div>
    </div>`;

  $("tests-table").innerHTML = suites.length
    ? `<table>
        <thead><tr><th>Suite</th><th>Run At (UTC)</th><th>Executed</th><th>Passed</th><th>Failed</th><th>Pass Rate</th><th>Age</th><th>Freshness</th><th>Source Ref</th></tr></thead>
        <tbody>${suites
          .map(
            (s) => `<tr>
              <td><strong>${esc(s.suite)}</strong></td>
              <td class="mono">${esc(s.run_at)}</td>
              <td class="mono">${s.executed}</td>
              <td class="mono">${s.passed}</td>
              <td class="mono">${s.failed}</td>
              <td class="mono">${s.pass_rate !== null ? s.pass_rate + "%" : "N/A"}</td>
              <td class="mono">${s.age_hours}h</td>
              <td>${s.fresh === false ? badge("STALE EVIDENCE", "badge-fail") : s.fresh === true ? badge("FRESH", "badge-pass") : badge("UNCONFIRMED")}</td>
              <td class="mono muted">${esc(s.ref)}</td>
            </tr>`
          )
          .join("")}</tbody>
      </table>`
    : '<div class="muted small">No usable test suite rows for the selected release/build.</div>';
}

/* ---------- 5. Defect Analysis ---------- */
function renderDefects(a) {
  const df = a?.defect_analysis;
  if (!df) {
    $("defects-kpis").innerHTML = '<div class="kpi-card"><div class="kpi-label">Defect Analysis</div><div class="kpi-value">Not Evaluated</div></div>';
    $("defects-chart").innerHTML = "";
    $("defects-blocking").innerHTML = "";
    $("defects-table").innerHTML = "";
    return;
  }

  const bySev = df.by_severity_total || {};
  const countSev = (name) => Object.entries(bySev).filter(([k]) => k.toLowerCase() === name).reduce((acc, [, v]) => acc + v.total, 0);

  $("defects-kpis").innerHTML = [
    { label: "Total Defects", value: df.total },
    { label: "Critical", value: countSev("critical") },
    { label: "High", value: countSev("high") },
    { label: "Medium", value: countSev("medium") },
    { label: "Low", value: countSev("low") },
    { label: "Open / Unresolved", value: df.open_count ?? 0 },
    { label: "Resolved / Closed", value: df.resolved_count ?? 0 },
    { label: "Blocking Defects", value: (df.blocking || []).length, cls: (df.blocking || []).length ? "style='color:var(--nogo)'" : "" },
  ]
    .map((k) => `<div class="kpi-card"><div class="kpi-label">${esc(k.label)}</div><div class="kpi-value" ${k.cls || ""}>${esc(k.value)}</div></div>`)
    .join("");

  $("defects-chart").innerHTML = renderBarList(
    Object.entries(bySev).map(([sev, b]) => ({
      label: sev,
      total: b.total,
      displayValue: `${b.open} open / ${b.resolved} closed`,
      segments: [
        { label: "Open", value: b.open, color: b.blocking ? "#dc2626" : "#d97706" },
        { label: "Resolved", value: b.resolved, color: "#059669" },
      ],
    })),
    "No defects found for this release/build."
  );

  $("defects-blocking").innerHTML = (df.blocking || []).length
    ? `<ul style="margin:0;padding-left:18px">${df.blocking
        .map(
          (d) => `<li style="margin-bottom:6px">
            <strong>${esc(d.defect_id)}</strong> ${badge(d.severity, "badge-fail")} ${badge(d.status, "badge-neutral")}
            &mdash; Component: <strong>${esc(d.component || "—")}</strong>
            <span class="mono muted">(${esc(d.ref)})</span>
          </li>`
        )
        .join("")}</ul>`
    : `<div class="muted small">${df.severities_confirmed ? "No open release-blocking defects detected." : "Blocking defect severity policy: Details to be confirmed."}</div>`;

  const all = df.all_defects || [];
  $("defects-table").innerHTML = all.length
    ? `<table>
        <thead><tr><th>Defect ID</th><th>Release / Build</th><th>Severity</th><th>Status</th><th>Component</th><th>Blocking?</th><th>Source Ref</th></tr></thead>
        <tbody>${all
          .map(
            (d) => `<tr>
              <td class="mono"><strong>${esc(d.defect_id)}</strong></td>
              <td class="mono">${esc(d.release_id)} / ${esc(d.build_id)}</td>
              <td>${badge(d.severity, d.is_blocking ? "badge-fail" : "badge-neutral")}</td>
              <td>${esc(d.status)}</td>
              <td>${esc(d.component || "—")}</td>
              <td>${d.is_blocking ? badge("BLOCKING", "badge-fail") : badge("NON-BLOCKING", "badge-neutral")}</td>
              <td class="mono muted">${esc(d.ref)}</td>
            </tr>`
          )
          .join("")}</tbody>
      </table>`
    : '<div class="muted small">No defect records loaded for the selected release/build.</div>';
}

/* ---------- 6. Security Analysis ---------- */
function renderSecurity(a) {
  const sc = a?.security_analysis;
  if (!sc) {
    $("security-kpis").innerHTML = '<div class="kpi-card"><div class="kpi-label">Security Analysis</div><div class="kpi-value">Not Evaluated</div></div>';
    $("security-policy").innerHTML = "";
    $("security-summary").innerHTML = "";
    $("security-table").innerHTML = "";
    return;
  }

  const es = sc.exception_summary || {};
  $("security-kpis").innerHTML = [
    { label: "Total Findings", value: sc.total },
    { label: "Blocking (Unresolved)", value: (sc.blocking || []).length, cls: (sc.blocking || []).length ? "style='color:var(--nogo)'" : "" },
    { label: "Approved Valid Exceptions", value: es.approved_valid || 0 },
    { label: "Expired Exceptions", value: es.expired || 0 },
    { label: "Unapproved / Ineligible", value: (es.unapproved || 0) + (es.policy_forbidden || 0) + (es.ineligible_severity || 0) + (es.invalid_expiry || 0) },
  ]
    .map((k) => `<div class="kpi-card"><div class="kpi-label">${esc(k.label)}</div><div class="kpi-value" ${k.cls || ""}>${esc(k.value)}</div></div>`)
    .join("");

  const P = a.policy_params || {};
  $("security-policy").innerHTML = `
    <div class="legend-list">
      <div class="legend-row"><span class="muted">Blocking Severities</span><strong>${P.security_blocking_severities ? esc(P.security_blocking_severities.join(", ")) : "Details to be confirmed"}</strong></div>
      <div class="legend-row"><span class="muted">Exceptions Permitted</span><strong>${P.security_exceptions_permitted === true ? "Yes" : P.security_exceptions_permitted === false ? "No" : "Details to be confirmed"}</strong></div>
      <div class="legend-row"><span class="muted">Exception-Eligible Severities</span><strong>${P.security_exception_severities ? esc(P.security_exception_severities.join(", ")) : "Details to be confirmed"}</strong></div>
    </div>`;

  const items = [...(sc.blocking || []).map((f) => ({ ...f, kind: "Blocking" })), ...(sc.waived || []).map((f) => ({ ...f, kind: "Waived" }))];
  $("security-summary").innerHTML = items.length
    ? `<ul style="margin:0;padding-left:18px">${items
        .map(
          (f) => `<li style="margin-bottom:6px">
            <strong>${esc(f.finding_id)}</strong> ${badge(f.severity, f.kind === "Blocking" ? "badge-fail" : "badge-cond")}
            &mdash; ${esc(f.reason)}
          </li>`
        )
        .join("")}</ul>`
    : '<div class="muted small">No blocking or waived security findings.</div>';

  const all = sc.all_findings || [];
  $("security-table").innerHTML = all.length
    ? `<table>
        <thead><tr><th>Finding ID</th><th>Release</th><th>Severity</th><th>Approved?</th><th>Expires On</th><th>Exception Status</th><th>Reason</th><th>Source Ref</th></tr></thead>
        <tbody>${all
          .map(
            (f) => `<tr>
              <td class="mono"><strong>${esc(f.finding_id)}</strong></td>
              <td class="mono">${esc(f.release_id)}</td>
              <td>${badge(f.severity, f.exception_status === "approved_valid" ? "badge-cond" : f.exception_status === "non_blocking" ? "badge-neutral" : "badge-fail")}</td>
              <td>${esc(String(f.exception_approved))}</td>
              <td class="mono">${esc(f.expires_on || "—")}</td>
              <td>${badge(f.exception_status.toUpperCase())}</td>
              <td class="small">${esc(f.reason)}</td>
              <td class="mono muted">${esc(f.ref)}</td>
            </tr>`
          )
          .join("")}</tbody>
      </table>`
    : '<div class="muted small">Zero security findings in validated scan report.</div>';
}

/* ---------- 7. Mandatory Release Gates ---------- */
function renderGates(a) {
  const gates = a?.gate_results && a.gate_results.length ? a.gate_results : null;
  if (!gates) {
    $("nav-gates-pill").textContent = "—";
    $("gates-summary-label").textContent = "Not evaluated yet";
    $("gates-table").innerHTML = `<table>
      <thead><tr><th>Gate</th><th>Status</th><th>Evidence Reference</th><th>Reason</th><th>Missing Requirements</th><th>Policy Reference</th></tr></thead>
      <tbody>${DEFAULT_GATES.map(
        (g) => `<tr>
          <td><strong>${esc(g.name)}</strong><div class="mono muted">${esc(g.id)}</div></td>
          <td>${badge("NOT EVALUATED")}</td>
          <td class="muted">—</td>
          <td class="muted">Run assessment to evaluate this mandatory gate.</td>
          <td class="muted">—</td>
          <td class="muted">—</td>
        </tr>`
      ).join("")}</tbody></table>`;
    return;
  }

  const passCount = gates.filter((g) => g.status === "PASS").length;
  $("nav-gates-pill").textContent = `${passCount}/${gates.length}`;
  $("gates-summary-label").textContent = `${passCount} of ${gates.length} mandatory gates passed`;

  $("gates-table").innerHTML = `<table>
    <thead><tr><th>Gate</th><th>Evaluation Status</th><th>Evidence Reference</th><th>Reason</th><th>Missing Requirements</th><th>Applicable Policy Reference</th></tr></thead>
    <tbody>${gates
      .map(
        (g) => `<tr>
          <td><strong>${esc(g.name)}</strong><div class="mono muted">${esc(g.id)}</div></td>
          <td>${badge(g.display_status || g.status)}</td>
          <td class="mono small">${g.evidence_refs?.length ? esc(g.evidence_refs.join(", ")) : '<span class="muted">—</span>'}</td>
          <td>${esc(g.reason)}</td>
          <td>${g.missing_requirements?.length ? `<ul style="margin:0;padding-left:16px">${g.missing_requirements.map((m) => `<li class="small">${esc(m)}</li>`).join("")}</ul>` : '<span class="muted small">None</span>'}</td>
          <td class="mono small">${g.policy_refs?.length ? esc(g.policy_refs.join("; ")) : '<span class="muted">Details to be confirmed</span>'}</td>
        </tr>`
      )
      .join("")}</tbody>
  </table>`;
}

/* ---------- 8. AI Decision Support & Policy Q&A ---------- */
function renderDecision(a) {
  if (!a || !a.recommendation) {
    const rs = a?.readiness_status;
    const prev = a?.previous_assessment;
    if (rs === "STALE_REASSESSMENT_REQUIRED") {
      $("decision-banner").innerHTML = `
        <div class="rec-banner CONDITIONAL-GO">
          <div>
            <div class="small muted" style="text-transform:uppercase;letter-spacing:.05em;font-weight:600">Evaluation Invalidated — Reassessment Required</div>
            <div class="rec-verdict" style="color:var(--cond)">STALE — REASSESSMENT REQUIRED</div>
            <div class="small">${esc(a.stale_reason || "Underlying evidence or applicable policy changed since the last evaluation.")}</div>
          </div>
          <div>
            <button class="btn btn-primary" id="reassess-stale-btn">Reassess Release Now</button>
          </div>
        </div>`;
      if ($("reassess-stale-btn")) {
        $("reassess-stale-btn").onclick = () => runAssessment("Reassess after evidence/policy change");
      }
      $("dec-confidence-badge").className = "badge badge-cond";
      $("dec-confidence-badge").textContent = "STALE";
      $("decision-explanation").innerHTML = `
        <div class="alert alert-warn">The previous recommendation is no longer current because underlying evidence, release scope, or policy documents changed. Run a fresh assessment before making any release decision.</div>
        ${prev ? `<div class="card" style="background:var(--surface-subtle);margin-bottom:0">
          <div class="small muted"><strong>Historical / Stale Reference (Not Current)</strong></div>
          <div class="small" style="margin-top:4px">Previous Assessment: <span class="mono">${esc(prev.assessment_id || "—")}</span> &middot; Prior Result: ${badge(prev.recommendation)} ${badge("HISTORICAL (STALE)")}</div>
          <div class="small muted" style="margin-top:4px">Release ${esc(prev.release_id)} / Build ${esc(prev.build_id)} &middot; Reason: ${esc(prev.stale_reason || a.stale_reason || "")}</div>
        </div>` : ""}`;
      $("human-decision-panel").innerHTML = '<div class="muted small">Reassess the release first before recording a new release manager decision.</div>';
      $("decision-policy").innerHTML = "";
      $("decision-evidence").innerHTML = "";
      return;
    }

    if (rs === "ERROR") {
      $("decision-banner").innerHTML = `
        <div class="rec-banner NO-GO">
          <div>
            <div class="small muted" style="text-transform:uppercase;letter-spacing:.05em;font-weight:600">Assessment Failed</div>
            <div class="rec-verdict" style="color:var(--nogo)">ERROR</div>
            <div class="small">${esc(a.error_message || "An error occurred during assessment. No current recommendation was produced.")}</div>
          </div>
          <div style="text-align:right">
            <div class="mono"><strong>No active Assessment ID</strong></div>
            <div class="small muted">Deployment triggered: <strong>false</strong></div>
          </div>
        </div>`;
      $("dec-confidence-badge").className = "badge badge-fail";
      $("dec-confidence-badge").textContent = "ERROR";
      $("decision-explanation").innerHTML = `
        <div class="alert alert-error">The latest assessment attempt failed: <strong>${esc(a.error_message || "Unknown error")}</strong>. Prior recommendations are not presented as current results.</div>
        ${prev?.assessment_id ? `<div class="muted small">Previous completed assessment <span class="mono">${esc(prev.assessment_id)}</span> (${esc(prev.recommendation)}) remains preserved in <strong>Assessment History</strong>.</div>` : ""}`;
      $("human-decision-panel").innerHTML = '<div class="muted small">Resolve the assessment error and run a valid assessment before recording sign-off.</div>';
      $("decision-policy").innerHTML = "";
      $("decision-evidence").innerHTML = "";
      return;
    }

    $("decision-banner").innerHTML = `
      <div class="rec-banner AWAITING">
        <div>
          <div class="rec-verdict">AWAITING ASSESSMENT</div>
          <div class="muted small">Provide Release ID, Build ID, Environment, Checklist, and Evidence in Release Workspace to generate an advisory recommendation.</div>
        </div>
      </div>`;
    $("dec-confidence-badge").className = "badge badge-neutral";
    $("dec-confidence-badge").textContent = "—";
    $("decision-explanation").innerHTML = '<div class="muted small">No evaluated assessment active.</div>';
    $("human-decision-panel").innerHTML = '<div class="muted small">Run or open an assessment to record a human release manager decision.</div>';
    $("decision-policy").innerHTML = "";
    $("decision-evidence").innerHTML = "";
    return;
  }

  const rec = a.recommendation;
  const cls = rec.replace(/\s+/g, "-");
  const rel = a.release || a;
  const aid = a.assessment_id || a.assessment?.assessment_id || "—";
  const conf = a.confidence || {};
  const exp = a.explanation || {};

  $("decision-banner").innerHTML = `
    <div class="rec-banner ${esc(cls)}">
      <div>
        <div class="small muted" style="text-transform:uppercase;letter-spacing:.05em;font-weight:600">AI Advisory Recommendation (Non-Deploying)</div>
        <div class="rec-verdict">${esc(rec)}</div>
        <div class="small">Release <strong>${esc(rel.release_id)}</strong> &middot; Build <strong class="mono">${esc(rel.build_id)}</strong> &middot; ${esc(rel.environment)} &middot; ${esc(rel.checklist)}</div>
      </div>
      <div style="text-align:right">
        <div class="mono"><strong>${esc(aid)}</strong></div>
        <div class="small muted">Evaluated as of ${esc(a.as_of_used || a.as_of || "—")} UTC</div>
        <div class="small muted">Deployment triggered: <strong>false</strong></div>
      </div>
    </div>`;

  $("dec-confidence-badge").className = "badge " + (conf.level === "HIGH" ? "badge-pass" : conf.level === "MEDIUM" ? "badge-cond" : "badge-fail");
  $("dec-confidence-badge").textContent = `Confidence: ${conf.level || "LOW"}`;

  $("decision-explanation").innerHTML = `
    <p style="margin-top:0"><strong>${esc(exp.summary || "")}</strong></p>
    ${(conf.reasons || []).length ? `<div class="small muted" style="margin-bottom:10px">Confidence factors: ${esc(conf.reasons.join("; "))}</div>` : ""}
    <div class="small"><strong>Evaluation Reasons</strong></div>
    <ul style="margin:6px 0 12px;padding-left:18px">${(exp.reasons || []).map((r) => `<li class="small">${esc(r)}</li>`).join("")}</ul>
    ${(a.evidence_issues || []).length ? `<div class="small"><strong>Missing / Stale / Evidence Warnings</strong></div><ul style="margin:6px 0 12px;padding-left:18px">${a.evidence_issues.map((i) => `<li class="small" style="color:var(--nogo)">${esc(i)}</li>`).join("")}</ul>` : ""}
    <div class="advisory-chip">${esc(exp.advisory_boundary || "Advisory only. A human release manager owns the final decision.")}</div>
  `;

  const hd = a.human_decision;
  $("human-decision-panel").innerHTML = `
    ${hd
      ? `<div class="alert alert-info" style="margin-bottom:12px">
          <strong>Recorded Human Decision:</strong> ${badge(hd.decision)}<br>
          <span class="small">Reviewer: <strong>${esc(hd.reviewer)}</strong> &middot; ${esc(hd.decided_at)}</span>
          ${hd.notes ? `<div class="small muted" style="margin-top:4px">${esc(hd.notes)}</div>` : ""}
        </div>`
      : '<div class="muted small" style="margin-bottom:10px">No human release manager decision logged for this assessment yet.</div>'}
    <div class="form-grid" style="grid-template-columns:1fr 1fr">
      <div class="field"><label for="hd-reviewer">Release Manager Name *</label><input id="hd-reviewer" placeholder="e.g. Priya Sharma"></div>
      <div class="field">
        <label for="hd-decision">Final Human Decision *</label>
        <select id="hd-decision">
          <option value="APPROVED_FOR_RELEASE">APPROVED_FOR_RELEASE</option>
          <option value="HOLD_RELEASE">HOLD_RELEASE</option>
          <option value="DEFERRED">DEFERRED</option>
        </select>
      </div>
    </div>
    <div class="field" style="margin-top:8px"><label for="hd-notes">Governance Notes</label><input id="hd-notes" placeholder="Decision rationale or exception sign-off note..."></div>
    <div class="btn-row" style="margin-top:10px">
      <button class="btn btn-secondary" id="hd-submit-btn">Record Human Sign-Off (No Auto-Deploy)</button>
    </div>
    <div id="hd-msg" class="small muted" style="margin-top:6px"></div>
  `;
  $("hd-submit-btn").onclick = () => submitHumanDecision(aid);

  const refs = a.policy_refs || a.policy_references || [];
  const ret = a.retrieval || {};
  $("decision-policy").innerHTML = `
    ${refs.length
      ? `<ul style="margin:0 0 12px;padding-left:18px">${refs
          .map((p) => `<li class="small" style="margin-bottom:4px"><span class="mono">${esc(p.source)}${p.page ? " p" + p.page : ""} &sect;${esc(p.section || "—")} ${esc(p.clause || "")}</span> &mdash; ${esc(p.text)}</li>`)
          .join("")}</ul>`
      : '<div class="muted small" style="margin-bottom:10px">No applicable policy clauses matched; missing parameters marked Details to be confirmed.</div>'}
    <div class="small muted" style="margin-bottom:6px"><strong>Retrieval Grading &amp; Bounded Rewrites:</strong> ${esc((ret.history || []).map((h) => `${h.mode} (${h.grade})`).join(" -> ") || "—")}</div>
    <div class="trace-flow">${(a.trace || []).map((t) => `<span class="trace-node">${esc(t)}</span>`).join("")}</div>
  `;

  const adv = a.advisory;
  const evRefs = a.evidence_references || [];
  $("decision-evidence").innerHTML = `
    ${adv && adv.score !== null
      ? `<div class="alert alert-info" style="margin-bottom:12px">
          <strong>Advisory Score (Non-Binding): ${adv.score}%</strong><br>
          <span class="small">${adv.indicators.map((i) => `${esc(i.label)}: ${i.met ? "Met" : "Not Met"}`).join(" | ")}</span>
        </div>`
      : ""}
    <div class="small"><strong>Supporting Evidence References (${evRefs.length})</strong></div>
    ${evRefs.length
      ? `<ul style="margin:6px 0 0;padding-left:18px;max-height:200px;overflow:auto">${evRefs
          .map((r) => `<li class="small"><span class="mono">${esc(r.kind)}: ${esc(r.ref)}</span> &mdash; ${esc(r.detail)}</li>`)
          .join("")}</ul>`
      : '<div class="muted small" style="margin-top:6px">No valid evidence rows referenced.</div>'}
  `;
}

async function submitHumanDecision(aid) {
  if (!aid || aid === "—") return;
  try {
    const res = await postJson(`/api/assessments/${encodeURIComponent(aid)}/human-decision`, {
      reviewer: $("hd-reviewer").value.trim(),
      decision: $("hd-decision").value,
      notes: $("hd-notes").value.trim(),
    });
    $("hd-msg").textContent = `Logged ${res.decision_id} by ${res.reviewer} (${res.decision}).`;
    if (state.historicalRecord && state.historicalRecord.assessment_id === aid) {
      state.historicalRecord.human_decision = res;
    } else if (state.liveState) {
      state.liveState.human_decision = res;
    }
    renderDecision(activeAssessment());
    loadDashboard();
  } catch (e) {
    $("hd-msg").textContent = "Error: " + e.message;
  }
}

async function askPolicyQA() {
  const q = $("qa-input").value.trim();
  if (!q) return;
  $("qa-ask-btn").disabled = true;
  $("qa-output").innerHTML = '<div class="muted small">Searching indexed release criteria &amp; NIST SSDF policies...</div>';
  try {
    const res = await postJson("/api/policy-qa", { question: q, thread_id: state.tid });
    const cites = (res.citations || [])
      .map(
        (c) => `<span class="badge badge-neutral" style="margin:2px">${esc(c.source)}${c.page ? " p" + c.page : ""}${c.section ? " §" + esc(c.section) : ""}</span>`
      )
      .join(" ");
    $("qa-output").innerHTML = `
      <div class="card" style="background:var(--surface-subtle);margin-bottom:0">
        <div style="white-space:pre-wrap;margin-bottom:8px">${esc(res.answer)}</div>
        ${cites ? `<div class="small"><strong>Citations:</strong> ${cites}</div>` : ""}
        <div class="muted small" style="margin-top:4px">Mode: ${esc(res.mode)} &middot; Best BM25 score: ${esc(res.best_score)}</div>
      </div>`;
  } catch (e) {
    $("qa-output").innerHTML = `<div class="alert alert-error">${esc(e.message)}</div>`;
  } finally {
    $("qa-ask-btn").disabled = false;
  }
}

/* ---------- 9. Assessment History ---------- */
async function loadHistory() {
  try {
    const q = new URLSearchParams();
    if ($("h-rel").value.trim()) q.set("release_id", $("h-rel").value.trim());
    if ($("h-bld").value.trim()) q.set("build_id", $("h-bld").value.trim());
    if ($("h-rec").value) q.set("recommendation", $("h-rec").value);
    const list = await api(`/api/assessments?${q.toString()}`);
    state.history = list;
    $("history-table").innerHTML = list.length
      ? `<table>
          <thead><tr><th>Assessment ID</th><th>Release ID</th><th>Build ID</th><th>Environment</th><th>Date (UTC)</th><th>Recommendation</th><th>Blockers</th><th>Status</th><th>Human Sign-Off</th><th></th></tr></thead>
          <tbody>${list
            .map(
              (r) => `<tr>
                <td class="mono">${esc(r.assessment_id)}</td>
                <td><strong>${esc(r.release_id)}</strong></td>
                <td class="mono">${esc(r.build_id)}</td>
                <td>${esc(r.environment || "—")}</td>
                <td class="mono muted">${esc(r.created_at)}</td>
                <td>${badge(r.recommendation)}${r.is_stale ? ' ' + badge("HISTORICAL (STALE)") : ""}</td>
                <td>${esc(r.blockers_count)}</td>
                <td class="small">${esc(r.status)}</td>
                <td>${r.human_decision ? badge(r.human_decision.decision) : '<span class="muted small">Pending</span>'}</td>
                <td><button class="btn btn-secondary btn-sm" data-open-hist="${esc(r.assessment_id)}">Open Details</button></td>
              </tr>`
            )
            .join("")}</tbody>
        </table>`
      : '<div class="muted small">No saved assessments match the selected filters.</div>';
    $("history-table").querySelectorAll("[data-open-hist]").forEach((b) => {
      b.onclick = () => openAssessmentDetail(b.dataset.openHist, "decision");
    });
  } catch (e) {
    showError(e.message);
  }
}

async function openAssessmentDetail(aid, targetView = "decision") {
  showError("");
  try {
    const rec = await api(`/api/assessments/${encodeURIComponent(aid)}`);
    state.historicalRecord = rec;
    $("historical-banner").classList.add("visible");
    $("historical-banner-text").textContent = `Viewing historical assessment ${rec.assessment_id} (${rec.release_id} / ${rec.build_id}) — saved ${rec.created_at}.`;
    renderAllAssessmentViews();
    switchView(targetView);
  } catch (e) {
    showError(e.message);
  }
}

function exitHistoricalMode() {
  state.historicalRecord = null;
  $("historical-banner").classList.remove("visible");
  renderAllAssessmentViews();
}

/* ---------- Global Rendering & Actions ---------- */
function renderAllAssessmentViews() {
  const a = activeAssessment();
  const rel = a?.release || a || {};
  $("top-rel").textContent = rel.release_id || "—";
  $("top-bld").textContent = rel.build_id || "—";
  $("top-env").textContent = rel.environment || "—";

  const rec = a?.recommendation;
  const rs = a?.readiness_status;
  let topText = rec || "NOT EVALUATED";
  let topCls = badgeClass(rec || "NOT EVALUATED");
  if (!rec && rs === "STALE_REASSESSMENT_REQUIRED") {
    topText = "STALE — REASSESSMENT REQUIRED";
    topCls = badgeClass("STALE_REASSESSMENT_REQUIRED");
  } else if (!rec && rs === "ERROR") {
    topText = "ERROR";
    topCls = badgeClass("ERROR");
  }
  $("top-rec-badge").className = "badge " + topCls;
  $("top-rec-badge").textContent = topText;

  renderWorkspace(state.liveState);
  renderEvidence();
  renderTests(a);
  renderDefects(a);
  renderSecurity(a);
  renderGates(a);
  renderDecision(a);
}

async function runAssessment(messageText = "Assess release readiness") {
  showError("");
  exitHistoricalMode();
  try {
    const res = await postJson("/api/chat", {
      thread_id: state.tid,
      message: messageText,
      fields: getFormFields(),
    });
    state.tid = res.thread_id;
    state.liveState = res.state;
    state.evidenceInventory = res.evidence_inventory;
    updateChecklists(res.checklists);
    setFormFields({ ...res.state.release, as_of: res.state.as_of || "" });
    if (res.state?.readiness_status === "ERROR") {
      showError(res.state.error_message || res.reply);
    }
    renderAllAssessmentViews();
    loadDashboard();
    return res;
  } catch (e) {
    if (state.liveState) {
      if (state.liveState.recommendation || state.liveState.assessment) {
        state.liveState.previous_assessment = {
          assessment_id: state.liveState.assessment?.assessment_id,
          recommendation: state.liveState.recommendation,
          release_id: state.liveState.release?.release_id,
          build_id: state.liveState.release?.build_id,
          is_stale: true,
        };
      }
      state.liveState.recommendation = null;
      state.liveState.assessment = null;
      state.liveState.gate_results = [];
      state.liveState.readiness_status = "ERROR";
      state.liveState.error_message = e.message;
      renderAllAssessmentViews();
    }
    showError(e.message);
  }
}

async function loadDemoScenario(andAssess = false) {
  showError("");
  exitHistoricalMode();
  const scenario = $("demo-select").value;
  if (!scenario) return;
  try {
    const res = await postJson("/api/demo/load", { thread_id: state.tid, scenario });
    setFormFields(res.fields);
    if (res.state) state.liveState = res.state;
    state.evidenceInventory = res.evidence_inventory;
    $("demo-status").textContent = `Loaded '${scenario}': ${res.description}`;
    renderAllAssessmentViews();
    loadDashboard();
    if (andAssess) {
      await runAssessment(`Assess scenario ${scenario}`);
      switchView("decision");
    }
  } catch (e) {
    showError(e.message);
  }
}

async function initNewThread() {
  showError("");
  exitHistoricalMode();
  const t = await postJson("/api/threads", {});
  state.tid = t.thread_id;
  const info = await api(`/api/threads/${state.tid}`);
  state.liveState = info.state;
  state.evidenceInventory = info.evidence_inventory;
  updateChecklists(info.checklists);
  setFormFields({ release_id: "", build_id: "", environment: "", release_type: "", checklist: "", as_of: "" });
  renderAllAssessmentViews();
}

async function init() {
  try {
    const [t, demos] = await Promise.all([postJson("/api/threads", {}), api("/api/demo")]);
    state.tid = t.thread_id;
    $("demo-select").innerHTML = demos
      .map((d) => `<option value="${esc(d.name)}">${esc(d.name)} — ${esc(d.description)}</option>`)
      .join("");
    const info = await api(`/api/threads/${state.tid}`);
    state.liveState = info.state;
    state.evidenceInventory = info.evidence_inventory;
    updateChecklists(info.checklists);
    renderAllAssessmentViews();
    loadDashboard();
  } catch (e) {
    showError("Initialization error: " + e.message);
  }
}

/* ---------- Event Bindings ---------- */
document.querySelectorAll(".nav-item").forEach((btn) => {
  btn.onclick = () => switchView(btn.dataset.view);
});
$("mobile-menu-btn").onclick = () => $("sidebar").classList.toggle("open");
$("theme-toggle").onclick = () => {
  const root = document.documentElement;
  const next = root.dataset.theme === "dark" ? "light" : "dark";
  root.dataset.theme = next;
  $("theme-toggle").textContent = next === "dark" ? "Light Theme" : "Dark Theme";
};
$("new-thread-btn").onclick = initNewThread;
$("return-live-btn").onclick = exitHistoricalMode;
$("dash-refresh-btn").onclick = loadDashboard;
$("top-assess-btn").onclick = async () => {
  await runAssessment("Assess release readiness");
  switchView("decision");
};
$("ws-assess-btn").onclick = async () => {
  await runAssessment("Assess release readiness");
};
$("ws-chat-send").onclick = async () => {
  const msg = $("ws-chat-input").value.trim();
  if (!msg) return;
  $("ws-chat-input").value = "";
  await runAssessment(msg);
};
$("ws-chat-input").onkeydown = (e) => {
  if (e.key === "Enter") $("ws-chat-send").click();
};
$("load-demo-btn").onclick = () => loadDemoScenario(false);
$("load-and-assess-btn").onclick = () => loadDemoScenario(true);
$("qa-ask-btn").onclick = askPolicyQA;
$("qa-input").onkeydown = (e) => {
  if (e.key === "Enter") askPolicyQA();
};
$("h-search-btn").onclick = loadHistory;
$("h-clear-btn").onclick = () => {
  $("h-rel").value = "";
  $("h-bld").value = "";
  $("h-rec").value = "";
  loadHistory();
};

["release_id", "build_id", "environment", "checklist"].forEach((k) => {
  $("f-" + k).addEventListener("change", async () => {
    if (!state.tid || !state.liveState?.recommendation) return;
    const prevVal = state.liveState?.release?.[k] || "";
    const curVal = $("f-" + k).value.trim();
    if (curVal !== prevVal) {
      try {
        const res = await postJson(`/api/threads/${state.tid}/invalidate`, {
          reason: `${k} changed (${prevVal || "none"} -> ${curVal || "cleared"})`,
        });
        state.liveState = res.state;
        state.evidenceInventory = res.evidence_inventory;
        renderAllAssessmentViews();
        loadDashboard();
      } catch (_e) {}
    }
  });
});

init();
