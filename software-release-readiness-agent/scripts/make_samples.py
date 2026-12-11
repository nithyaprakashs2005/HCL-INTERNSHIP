"""Generate sample policies (PDF + DOCX) and demo scenarios. Values in the sample policies are ILLUSTRATIVE
placeholders for demos/tests - replace them with the official release_criteria document."""
import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "sample_data"
STD = """Release Criteria - Standard Release Checklist (SAMPLE)
Checklist: Standard Release Checklist
Version: SAMPLE-1.0 (illustrative values, replace with official criteria)
Applies to release types: major, minor, patch
Applies to environments: production, staging
1. Mandatory Gates
Clause MG-1: All mandatory gates must pass for a GO recommendation.
Clause MG-2: Missing, stale, invalid or wrong-build evidence fails the gate.
Clause MG-3: Required test suites: smoke, regression
Clause MG-4: Maximum evidence age: 48 hours
2. Pass-Rate Threshold
Clause PR-1: Minimum pass rate: 95%
Clause PR-2: Advisory pass-rate target: 98%
Clause PR-3: Advisory max open non-blocking defects: 5
3. Defect Severity Definitions
Critical: Data loss, security breach or payment outage. Blocking.
High: Major function unusable and no workaround. Blocking.
Medium: Function degraded, workaround exists. Not blocking.
Low: Cosmetic or minor issue. Not blocking.
Clause DS-1: Blocking defect severities: Critical, High
4. Security Exception Rules
Clause SE-1: Security blocking severities: Critical, High
Clause SE-2: Security exceptions permitted: Yes
Clause SE-3: Exception-eligible severities: High
Clause SE-4: An exception is valid only if approved and not past its expiry date."""
HOT = """Release Criteria - Hotfix Release Checklist (SAMPLE)
Checklist: Hotfix Release Checklist
Version: SAMPLE-1.0 (illustrative values, replace with official criteria)
Applies to release types: hotfix
Applies to environments: production
1. Mandatory Gates
Clause HM-1: Required test suites: smoke
Clause HM-2: Maximum evidence age: 24 hours
2. Pass-Rate Threshold
Clause HP-1: Minimum pass rate: 90%
3. Defect Severity Definitions
Clause HD-1: Blocking defect severities: Critical
4. Security Exception Rules
Clause HS-1: Security blocking severities: Critical, High
Clause HS-2: Security exceptions permitted: No"""

T_HDR = "release_id,build_id,suite,executed,passed,failed,run_at".split(",")
D_HDR = "defect_id,release_id,build_id,severity,status,component".split(",")
OK_TESTS = lambda r, b: [[r, b, "regression", 420, 412, 8, "2026-10-14 22:10"], [r, b, "smoke", 60, 60, 0, "2026-10-14 21:40"]]
OK_DEF = lambda r, b: [["D-410", r, b, "Low", "Open", "UI"], ["D-405", r, b, "Critical", "Closed", "Payments"],
                       ["D-402", r, b, "Medium", "Resolved", "API"]]
sec = lambda r, fid, sev, appr=False, exp=None: {"release_id": r, "finding_id": fid, "severity": sev,
                                                 "exception_approved": appr, "expires_on": exp}
OK_SEC = lambda r: [sec(r, "F-201", "Low")]
AS_OF = "2026-10-15 09:00"


def fields(r, b, **kw):
    return {"release_id": r, "build_id": b, "environment": "production", "release_type": "minor",
            "checklist": "Standard Release Checklist", **kw}


def scenario(name, desc, expected, f, tests=None, defects=None, security=None):
    d = ROOT / "scenarios" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"description": desc, "expected": expected, "fields": f, "as_of": AS_OF}, indent=2))
    if tests is not None:
        with open(d / "test_results.csv", "w", newline="") as fh:
            w = csv.writer(fh); w.writerow(T_HDR); w.writerows(tests)
    if defects is not None:
        with open(d / "defects.csv", "w", newline="") as fh:
            w = csv.writer(fh); w.writerow(D_HDR); w.writerows(defects)
    if security is not None:
        (d / "security_findings.json").write_text(json.dumps(security, indent=2))


def main():
    pol = ROOT / "policies"
    pol.mkdir(parents=True, exist_ok=True)
    (pol / "release_criteria_standard.md").unlink(missing_ok=True)
    # PDF (standard) via reportlab, DOCX (hotfix) via python-docx
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    c = canvas.Canvas(str(pol / "release_criteria_standard.pdf"), pagesize=A4)
    y = 800
    for line in STD.splitlines():
        c.setFont("Helvetica-Bold" if line[:2].strip(".").isdigit() or line.startswith("Release Criteria") else "Helvetica", 10)
        c.drawString(50, y, line)
        y -= 16
    c.save()
    from docx import Document
    d = Document()
    for line in HOT.splitlines():
        d.add_paragraph(line)
    d.save(str(pol / "release_criteria_hotfix.docx"))

    scenario("complete_passing", "All gates satisfied", "GO", fields("R2.5", "B120"), OK_TESTS("R2.5", "B120"),
             OK_DEF("R2.5", "B120"), OK_SEC("R2.5"))
    scenario("critical_defect", "Open Critical defect on build B118 (official sample rows)", "NO-GO", fields("R2.4", "B118"),
             [["R2.4", "B118", "regression", 420, 410, 10, "2026-10-14 22:10"], ["R2.4", "B118", "smoke", 60, 60, 0, "2026-10-14 21:40"]],
             [["D-311", "R2.4", "B118", "Critical", "Open", "Payments"], ["D-290", "R2.4", "B118", "Low", "Open", "UI"]],
             [sec("R2.4", "F-101", "Medium")])
    scenario("failed_tests", "Pass rate below threshold", "NO-GO", fields("R2.5", "B120"),
             [["R2.5", "B120", "regression", 420, 380, 40, "2026-10-14 22:10"], ["R2.5", "B120", "smoke", 60, 60, 0, "2026-10-14 21:40"]],
             OK_DEF("R2.5", "B120"), OK_SEC("R2.5"))
    scenario("stale_evidence", "Test run older than allowed age", "NO-GO", fields("R2.5", "B120"),
             [["R2.5", "B120", "regression", 420, 412, 8, "2026-10-10 22:10"], ["R2.5", "B120", "smoke", 60, 60, 0, "2026-10-10 21:40"]],
             OK_DEF("R2.5", "B120"), OK_SEC("R2.5"))
    scenario("zero_executed", "executed = 0 in every suite", "NO-GO", fields("R2.5", "B120"),
             [["R2.5", "B120", "regression", 0, 0, 0, "2026-10-14 22:10"], ["R2.5", "B120", "smoke", 0, 0, 0, "2026-10-14 21:40"]],
             OK_DEF("R2.5", "B120"), OK_SEC("R2.5"))
    scenario("security_finding", "Critical finding; an approved exception is not eligible for Critical", "NO-GO",
             fields("R2.5", "B120"), OK_TESTS("R2.5", "B120"), OK_DEF("R2.5", "B120"),
             [sec("R2.5", "F-102", "Critical", True, "2026-12-31")])
    scenario("security_exception", "High finding with approved, unexpired exception (policy permits)", "CONDITIONAL GO",
             fields("R2.6", "B130"), OK_TESTS("R2.6", "B130"), OK_DEF("R2.6", "B130"),
             [sec("R2.6", "F-301", "High", True, "2026-12-31")])
    scenario("expired_exception", "High finding whose approved exception has expired", "NO-GO", fields("R2.6", "B130"),
             OK_TESTS("R2.6", "B130"), OK_DEF("R2.6", "B130"), [sec("R2.6", "F-301", "High", True, "2026-10-01")])
    scenario("wrong_build", "Evidence files belong to B117, assessment requested for B118", "NO-GO", fields("R2.4", "B118"),
             OK_TESTS("R2.4", "B117"), OK_DEF("R2.4", "B117"), OK_SEC("R2.4"))
    scenario("missing_evidence", "Only test results supplied", "NO-GO", fields("R2.5", "B120"), OK_TESTS("R2.5", "B120"))


if __name__ == "__main__":
    main()
