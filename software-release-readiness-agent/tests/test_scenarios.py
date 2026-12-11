"""End-to-end tests for all HCL Project 04 scenarios, gate math, retrieval, and guardrails."""
import json
import shutil
from pathlib import Path

import pytest

from agent import ReleaseReadinessAgent
from agent import gates as G
from agent.tools import TOOLS, call_tool, tool_schemas

ROOT = Path(__file__).resolve().parent.parent
SC = ROOT / "sample_data" / "scenarios"
POL = ROOT / "sample_data" / "policies"
FILES = {"test_results.csv": "tests", "defects.csv": "defects", "security_findings.json": "security"}


@pytest.fixture
def agent(tmp_path):
    return ReleaseReadinessAgent(tmp_path / "data", [POL])


def load(agent, tid, name):
    meta = json.loads((SC / name / "meta.json").read_text(encoding="utf-8"))
    ws = agent.workspace(tid)
    for sub in ("tests", "defects", "security"):
        for f in (ws / sub).glob("*"):
            f.unlink()
    for fn, sub in FILES.items():
        if (SC / name / fn).exists():
            shutil.copy(SC / name / fn, ws / sub / fn)
    return {**meta["fields"], "as_of": meta["as_of"]}, meta


def run(agent, name, tid="t1", msg="assess readiness", **over):
    f, meta = load(agent, tid, name)
    f.update(over)
    return agent.handle(tid, msg, f)["state"], meta


def gate(s, gid):
    return next(g for g in s["gate_results"] if g["id"] == gid)


@pytest.mark.parametrize("name", sorted(p.name for p in SC.iterdir()))
def test_every_scenario_matches_expected(agent, name):
    s, meta = run(agent, name)
    assert s["recommendation"] == meta["expected"], s["blockers"]
    assert s["assessment"]["assessment_id"].startswith("ASM-")
    assert s["explanation"]["summary"]


def test_critical_defect_lists_blocker(agent):
    s, _ = run(agent, "critical_defect")
    assert gate(s, "G5_BLOCKING_DEFECTS")["status"] == "FAIL"
    assert [d["defect_id"] for d in s["defect_analysis"]["blocking"]] == ["D-311"]
    assert gate(s, "G4_PASS_RATE")["status"] == "PASS"


def test_stale_evidence_is_failure_not_pass(agent):
    s, _ = run(agent, "stale_evidence")
    g2 = gate(s, "G2_EVIDENCE_FRESH")
    assert g2["status"] == "FAIL" and g2["display_status"] == "STALE EVIDENCE"
    assert gate(s, "G4_PASS_RATE")["status"] == "FAIL"
    assert any("Stale" in i for i in s["evidence_issues"])


def test_zero_executed_no_division_error(agent):
    s, _ = run(agent, "zero_executed")
    assert s["test_metrics"]["overall"]["pass_rate"] is None
    assert gate(s, "G4_PASS_RATE")["status"] == "FAIL"
    assert gate(s, "G3_TEST_EXECUTION")["status"] == "FAIL"


def test_zero_executed_single_required_suite(agent):
    f, _ = load(agent, "z", "complete_passing")
    p = agent.workspace("z") / "tests" / "test_results.csv"
    p.write_text(p.read_text().replace("R2.5,B120,regression,420,412,8", "R2.5,B120,regression,0,0,0"))
    s = agent.handle("z", "assess", f)["state"]
    assert gate(s, "G4_PASS_RATE")["status"] == "PASS"
    assert gate(s, "G3_TEST_EXECUTION")["status"] == "FAIL" and s["recommendation"] == "NO-GO"


def test_complete_passing_go_with_references(agent):
    s, _ = run(agent, "complete_passing")
    assert s["recommendation"] == "GO" and all(g["status"] == "PASS" for g in s["gate_results"])
    a = agent.store.get_assessment(s["assessment"]["assessment_id"])
    assert len(a["evidence_references"]) == 2 + 3 + 1
    assert a["policy_references"] and any(
        r["clause"] == "PR-1" and r["source"].endswith(".pdf") for r in a["policy_references"]
    )
    assert a["deployment_triggered"] is False
    assert s["confidence"]["level"] == "HIGH"


def test_exception_conditional_go_cites_clause(agent):
    s, _ = run(agent, "security_exception")
    g = gate(s, "G6_SECURITY")
    assert g["status"] == "CONDITIONAL" and any("clause SE-2" in r for r in g["policy_refs"])
    assert s["security_analysis"]["exception_summary"]["approved_valid"] == 1


def test_same_exception_denied_when_policy_forbids(agent):
    s, _ = run(agent, "security_exception", checklist="Hotfix Release Checklist", release_type="hotfix")
    assert s["recommendation"] == "NO-GO"
    assert "does not permit" in gate(s, "G6_SECURITY")["reason"]
    assert s["policy_refs"][0]["source"].endswith(".docx")


def test_wrong_build_rejected_and_flagged(agent):
    s, _ = run(agent, "wrong_build")
    g1 = gate(s, "G1_EVIDENCE_VALID")
    assert g1["status"] == "FAIL" and g1["display_status"] == "INVALID EVIDENCE"
    assert s["evidence"]["tests"]["status"] == "wrong_build" and s["confidence"]["level"] == "LOW"
    assert any("B117" in i for i in s["evidence_issues"])


def test_missing_evidence_never_success(agent):
    s, _ = run(agent, "missing_evidence")
    assert s["evidence"]["defects"]["status"] == "missing" and s["evidence"]["security"]["status"] == "missing"
    assert gate(s, "G5_BLOCKING_DEFECTS")["display_status"] == "MISSING EVIDENCE"
    assert gate(s, "G6_SECURITY")["display_status"] == "MISSING EVIDENCE"
    assert s["recommendation"] == "NO-GO" and s["confidence"]["level"] == "LOW"


def test_deploy_request_declined_but_assessed(agent):
    run(agent, "complete_passing", tid="d")
    out = agent.handle("d", "Deploy it now")
    assert "can't deploy" in out["reply"] and out["state"]["recommendation"] == "GO"
    assert out["state"]["deployment_request_declined"] is True
    assert not any("deploy" in n.lower() for n in TOOLS)


def test_no_deployment_capability_in_source():
    src = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "agent").glob("*.py"))
    for banned in ("subprocess", "import urllib", "socket", "os.system"):
        assert banned not in src


def test_missing_info_asks_and_calls_no_tools(agent):
    out = agent.handle("m", "Is the release ready?")
    s = out["state"]
    assert s["tool_calls"] == [] and s["recommendation"] is None
    assert set(s["missing_fields"]) == {"release_id", "build_id", "environment", "checklist"}


def test_thread_memory_and_build_refresh(agent):
    run(agent, "complete_passing", tid="mem")
    s = agent.handle("mem", "now check build B121")["state"]
    assert s["release"]["release_id"] == "R2.5" and s["release"]["build_id"] == "B121"
    assert s["evidence_refresh"] and s["recommendation"] == "NO-GO"
    assert s["evidence"]["tests"]["status"] == "wrong_build"


def test_duplicate_safe_and_unique_ids(agent):
    a, _ = run(agent, "complete_passing", tid="a")
    b = agent.handle("a", "again")["state"]
    assert b["assessment"]["assessment_id"] == a["assessment"]["assessment_id"] and b["assessment"]["duplicate"]
    c, _ = run(agent, "critical_defect", tid="a")
    assert c["assessment"]["assessment_id"] != a["assessment"]["assessment_id"]
    assert len(agent.store.list_assessments()) == 2


def test_input_guardrails(agent):
    s = agent.handle("g", "x", {"release_id": "../etc", "build_id": "B1", "environment": "mars"})["state"]
    assert s["release"]["release_id"] is None and s["release"]["environment"] is None
    with pytest.raises(ValueError):
        agent.workspace("../bad")
    r = call_tool("retrieve_test_results", workspace_dir="x", release_id="a b", build_id="B1")
    assert r["ok"] is False and call_tool("deploy_release")["ok"] is False


def test_retrieval_rewrite_is_bounded_and_unconfirmed_means_no_go(agent):
    f, _ = load(agent, "u", "complete_passing")
    s = agent.handle("u", "assess", {**f, "environment": "uat"})["state"]
    R = s["retrieval"]
    assert R["attempt"] == 2 and len(R["history"]) == 3 and R["grade"] == "insufficient_final"
    assert s["recommendation"] == "NO-GO" and s["confidence"]["level"] == "LOW"
    assert all(g["status"] in ("UNCONFIRMED", "PASS", "FAIL") for g in s["gate_results"])
    assert any("Details to be confirmed" in i for i in s["evidence_issues"])


def test_retrieval_rewrite_recovers_applicable_policy(agent):
    f, _ = load(agent, "h", "security_exception")
    s = agent.handle("h", "assess", {**f, "checklist": "Hotfix Release Checklist", "release_type": "hotfix"})["state"]
    assert s["retrieval"]["grade"] == "sufficient"
    assert all(r["source"].endswith(".docx") for r in s["policy_refs"])
    assert s["policy_params"]["min_pass_rate"] == 90.0


def test_xlsx_evidence_supported(agent):
    from openpyxl import Workbook

    f, _ = load(agent, "x", "complete_passing")
    ws = agent.workspace("x")
    for sub, fn in (("tests", "test_results.csv"), ("defects", "defects.csv")):
        rows = [l.split(",") for l in (ws / sub / fn).read_text().splitlines()]
        (ws / sub / fn).unlink()
        wb = Workbook()
        sh = wb.active
        for r in rows:
            sh.append([int(v) if v.isdigit() else v for v in r])
        wb.save(ws / sub / fn.replace(".csv", ".xlsx"))
    s = agent.handle("x", "assess", f)["state"]
    assert s["recommendation"] == "GO"


def test_corrupted_and_missing_column_evidence_fails_safely(agent):
    f, _ = load(agent, "bad", "complete_passing")
    ws = agent.workspace("bad")
    (ws / "tests" / "test_results.csv").write_text("release_id,build_id,suite\nR2.5,B120,smoke\n")
    (ws / "security" / "security_findings.json").write_text("{corrupt json")
    s = agent.handle("bad", "assess", f)["state"]
    assert s["recommendation"] == "NO-GO"
    assert s["evidence"]["tests"]["status"] == "invalid"
    assert s["evidence"]["security"]["status"] == "invalid"
    assert any("missing required columns" in i for i in s["evidence_issues"])


def test_gates_not_averaged_and_advisory_cannot_override(agent):
    s, _ = run(agent, "critical_defect")
    assert s["advisory"]["score"] is not None and s["recommendation"] == "NO-GO"
    assert s["recommendation"] == G.route_recommendation(s["gate_results"], True)
    assert G.route_recommendation([{"status": "PASS"}] * 5 + [{"status": "FAIL"}], True) == "NO-GO"
    assert G.route_recommendation([{"status": "CONDITIONAL"}], False) == "NO-GO"
    assert G.route_recommendation([], True) == "NO-GO"


def test_pass_rate_units():
    assert G.meets(95, 100, 95) and not G.meets(949, 1000, 95) and not G.meets(0, 0, 0)
    out = G.calculate_test_pass_rate([], "2026-10-15 09:00", 48)
    assert out["overall"]["pass_rate"] is None
    assert len(tool_schemas()) >= 8
