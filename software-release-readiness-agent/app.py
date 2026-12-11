"""Flask REST API + Enterprise Release Governance UI host.
All decision outputs come from agent/graph.py; the frontend contains zero decision logic.
"""
import json
import os
import re
import shutil
import uuid
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory

from agent import ReleaseReadinessAgent
from agent.graph import KINDS
from agent.policy_qa import PolicyQAService
from agent.tools import inspect_workspace_evidence, tool_schemas

ROOT = Path(__file__).resolve().parent
DEMO_FILES = {
    "test_results.csv": "tests",
    "defects.csv": "defects",
    "security_findings.json": "security",
}
NAME_RE = re.compile(r"[^A-Za-z0-9._\-]")


def create_app(data_dir=None, policy_dir=None, kb_dir=None):
    app = Flask(__name__, static_folder=str(ROOT / "static"), static_url_path="/static")
    app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024

    pol_dir = Path(policy_dir) if policy_dir else Path(os.environ.get("RRA_POLICY_DIR", ROOT / "sample_data" / "policies"))
    knowledge_dir = Path(kb_dir) if kb_dir else Path(os.environ.get("RRA_KB_DIR", ROOT / "sample_data" / "knowledge_base"))
    agent = ReleaseReadinessAgent(
        data_dir or os.environ.get("RRA_DATA_DIR", ROOT / "data"),
        policy_dirs=[pol_dir],
        kb_dirs=[knowledge_dir],
    )
    app.agent = agent
    app.kb_dir = knowledge_dir

    def err(msg, code=400):
        return jsonify({"error": msg}), code

    def evidence_for(tid, state=None):
        st = state or agent.get_state(tid)
        rel = st.get("release") or {}
        ws = agent.workspace(tid)
        return inspect_workspace_evidence(ws, rel.get("release_id"), rel.get("build_id"))

    @app.errorhandler(413)
    def too_big(_):
        return err("file too large (limit 10 MB)", 413)

    @app.get("/")
    def index():
        return send_from_directory(app.static_folder, "index.html")

    @app.get("/api/health")
    def health():
        ret = agent.get_retriever()
        qa = PolicyQAService(ret)
        ok, msg, _models = qa.llm_client.check_availability()
        return jsonify({
            "status": "ok",
            "checklists": ret.checklists(),
            "organizational_policies": ret.organizational_policies(),
            "policy_targets": ret.policy_targets(),
            "policy_documents": len(agent.policy_files()),
            "ollama": {"available": ok, "message": msg, "model": qa.llm_client.model},
        })

    @app.get("/api/dashboard")
    def dashboard():
        return jsonify(agent.store.get_dashboard_stats())

    @app.post("/api/threads")
    def new_thread():
        tid = uuid.uuid4().hex[:12]
        agent.workspace(tid)
        return jsonify({"thread_id": tid})

    @app.get("/api/threads/<tid>")
    def thread(tid):
        try:
            agent.workspace(tid)
        except ValueError as e:
            return err(str(e))
        st = agent.get_state(tid)
        return jsonify({
            "state": st,
            "checklists": agent.available_checklists(tid),
            "evidence_inventory": evidence_for(tid, st),
        })

    @app.get("/api/threads/<tid>/evidence")
    def thread_evidence(tid):
        try:
            agent.workspace(tid)
        except ValueError as e:
            return err(str(e))
        st = agent.get_state(tid)
        rel = st.get("release") or {}
        rel_id = request.args.get("release_id") or rel.get("release_id")
        bld_id = request.args.get("build_id") or rel.get("build_id")
        return jsonify(inspect_workspace_evidence(agent.workspace(tid), rel_id, bld_id))

    @app.delete("/api/threads/<tid>/evidence/<kind>/<filename>")
    def delete_evidence(tid, kind, filename):
        if kind not in KINDS:
            return err(f"kind must be one of {sorted(KINDS)}")
        safe_name = NAME_RE.sub("_", os.path.basename(filename))
        try:
            ws = agent.workspace(tid)
        except ValueError as e:
            return err(str(e))
        target = (ws / kind / safe_name).resolve()
        folder = (ws / kind).resolve()
        if target.parent != folder or not target.is_file():
            return err("evidence file not found", 404)
        target.unlink()
        st = agent.invalidate_thread(tid, reason=f"Evidence deleted: {kind}/{safe_name}")
        return jsonify({
            "deleted": f"{kind}/{safe_name}",
            "state": st,
            "checklists": agent.available_checklists(tid),
            "evidence_inventory": evidence_for(tid, st),
        })

    @app.post("/api/threads/<tid>/invalidate")
    def invalidate_thread_route(tid):
        b = request.get_json(silent=True) or {}
        reason = str(b.get("reason", "Release scope or evidence modified")).strip()[:300]
        try:
            st = agent.invalidate_thread(tid, reason=reason)
        except ValueError as e:
            return err(str(e))
        return jsonify({"state": st, "evidence_inventory": evidence_for(tid, st)})

    @app.post("/api/chat")
    def chat():
        b = request.get_json(silent=True) or {}
        tid = b.get("thread_id") or uuid.uuid4().hex[:12]
        try:
            out = agent.handle(tid, str(b.get("message", ""))[:2000], b.get("fields") or {})
        except ValueError as e:
            return err(str(e))
        return jsonify({
            "thread_id": tid,
            **out,
            "checklists": agent.available_checklists(tid),
            "evidence_inventory": evidence_for(tid, out["state"]),
        })

    @app.post("/api/upload")
    def upload():
        tid = request.form.get("thread_id", "")
        kind = request.form.get("kind", "")
        f = request.files.get("file")
        if kind not in KINDS:
            return err(f"kind must be one of {sorted(KINDS)}")
        if not f or not f.filename:
            return err("no file provided")
        name = NAME_RE.sub("_", os.path.basename(f.filename))
        if Path(name).suffix.lower() not in KINDS[kind]:
            return err(f"{kind} accepts only {sorted(KINDS[kind])}")
        try:
            ws = agent.workspace(tid)
        except ValueError as e:
            return err(str(e))
        dest = ws / kind / name
        replaced = dest.exists()
        f.save(dest)
        st = agent.invalidate_thread(
            tid,
            reason=f"Evidence {'replaced' if replaced else 'uploaded'}: {kind}/{name}",
        )
        rel_id = request.form.get("release_id") or (st.get("release") or {}).get("release_id")
        bld_id = request.form.get("build_id") or (st.get("release") or {}).get("build_id")
        return jsonify({
            "saved": f"{kind}/{name}",
            "replaced": replaced,
            "state": st,
            "checklists": agent.available_checklists(tid),
            "evidence_inventory": inspect_workspace_evidence(ws, rel_id, bld_id),
        })

    @app.get("/api/demo")
    def demos():
        out = []
        for d in sorted((ROOT / "sample_data" / "scenarios").glob("*/meta.json")):
            m = json.loads(d.read_text(encoding="utf-8"))
            out.append({
                "name": d.parent.name,
                "description": m["description"],
                "expected": m.get("expected"),
                "fields": m.get("fields"),
            })
        return jsonify(out)

    @app.post("/api/demo/load")
    def demo_load():
        b = request.get_json(silent=True) or {}
        name = str(b.get("scenario", ""))
        src = ROOT / "sample_data" / "scenarios" / name
        if NAME_RE.sub("", name) != name or not (src / "meta.json").exists():
            return err("unknown scenario")
        tid = b.get("thread_id", "")
        try:
            ws = agent.workspace(tid)
        except ValueError as e:
            return err(str(e))
        for sub in ("tests", "defects", "security"):
            for old in (ws / sub).glob("*"):
                if old.is_file():
                    old.unlink()
        for fn, sub in DEMO_FILES.items():
            if (src / fn).exists():
                shutil.copy(src / fn, ws / sub / fn)
        m = json.loads((src / "meta.json").read_text(encoding="utf-8"))
        fields_out = {**m["fields"], "as_of": m["as_of"]}
        st = agent.invalidate_thread(tid, reason=f"Demo scenario loaded: {name}")
        return jsonify({
            "fields": fields_out,
            "scenario": name,
            "description": m.get("description"),
            "state": st,
            "evidence_inventory": inspect_workspace_evidence(
                ws, fields_out.get("release_id"), fields_out.get("build_id")
            ),
        })

    @app.get("/api/assessments")
    def assessments():
        return jsonify(agent.store.list_assessments(
            request.args.get("release_id"),
            request.args.get("build_id"),
            request.args.get("recommendation"),
        ))

    @app.get("/api/assessments/<aid>")
    def assessment(aid):
        a = agent.store.get_assessment(aid)
        return jsonify(a) if a else err("assessment not found", 404)

    @app.post("/api/assessments/<aid>/human-decision")
    def record_human_decision(aid):
        b = request.get_json(silent=True) or {}
        try:
            res = agent.store.record_human_decision(
                aid,
                str(b.get("decision", "")).strip(),
                str(b.get("reviewer", "")).strip(),
                str(b.get("notes", ""))[:1000],
            )
            return jsonify(res)
        except KeyError as e:
            return err(str(e), 404)
        except ValueError as e:
            return err(str(e), 400)

    @app.get("/api/policies")
    def policies():
        tid = request.args.get("thread_id")
        try:
            return jsonify(agent.available_policies(tid if tid else None))
        except ValueError as e:
            return err(str(e))

    @app.post("/api/policy-qa")
    def policy_qa():
        b = request.get_json(silent=True) or {}
        q = str(b.get("question", "")).strip()
        if not q:
            return err("question is required", 400)
        tid = b.get("thread_id")
        try:
            ret = agent.get_retriever(tid if tid else None)
        except ValueError as e:
            return err(str(e))
        use_llm = bool(b.get("use_llm", True))
        qa = PolicyQAService(ret)
        return jsonify(qa.answer_question(q, use_llm=use_llm))

    @app.get("/api/tools")
    def tools():
        return jsonify(tool_schemas())

    return app


if __name__ == "__main__":
    create_app().run(
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", 5000)),
        debug=os.environ.get("FLASK_DEBUG", "").lower() in ("1", "true"),
    )
