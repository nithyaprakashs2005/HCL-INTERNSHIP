"""Tests for BUG FIX 1: Policy Retrieval Registry, Conflict Detection, and Gate Reconciliation."""
import json
import shutil
from pathlib import Path

import pytest

from agent import ReleaseReadinessAgent
from agent.policy_qa import PolicyQAService
from agent.retriever import ROLE_CHECKLIST, ROLE_ORG_POLICY, ROLE_REFERENCE, applicable

ROOT = Path(__file__).resolve().parent.parent
POL = ROOT / "sample_data" / "policies"
KB = ROOT / "sample_data" / "knowledge_base"
SC = ROOT / "sample_data" / "scenarios"
FILES = {"test_results.csv": "tests", "defects.csv": "defects", "security_findings.json": "security"}


@pytest.fixture
def unified_agent(tmp_path):
    return ReleaseReadinessAgent(tmp_path / "data", policy_dirs=[POL], kb_dirs=[KB])


def load_scenario(agent, tid, name):
    meta = json.loads((SC / name / "meta.json").read_text(encoding="utf-8"))
    ws = agent.workspace(tid)
    for sub in ("tests", "defects", "security"):
        for f in (ws / sub).glob("*"):
            f.unlink()
    for fn, sub in FILES.items():
        if (SC / name / fn).exists():
            shutil.copy(SC / name / fn, ws / sub / fn)
    return {**meta["fields"], "as_of": meta["as_of"]}, meta


def test_1_standard_checklist_retrieval_preserved_with_kb(unified_agent):
    f, _ = load_scenario(unified_agent, "std1", "complete_passing")
    s = unified_agent.handle("std1", "assess", f)["state"]
    assert s["recommendation"] == "GO"
    assert len(s["gate_results"]) == 6
    assert all(r["source"] == "release_criteria_standard.pdf" for r in s["policy_refs"])
    assert any(r.get("clause") == "PR-1" for r in s["policy_refs"])


def test_2_hotfix_checklist_retrieval_preserved_with_kb(unified_agent):
    f, _ = load_scenario(unified_agent, "hot1", "security_exception")
    s = unified_agent.handle(
        "hot1", "assess", {**f, "checklist": "Hotfix Release Checklist", "release_type": "hotfix"}
    )["state"]
    assert s["recommendation"] == "NO-GO"
    assert s["policy_params"]["min_pass_rate"] == 90.0
    assert s["policy_params"]["security_exceptions_permitted"] is False
    assert all(r["source"] == "release_criteria_hotfix.docx" for r in s["policy_refs"])


def test_3_organizational_policy_rel_pol_001_integrated_and_fails_safely(unified_agent):
    # REL-POL-001 defines 7 gates (G-01..G-07), 24h freshness, 95% pass rate, and SEC-EX-01..07,
    # does not define required_suites, and is explicitly a demonstration sample.
    f, _ = load_scenario(unified_agent, "relpol", "complete_passing")
    s = unified_agent.handle(
        "relpol",
        "assess",
        {**f, "checklist": "REL-POL-001", "release_type": ""},
    )["state"]

    assert s["recommendation"] == "NO-GO"
    assert s["policy_params"]["min_pass_rate"] == 95.0
    assert s["policy_params"]["max_evidence_age_hours"] == 24.0
    gate_ids = [g["id"] for g in s["gate_results"]]
    assert "G01_EVIDENCE_COMPLETENESS" in gate_ids
    assert "G02_BUILD_CONSISTENCY" in gate_ids
    assert len(s["gate_results"]) >= 7
    # Incomplete policy rules (required_suites) must be UNCONFIRMED, while SEC-EX-02/03/05 are extracted
    unconf = [g for g in s["gate_results"] if g["status"] == "UNCONFIRMED"]
    assert any(g["id"] == "G3_TEST_EXECUTION" for g in unconf)
    assert s["policy_params"]["security_exception_required_approvers"] == ["Security Lead", "Release Manager"]
    assert s["policy_params"]["security_exception_max_days"] == 14.0
    assert set(s["policy_params"]["security_exception_required_fields"]) == {
        "release_build", "business_justification", "risk_owner", "compensating_controls"
    }
    assert any("Demonstration sample policy used" in i for i in s["evidence_issues"])


def test_4_nist_reference_never_substitutes_for_approval_criteria(unified_agent):
    ret = unified_agent.get_retriever()
    docs = {d["source"]: d for d in ret.documents_summary()}
    assert docs["release_criteria_standard.pdf"]["source_role"] == ROLE_CHECKLIST
    assert docs["release_criteria.pdf"]["source_role"] == ROLE_ORG_POLICY
    assert docs["NIST.SP.800-218.pdf"]["source_role"] == ROLE_REFERENCE

    nist_chunks = [c for c in ret.chunks if c["source"] == "NIST.SP.800-218.pdf"]
    assert nist_chunks
    ok, reasons = applicable(nist_chunks[0], {"checklist": "Standard Release Checklist", "environment": "production"})
    assert ok is False
    assert any("reference standard" in r for r in reasons)

    # Even if a user tries to select NIST as the target policy, it is rejected
    f, _ = load_scenario(unified_agent, "nist_try", "complete_passing")
    s = unified_agent.handle("nist_try", "assess", {**f, "checklist": "NIST.SP.800-218"})["state"]
    assert s["recommendation"] is None
    assert "checklist" in s["missing_fields"]


def test_5_policy_qa_and_agent_share_consistent_sources(unified_agent):
    tid = "shared1"
    ws = unified_agent.workspace(tid)
    custom_policy = ws / "policies" / "custom_release_policy.md"
    custom_policy.write_text(
        "Checklist: Custom QA Checklist\n"
        "Version: 2.1\n"
        "Applies to release types: minor\n"
        "Applies to environments: qa\n"
        "1. Custom Gates\n"
        "Clause CQ-1: Minimum pass rate: 97%\n"
        "Clause CQ-2: Required test suites: smoke\n"
        "Clause CQ-3: Maximum evidence age: 12 hours\n"
        "Clause CQ-4: Blocking defect severities: Critical\n"
        "Clause CQ-5: Security blocking severities: Critical\n"
        "Clause CQ-6: Security exceptions permitted: No\n",
        encoding="utf-8",
    )
    # Both agent and PolicyQAService retrieve from the same registry
    agent_files = unified_agent.policy_files(tid)
    assert custom_policy.resolve() in [p.resolve() for p in agent_files]
    assert "Custom QA Checklist" in unified_agent.available_checklists(tid)

    qa = PolicyQAService(unified_agent.get_retriever(tid))
    res = qa.answer_question("What is the minimum pass rate in Custom QA Checklist?", use_llm=False)
    assert res["sufficient_evidence"] is True
    assert any(c["source"] == "custom_release_policy.md" and c["version"] == "2.1" for c in res["citations"])


def test_6_conflicting_policies_flagged_as_details_to_be_confirmed(unified_agent):
    tid = "conf1"
    f, _ = load_scenario(unified_agent, tid, "complete_passing")
    ws = unified_agent.workspace(tid)
    # Upload a second policy targeting the exact same Standard Release Checklist + production + minor
    # with conflicting pass rate (99%) and conflicting evidence age (12 hours)
    (ws / "policies" / "override_conflict.md").write_text(
        "Checklist: Standard Release Checklist\n"
        "Version: 9.9\n"
        "Applies to release types: minor\n"
        "Applies to environments: production\n"
        "1. Mandatory Gates\n"
        "Clause MG-4: Maximum evidence age: 12 hours\n"
        "2. Pass-Rate Threshold\n"
        "Clause PR-1: Minimum pass rate: 99%\n",
        encoding="utf-8",
    )
    s = unified_agent.handle(tid, "assess", f)["state"]
    assert s["recommendation"] == "NO-GO"
    assert s["policy_params"]["min_pass_rate"] is None
    assert s["policy_params"]["max_evidence_age_hours"] is None
    assert any(c["param"] == "min_pass_rate" for c in s["policy_conflicts"])
    assert any(c["param"] == "max_evidence_age_hours" for c in s["policy_conflicts"])
    g2 = next(g for g in s["gate_results"] if g["id"] == "G2_EVIDENCE_FRESH")
    g4 = next(g for g in s["gate_results"] if g["id"] == "G4_PASS_RATE")
    assert g2["status"] == "UNCONFIRMED"
    assert g4["status"] == "UNCONFIRMED"
    assert any("Details to be confirmed" in i for i in s["evidence_issues"])
    assert s["confidence"]["level"] == "LOW"


def test_7_unrecognized_mandatory_gate_marked_unconfirmed_and_fails_safely(unified_agent):
    tid = "unmap1"
    f, _ = load_scenario(unified_agent, tid, "complete_passing")
    ws = unified_agent.workspace(tid)
    (ws / "policies" / "strict_extra_gate.md").write_text(
        "Checklist: Extended Governance Checklist\n"
        "Policy ID: EXT-POL-1\n"
        "Version: 1.0\n"
        "Applies to release types: minor\n"
        "Applies to environments: production\n"
        "1. Mandatory Gates\n"
        "Clause MG-3: Required test suites: smoke, regression\n"
        "Clause MG-4: Maximum evidence age: 48 hours\n"
        "Clause PR-1: Minimum pass rate: 95%\n"
        "Clause DS-1: Blocking defect severities: Critical, High\n"
        "Clause SE-1: Security blocking severities: Critical, High\n"
        "Clause SE-2: Security exceptions permitted: No\n"
        "G-08 Performance SLA: p99 API latency must be below 200ms in staging load test\n",
        encoding="utf-8",
    )
    s = unified_agent.handle(
        tid, "assess", {**f, "checklist": "Extended Governance Checklist"}
    )["state"]
    assert s["recommendation"] == "NO-GO"
    unmapped_gates = [g for g in s["gate_results"] if g["id"].startswith("UNMAPPED_")]
    assert unmapped_gates, s["gate_results"]
    assert unmapped_gates[0]["status"] == "UNCONFIRMED"
    assert "G-08" in unmapped_gates[0]["reason"]
    assert unmapped_gates[0]["policy_refs"] and "EXT-POL-1" in unmapped_gates[0]["policy_refs"][0]


def test_8_citations_preserve_policy_id_version_source_page_section_clause(unified_agent):
    f, _ = load_scenario(unified_agent, "cite1", "complete_passing")
    s = unified_agent.handle("cite1", "assess", f)["state"]
    ref = next(r for r in s["policy_refs"] if r.get("clause") == "PR-1")
    assert ref["source"] == "release_criteria_standard.pdf"
    assert ref["version"]
    assert ref["page"] == 1
    assert ref["section"] == "2"
    assert ref["policy_id"] == "Standard Release Checklist"

    qa = PolicyQAService(unified_agent.get_retriever("cite1"))
    qa_res = qa.answer_question("What are the security exception rules in REL-POL-001?", use_llm=False)
    assert qa_res["sufficient_evidence"] is True
    rel_cite = next(c for c in qa_res["citations"] if c["source"] == "release_criteria.pdf")
    assert rel_cite["policy_id"] == "REL-POL-001"
    assert rel_cite["version"] == "1.0"
    assert rel_cite["demonstration_sample"] is True
    assert rel_cite["page"] in (1, 2, 3)
