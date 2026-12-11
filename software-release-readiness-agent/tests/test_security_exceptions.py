"""Tests for BUG FIX 3: Policy-aware security exception validation and zero-finding scan scoping."""
import json
import shutil
from pathlib import Path

import pytest

from agent import ReleaseReadinessAgent

ROOT = Path(__file__).resolve().parent.parent
POL = ROOT / "sample_data" / "policies"
KB = ROOT / "sample_data" / "knowledge_base"
SC = ROOT / "sample_data" / "scenarios"

STRICT_POLICY_TEXT = """Checklist: Strict Enterprise Security Checklist
Policy ID: ENT-SEC-01
Version: 1.0
Applies to release types: minor, major
Applies to environments: production
1. Mandatory Gates
Clause MG-3: Required test suites: smoke, regression
Clause MG-4: Maximum evidence age: 48 hours
2. Pass-Rate Threshold
Clause PR-1: Minimum pass rate: 95%
3. Defect Severity Definitions
Clause DS-1: Blocking defect severities: Critical, High
4. Security Exception Rules
SEC-EX-01: Only High security findings are eligible for an exception under this sample policy. Critical findings are not eligible.
SEC-EX-02: Approval must be recorded from both the Security Lead and the Release Manager.
SEC-EX-03: The record must identify the finding, affected release/build, business justification, risk owner, and compensating controls.
SEC-EX-04: The exception must have an explicit expiry date and must be unexpired at assessment time.
SEC-EX-05: The exception may be valid for no more than 14 calendar days from approval.
SEC-EX-06: An expired, incomplete, unapproved, or mismatched exception is invalid and cannot satisfy the security gate.
SEC-EX-07: A valid exception may support a Conditional-Go recommendation, never an automatic Go.
Clause SE-1: Security blocking severities: Critical, High
"""


@pytest.fixture
def strict_agent(tmp_path):
    pol_dir = tmp_path / "policies"
    pol_dir.mkdir()
    shutil.copy(POL / "release_criteria_standard.pdf", pol_dir / "release_criteria_standard.pdf")
    shutil.copy(POL / "release_criteria_hotfix.docx", pol_dir / "release_criteria_hotfix.docx")
    (pol_dir / "strict_security.md").write_text(STRICT_POLICY_TEXT, encoding="utf-8")
    return ReleaseReadinessAgent(tmp_path / "data", policy_dirs=[pol_dir], kb_dirs=[KB])


def setup_passing_base(agent, tid, release_id="R2.6", build_id="B130"):
    sc = SC / "security_exception"
    ws = agent.workspace(tid)
    shutil.copy(sc / "test_results.csv", ws / "tests" / "test_results.csv")
    shutil.copy(sc / "defects.csv", ws / "defects" / "defects.csv")
    return {
        "release_id": release_id,
        "build_id": build_id,
        "environment": "production",
        "release_type": "minor",
        "checklist": "Strict Enterprise Security Checklist",
        "as_of": "2026-10-15 09:00",
    }


def write_sec(agent, tid, findings):
    ws = agent.workspace(tid)
    (ws / "security" / "security_findings.json").write_text(json.dumps(findings, indent=2), encoding="utf-8")


def full_valid_finding(**overrides):
    base = {
        "release_id": "R2.6",
        "build_id": "B130",
        "finding_id": "F-301",
        "severity": "High",
        "exception_approved": True,
        "approved_by": ["Security Lead", "Release Manager"],
        "approved_on": "2026-10-10",
        "expires_on": "2026-10-20",
        "business_justification": "Legacy TLS cipher only on internal admin endpoint",
        "risk_owner": "platform-sec-owner",
        "compensating_controls": "Network ACL restricts endpoint to VPN bastion",
    }
    base.update(overrides)
    return base


def test_1_valid_approved_exception_under_strict_policy_yields_conditional_go(strict_agent):
    fields = setup_passing_base(strict_agent, "sec_ok")
    write_sec(strict_agent, "sec_ok", [full_valid_finding()])
    s = strict_agent.handle("sec_ok", "assess", fields)["state"]
    assert s["recommendation"] == "CONDITIONAL GO"
    g6 = next(g for g in s["gate_results"] if g["id"] == "G6_SECURITY")
    assert g6["status"] == "CONDITIONAL"
    assert any("ENT-SEC-01" in r for r in g6["policy_refs"])
    # Original finding and severity preserved
    waived = s["security_analysis"]["waived"]
    assert len(waived) == 1
    assert waived[0]["finding_id"] == "F-301"
    assert waived[0]["severity"] == "High"


def test_2_missing_second_approver_rejected(strict_agent):
    fields = setup_passing_base(strict_agent, "sec_1app")
    write_sec(strict_agent, "sec_1app", [full_valid_finding(approved_by=["Security Lead"])])
    s = strict_agent.handle("sec_1app", "assess", fields)["state"]
    assert s["recommendation"] == "NO-GO"
    b = s["security_analysis"]["blocking"][0]
    assert b["exception_status"] == "missing_approver"
    assert "Release Manager" in b["reason"]


def test_3_missing_business_justification_rejected(strict_agent):
    fields = setup_passing_base(strict_agent, "sec_just")
    write_sec(strict_agent, "sec_just", [full_valid_finding(business_justification="")])
    s = strict_agent.handle("sec_just", "assess", fields)["state"]
    assert s["recommendation"] == "NO-GO"
    b = s["security_analysis"]["blocking"][0]
    assert b["exception_status"] == "incomplete_exception"
    assert "business_justification" in b["reason"]


def test_4_missing_risk_owner_rejected(strict_agent):
    fields = setup_passing_base(strict_agent, "sec_owner")
    write_sec(strict_agent, "sec_owner", [full_valid_finding(risk_owner="")])
    s = strict_agent.handle("sec_owner", "assess", fields)["state"]
    assert s["recommendation"] == "NO-GO"
    b = s["security_analysis"]["blocking"][0]
    assert b["exception_status"] == "incomplete_exception"
    assert "risk_owner" in b["reason"]


def test_5_missing_compensating_controls_rejected(strict_agent):
    fields = setup_passing_base(strict_agent, "sec_ctrl")
    write_sec(strict_agent, "sec_ctrl", [full_valid_finding(compensating_controls="")])
    s = strict_agent.handle("sec_ctrl", "assess", fields)["state"]
    assert s["recommendation"] == "NO-GO"
    b = s["security_analysis"]["blocking"][0]
    assert b["exception_status"] == "incomplete_exception"
    assert "compensating_controls" in b["reason"]


def test_6_expired_exception_rejected(strict_agent):
    fields = setup_passing_base(strict_agent, "sec_exp")
    write_sec(strict_agent, "sec_exp", [full_valid_finding(approved_on="2026-10-01", expires_on="2026-10-10")])
    s = strict_agent.handle("sec_exp", "assess", fields)["state"]
    assert s["recommendation"] == "NO-GO"
    assert s["security_analysis"]["blocking"][0]["exception_status"] == "expired"


def test_7_exception_exceeding_max_duration_14_days_rejected(strict_agent):
    fields = setup_passing_base(strict_agent, "sec_dur")
    # Unexpired as of 2026-10-15, but 2026-10-01 -> 2026-10-25 is 24 days (> 14-day policy max)
    write_sec(strict_agent, "sec_dur", [full_valid_finding(approved_on="2026-10-01", expires_on="2026-10-25")])
    s = strict_agent.handle("sec_dur", "assess", fields)["state"]
    assert s["recommendation"] == "NO-GO"
    b = s["security_analysis"]["blocking"][0]
    assert b["exception_status"] == "exceeded_max_duration"
    assert "14 days" in b["reason"]


def test_8_critical_severity_not_eligible_for_exception(strict_agent):
    fields = setup_passing_base(strict_agent, "sec_crit")
    write_sec(strict_agent, "sec_crit", [full_valid_finding(severity="Critical")])
    s = strict_agent.handle("sec_crit", "assess", fields)["state"]
    assert s["recommendation"] == "NO-GO"
    assert s["security_analysis"]["blocking"][0]["exception_status"] == "ineligible_severity"


def test_9_policy_explicitly_forbids_exceptions(strict_agent):
    fields = setup_passing_base(strict_agent, "sec_hot")
    write_sec(strict_agent, "sec_hot", [full_valid_finding()])
    s = strict_agent.handle(
        "sec_hot",
        "assess",
        {**fields, "checklist": "Hotfix Release Checklist", "release_type": "hotfix"},
    )["state"]
    assert s["recommendation"] == "NO-GO"
    assert s["security_analysis"]["blocking"][0]["exception_status"] == "policy_forbidden"


def test_10_basic_exception_approved_under_standard_but_rejected_under_strict_and_hotfix(strict_agent):
    # Basic 5-key HCL exception has no approvers/justification/risk_owner/controls/approved_on
    fields = setup_passing_base(strict_agent, "sec_cmp")
    shutil.copy(SC / "security_exception" / "security_findings.json", strict_agent.workspace("sec_cmp") / "security" / "security_findings.json")

    # Under Standard Release Checklist (basic HCL rules): CONDITIONAL GO
    s_std = strict_agent.handle(
        "sec_cmp", "assess", {**fields, "checklist": "Standard Release Checklist"}
    )["state"]
    assert s_std["recommendation"] == "CONDITIONAL GO"

    # Under Strict Enterprise Security Checklist (SEC-EX-02/03/05): NO-GO due to missing required approval details
    s_strict = strict_agent.handle(
        "sec_cmp", "assess", {**fields, "checklist": "Strict Enterprise Security Checklist"}
    )["state"]
    assert s_strict["recommendation"] == "NO-GO"
    assert s_strict["security_analysis"]["blocking"][0]["exception_status"] == "missing_approver"

    # Under Hotfix Release Checklist: NO-GO (policy forbids exceptions)
    s_hot = strict_agent.handle(
        "sec_cmp", "assess", {**fields, "checklist": "Hotfix Release Checklist", "release_type": "hotfix"}
    )["state"]
    assert s_hot["recommendation"] == "NO-GO"
    assert s_hot["security_analysis"]["blocking"][0]["exception_status"] == "policy_forbidden"


def test_11_explicit_zero_finding_scan_requires_both_release_and_build(strict_agent):
    fields = setup_passing_base(strict_agent, "sec_zero", release_id="R2.6", build_id="B130")
    fields["checklist"] = "Standard Release Checklist"

    # Unscoped empty object -> rejected (invalid)
    write_sec(strict_agent, "sec_zero", {"findings": []})
    s1 = strict_agent.handle("sec_zero", "assess", fields)["state"]
    assert s1["recommendation"] == "NO-GO"
    assert s1["evidence"]["security"]["status"] == "invalid"

    # Missing build_id on empty scan -> rejected (invalid)
    write_sec(strict_agent, "sec_zero", {"release_id": "R2.6", "findings": []})
    s2 = strict_agent.handle("sec_zero", "assess", fields)["state"]
    assert s2["recommendation"] == "NO-GO"
    assert s2["evidence"]["security"]["status"] == "invalid"

    # Wrong build_id on empty scan -> rejected (wrong_build)
    write_sec(strict_agent, "sec_zero", {"release_id": "R2.6", "build_id": "B129", "findings": []})
    s3 = strict_agent.handle("sec_zero", "assess", fields)["state"]
    assert s3["recommendation"] == "NO-GO"
    assert s3["evidence"]["security"]["status"] == "wrong_build"

    # Exact release_id + build_id on empty scan -> valid GO
    write_sec(strict_agent, "sec_zero", {"release_id": "R2.6", "build_id": "B130", "findings": []})
    s4 = strict_agent.handle("sec_zero", "assess", fields)["state"]
    assert s4["recommendation"] == "GO"
    assert s4["evidence"]["security"]["status"] == "ok"
