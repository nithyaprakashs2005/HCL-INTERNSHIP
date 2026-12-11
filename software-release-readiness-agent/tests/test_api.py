"""HTTP REST API integration tests covering dashboard, uploads, assessments, human sign-off, and Policy Q&A."""
import io
import json
from pathlib import Path

from app import create_app

ROOT = Path(__file__).resolve().parent.parent


def client(tmp_path):
    return create_app(
        tmp_path / "d",
        ROOT / "sample_data" / "policies",
        ROOT / "sample_data" / "knowledge_base",
    ).test_client()


def test_end_to_end_dashboard_history_and_human_decision(tmp_path):
    c = client(tmp_path)
    assert b"Release Governance" in c.get("/").data

    dash0 = c.get("/api/dashboard").get_json()
    assert dash0["total_assessments"] == 0

    tid = c.post("/api/threads").get_json()["thread_id"]
    r = c.post("/api/demo/load", json={"thread_id": tid, "scenario": "critical_defect"}).get_json()
    out = c.post("/api/chat", json={"thread_id": tid, "message": "assess", "fields": r["fields"]}).get_json()
    assert out["state"]["recommendation"] == "NO-GO"
    aid = out["state"]["assessment"]["assessment_id"]

    # Dashboard reflects real stored record
    dash1 = c.get("/api/dashboard").get_json()
    assert dash1["total_assessments"] == 1
    assert dash1["no_go_count"] == 1
    assert dash1["critical_blockers"] >= 1
    assert dash1["recent_activity"][0]["assessment_id"] == aid

    # Human decision sign-off stored separately without deployment
    hd = c.post(
        f"/api/assessments/{aid}/human-decision",
        json={"decision": "HOLD_RELEASE", "reviewer": "Release Lead", "notes": "Waiting on D-311 fix"},
    )
    assert hd.status_code == 200
    assert hd.get_json()["deployment_triggered"] is False

    got = c.get(f"/api/assessments/{aid}").get_json()
    assert got["blocking_findings"] and got["deployment_triggered"] is False
    assert got["human_decision"]["decision"] == "HOLD_RELEASE"
    assert c.get("/api/assessments?release_id=R2.4&recommendation=NO-GO").get_json()[0]["assessment_id"] == aid
    assert c.get("/api/assessments/ASM-nope").status_code == 404


def test_upload_guardrails_delete_and_processing(tmp_path):
    c = client(tmp_path)
    tid = "up1"
    sc = ROOT / "sample_data" / "scenarios" / "complete_passing"
    for kind, fn in (("tests", "test_results.csv"), ("defects", "defects.csv"), ("security", "security_findings.json")):
        r = c.post("/api/upload", data={"thread_id": tid, "kind": kind, "file": (io.BytesIO((sc / fn).read_bytes()), fn)})
        assert r.status_code == 200

    assert c.post("/api/upload", data={"thread_id": tid, "kind": "tests", "file": (io.BytesIO(b"x"), "evil.exe")}).status_code == 400
    assert c.post("/api/upload", data={"thread_id": "../x", "kind": "tests", "file": (io.BytesIO(b"a"), "a.csv")}).status_code == 400

    inv = c.get(f"/api/threads/{tid}/evidence?release_id=R2.5&build_id=B120").get_json()
    assert inv["tests"]["validation"]["status"] == "ok"
    assert inv["defects"]["validation"]["status"] == "ok"
    assert inv["security"]["validation"]["status"] == "ok"

    fields = json.loads((sc / "meta.json").read_text(encoding="utf-8"))["fields"]
    out = c.post("/api/chat", json={"thread_id": tid, "message": "go", "fields": {**fields, "as_of": "2026-10-15 09:00"}}).get_json()
    assert out["state"]["recommendation"] == "GO"
    assert "tests/" in "".join(p.as_posix() for p in (tmp_path / "d" / "threads" / tid).rglob("test_results.csv"))

    # Delete evidence file works safely
    del_res = c.delete(f"/api/threads/{tid}/evidence/security/security_findings.json")
    assert del_res.status_code == 200
    assert del_res.get_json()["evidence_inventory"]["security"]["count"] == 0
    assert len(c.get("/api/tools").get_json()) >= 8


def test_policies_and_policy_qa_endpoints(tmp_path):
    c = client(tmp_path)
    pols = c.get("/api/policies").get_json()
    assert "Standard Release Checklist" in pols["checklists"]
    assert any(d["source"] == "release_criteria.pdf" for d in pols["documents"])

    good = c.post("/api/policy-qa", json={"question": "How long can a security exception remain valid?", "use_llm": False}).get_json()
    assert good["sufficient_evidence"] is True
    assert good["citations"]

    bad = c.post("/api/policy-qa", json={"question": "What is the recipe for chocolate chip cookies?", "use_llm": False}).get_json()
    assert bad["sufficient_evidence"] is False
    assert "Insufficient policy evidence found." in bad["answer"]
