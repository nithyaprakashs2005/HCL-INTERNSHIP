"""Regression tests for BUG FIX 2: Evidence change invalidation, stale assessment protection,
error handling, and frontend state presentation."""
import io
import json
import shutil
import subprocess
from pathlib import Path

from app import create_app

ROOT = Path(__file__).resolve().parent.parent
SC = ROOT / "sample_data" / "scenarios"
POL = ROOT / "sample_data" / "policies"
KB = ROOT / "sample_data" / "knowledge_base"


def make_client(tmp_path, policy_dir=None):
    return create_app(
        tmp_path / "data",
        policy_dir or POL,
        KB,
    ).test_client()


def seed_passing(client, tid="t_life"):
    r = client.post("/api/demo/load", json={"thread_id": tid, "scenario": "complete_passing"}).get_json()
    out = client.post("/api/chat", json={"thread_id": tid, "message": "assess", "fields": r["fields"]}).get_json()
    assert out["state"]["recommendation"] == "GO"
    return out["state"]["assessment"]["assessment_id"], r["fields"]


def test_1_go_followed_by_evidence_deletion_invalidates_and_preserves_history(tmp_path):
    c = make_client(tmp_path)
    tid = "del_case"
    aid_go, fields = seed_passing(c, tid)

    # Delete security evidence via API
    del_res = c.delete(f"/api/threads/{tid}/evidence/security/security_findings.json")
    assert del_res.status_code == 200
    payload = del_res.get_json()
    st = payload["state"]
    assert st["readiness_status"] == "STALE_REASSESSMENT_REQUIRED"
    assert st["recommendation"] is None
    assert st["assessment"] is None
    assert "deleted" in st["stale_reason"].lower()
    assert st["previous_assessment"]["assessment_id"] == aid_go
    assert st["previous_assessment"]["recommendation"] == "GO"
    assert st["previous_assessment"]["is_stale"] is True

    # GET /api/threads/<tid> never presents stale GO
    th = c.get(f"/api/threads/{tid}").get_json()
    assert th["state"]["recommendation"] is None
    assert th["state"]["readiness_status"] == "STALE_REASSESSMENT_REQUIRED"

    # Dashboard reflects stale thread
    dash = c.get("/api/dashboard").get_json()
    assert dash["stale_threads_count"] == 1
    assert dash["pending_assessments"] >= 1
    assert dash["recent_activity"][0]["is_stale"] is True

    # Previous assessment preserved in history and marked historical/stale
    hist = c.get("/api/assessments").get_json()
    assert len(hist) == 1
    assert hist[0]["assessment_id"] == aid_go
    assert hist[0]["is_stale"] is True
    assert hist[0]["status"] == "HISTORICAL_STALE"

    # Fresh reassessment now fails safely due to missing security evidence
    out2 = c.post("/api/chat", json={"thread_id": tid, "message": "reassess", "fields": fields}).get_json()
    assert out2["state"]["recommendation"] == "NO-GO"
    assert out2["state"]["assessment"]["assessment_id"] != aid_go
    assert len(c.get("/api/assessments").get_json()) == 2


def test_2_go_followed_by_evidence_replacement_invalidates_and_reassesses(tmp_path):
    c = make_client(tmp_path)
    tid = "rep_case"
    aid_go, fields = seed_passing(c, tid)

    # Replace defects.csv with a critical open defect
    bad_defects = b"defect_id,release_id,build_id,severity,status,component\nD-999,R2.5,B120,Critical,Open,Checkout\n"
    up = c.post(
        "/api/upload",
        data={"thread_id": tid, "kind": "defects", "file": (io.BytesIO(bad_defects), "defects.csv")},
    )
    assert up.status_code == 200
    up_json = up.get_json()
    assert up_json["replaced"] is True
    assert up_json["state"]["readiness_status"] == "STALE_REASSESSMENT_REQUIRED"
    assert up_json["state"]["recommendation"] is None
    assert up_json["state"]["assessment"] is None

    # Re-evaluate produces NO-GO citing D-999
    out2 = c.post("/api/chat", json={"thread_id": tid, "message": "reassess", "fields": fields}).get_json()
    assert out2["state"]["recommendation"] == "NO-GO"
    assert [d["defect_id"] for d in out2["state"]["defect_analysis"]["blocking"]] == ["D-999"]
    assert out2["state"]["assessment"]["assessment_id"] != aid_go
    assert len(c.get("/api/assessments").get_json()) == 2


def test_3_go_followed_by_policy_modification_invalidates_automatically(tmp_path):
    pol_dir = tmp_path / "policies"
    pol_dir.mkdir()
    pol_file = pol_dir / "standard_policy.md"
    pol_file.write_text(
        "Checklist: Standard Release Checklist\n"
        "Version: 1.0\n"
        "Applies to release types: minor\n"
        "Applies to environments: production\n"
        "1. Mandatory Gates\n"
        "Clause MG-3: Required test suites: smoke, regression\n"
        "Clause MG-4: Maximum evidence age: 48 hours\n"
        "2. Pass-Rate Threshold\n"
        "Clause PR-1: Minimum pass rate: 95%\n"
        "3. Defect Severity Definitions\n"
        "Clause DS-1: Blocking defect severities: Critical, High\n"
        "4. Security Exception Rules\n"
        "Clause SE-1: Security blocking severities: Critical, High\n"
        "Clause SE-2: Security exceptions permitted: Yes\n"
        "Clause SE-3: Exception-eligible severities: High\n",
        encoding="utf-8",
    )
    c = make_client(tmp_path, policy_dir=pol_dir)
    tid = "pol_mod"
    aid_go, fields = seed_passing(c, tid)

    # Modify the applicable policy file directly on disk (raise minimum pass rate to 99%)
    pol_file.write_text(pol_file.read_text(encoding="utf-8").replace("95%", "99%"), encoding="utf-8")

    # Fetching thread state detects policy modification via workspace+policy fingerprint
    th = c.get(f"/api/threads/{tid}").get_json()
    assert th["state"]["readiness_status"] == "STALE_REASSESSMENT_REQUIRED"
    assert th["state"]["recommendation"] is None
    assert th["state"]["assessment"] is None
    assert th["state"]["previous_assessment"]["assessment_id"] == aid_go

    # Reassessment now fails because 472/480 = 98.33% < 99%
    out2 = c.post("/api/chat", json={"thread_id": tid, "message": "reassess", "fields": fields}).get_json()
    assert out2["state"]["recommendation"] == "NO-GO"


def test_4_go_followed_by_build_change_invalidates_prior_state(tmp_path):
    c = make_client(tmp_path)
    tid = "bld_case"
    aid_go, fields = seed_passing(c, tid)

    # Invalidate via scope change before reassessment
    inv = c.post(
        f"/api/threads/{tid}/invalidate",
        json={"reason": "build_id changed (B120 -> B121)"},
    ).get_json()
    assert inv["state"]["readiness_status"] == "STALE_REASSESSMENT_REQUIRED"
    assert inv["state"]["recommendation"] is None
    assert inv["state"]["previous_assessment"]["assessment_id"] == aid_go

    # Run reassessment for build B121 -> wrong_build NO-GO
    out2 = c.post(
        "/api/chat",
        json={"thread_id": tid, "message": "assess B121", "fields": {**fields, "build_id": "B121"}},
    ).get_json()
    assert out2["state"]["recommendation"] == "NO-GO"
    assert out2["state"]["evidence"]["tests"]["status"] == "wrong_build"
    assert out2["state"]["assessment"]["assessment_id"] != aid_go


def test_5_failed_reassessment_after_successful_assessment_clears_current_and_keeps_history(tmp_path, monkeypatch):
    app = create_app(tmp_path / "data", POL, KB)
    c = app.test_client()
    tid = "err_case"
    aid_go, fields = seed_passing(c, tid)

    # Force an internal failure on the next evaluation attempt
    def boom(*_args, **_kwargs):
        raise RuntimeError("Simulated tool storage I/O failure")

    monkeypatch.setattr(app.agent, "n_evaluate", boom)

    out_err = c.post("/api/chat", json={"thread_id": tid, "message": "reassess", "fields": fields}).get_json()
    st = out_err["state"]
    assert st["readiness_status"] == "ERROR"
    assert st["recommendation"] is None
    assert st["assessment"] is None
    assert "Simulated tool storage I/O failure" in st["error_message"]
    assert "Error" in out_err["reply"] or "error" in out_err["reply"]
    assert st["previous_assessment"]["assessment_id"] == aid_go

    # Previous completed GO assessment remains preserved in history
    hist = c.get("/api/assessments").get_json()
    assert len(hist) == 1
    assert hist[0]["assessment_id"] == aid_go
    assert c.get(f"/api/assessments/{aid_go}").get_json()["recommendation"] == "GO"


def test_6_evidence_upload_followed_by_new_assessment(tmp_path):
    c = make_client(tmp_path)
    tid = "up_flow"
    sc_dir = SC / "complete_passing"
    fields = json.loads((sc_dir / "meta.json").read_text(encoding="utf-8"))["fields"]
    fields["as_of"] = "2026-10-15 09:00"

    # Upload partial evidence and assess -> NO-GO (missing defects & security)
    c.post("/api/upload", data={"thread_id": tid, "kind": "tests", "file": (io.BytesIO((sc_dir / "test_results.csv").read_bytes()), "test_results.csv")})
    out1 = c.post("/api/chat", json={"thread_id": tid, "message": "assess", "fields": fields}).get_json()
    assert out1["state"]["recommendation"] == "NO-GO"
    aid1 = out1["state"]["assessment"]["assessment_id"]

    # Upload remaining evidence -> prior NO-GO invalidated to STALE — REASSESSMENT REQUIRED
    c.post("/api/upload", data={"thread_id": tid, "kind": "defects", "file": (io.BytesIO((sc_dir / "defects.csv").read_bytes()), "defects.csv")})
    up_sec = c.post("/api/upload", data={"thread_id": tid, "kind": "security", "file": (io.BytesIO((sc_dir / "security_findings.json").read_bytes()), "security_findings.json")}).get_json()
    assert up_sec["state"]["readiness_status"] == "STALE_REASSESSMENT_REQUIRED"
    assert up_sec["state"]["recommendation"] is None

    # New assessment -> GO
    out2 = c.post("/api/chat", json={"thread_id": tid, "message": "assess", "fields": fields}).get_json()
    assert out2["state"]["recommendation"] == "GO"
    assert out2["state"]["assessment"]["assessment_id"] != aid1


def test_7_frontend_presentation_handles_stale_and_error_states():
    # Verify static/app.js syntax and execute renderDecision/renderAllAssessmentViews in Node with mocked DOM
    if shutil.which("node") is None:
        return
    script = r"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync('c:/Users/PC/Downloads/HCL INTERNSHIP/software-release-readiness-agent/static/app.js', 'utf8');

const els = {};
function makeEl(id) {
  return {
    id, value: '', textContent: '', innerHTML: '', className: '', style: {},
    classList: { add(){}, remove(){}, toggle(){} },
    addEventListener(){}, querySelectorAll(){ return []; }, scrollTop: 0, scrollHeight: 0,
  };
}
const ctx = {
  els,
  document: {
    getElementById(id) { if (!els[id]) els[id] = makeEl(id); return els[id]; },
    querySelectorAll() { return []; },
    documentElement: { dataset: {} },
  },
  fetch: async () => ({ ok: true, json: async () => ({ thread_id: 't1', state: {}, checklists: [], evidence_inventory: {} }) }),
  URLSearchParams, FormData: function(){},
  console,
};
vm.createContext(ctx);
vm.runInContext(code.replace(/\ninit\(\);\s*$/, '\n') + `
// 1) Stale state must display STALE — REASSESSMENT REQUIRED and never GO
state.liveState = {
  thread_id: 't1',
  release: { release_id: 'R2.5', build_id: 'B120', environment: 'production', checklist: 'Standard Release Checklist' },
  readiness_status: 'STALE_REASSESSMENT_REQUIRED',
  stale_reason: 'Evidence deleted: defects/defects.csv',
  recommendation: null,
  assessment: null,
  previous_assessment: { assessment_id: 'ASM-OLD', recommendation: 'GO', release_id: 'R2.5', build_id: 'B120', is_stale: true },
  gate_results: [],
};
renderAllAssessmentViews();
if (els['top-rec-badge'].textContent !== 'STALE — REASSESSMENT REQUIRED') throw new Error('Bad top badge: ' + els['top-rec-badge'].textContent);
if (!els['decision-banner'].innerHTML.includes('STALE — REASSESSMENT REQUIRED')) throw new Error('Missing stale banner');
if (!els['decision-explanation'].innerHTML.includes('ASM-OLD')) throw new Error('Missing historical reference');

// 2) Error state must display ERROR and never retain old GO or old ASM-OLD as current
state.liveState = {
  thread_id: 't1',
  release: { release_id: 'R2.5', build_id: 'B120', environment: 'production', checklist: 'Standard Release Checklist' },
  readiness_status: 'ERROR',
  error_message: 'Simulated failure',
  recommendation: null,
  assessment: null,
  previous_assessment: { assessment_id: 'ASM-OLD', recommendation: 'GO', release_id: 'R2.5', build_id: 'B120' },
  gate_results: [],
};
renderAllAssessmentViews();
if (els['top-rec-badge'].textContent !== 'ERROR') throw new Error('Bad error top badge: ' + els['top-rec-badge'].textContent);
if (!els['decision-banner'].innerHTML.includes('No active Assessment ID')) throw new Error('Error banner must not show old assessment ID as current');
if (!els['decision-banner'].innerHTML.includes('Simulated failure')) throw new Error('Error banner missing error message');
console.log('FRONTEND_STATE_OK');
`, ctx);
"""
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    assert "FRONTEND_STATE_OK" in res.stdout
