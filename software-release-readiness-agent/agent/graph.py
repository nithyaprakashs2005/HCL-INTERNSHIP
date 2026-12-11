"""Release Readiness Agent: explicit state graph with conditional routing.

intake -> check_missing -(missing)-> ask -> respond
                        -(ok)-> retrieve_policy -> grade_retrieval -(insufficient, bounded)-> rewrite_query -> retrieve_policy
                                                                    -(sufficient / retries exhausted)-> load_evidence
       -> evaluate -> route_decision -> {no_go | conditional_go | go} -> save_assessment -> respond

The recommendation is strictly advisory. No node, tool, or code path can deploy software."""
import re
from datetime import datetime, timezone
from pathlib import Path

from . import gates as G
from .policy import (
    format_conflict_details,
    missing_required,
    parse_params,
    reconcile_mandatory_requirements,
)
from .retriever import DOC_EXTS, PolicyRegistry, Retriever, applicable, norm_env
from .store import Store
from .tools import ID_RE, call_tool, compute_workspace_fingerprint, fingerprint

REQUIRED = ["release_id", "build_id", "environment", "checklist"]
MAX_REWRITES = 2
TOPICS = {
    "mandatory_gates": {
        "query": "mandatory release gates required test suites evidence age",
        "expand": "must pass failure missing stale evidence maximum age hours required suites",
        "params": ["required_suites", "max_evidence_age_hours"],
    },
    "pass_rate": {
        "query": "pass-rate threshold minimum pass rate",
        "expand": "percentage tests passed minimum overall advisory target",
        "params": ["min_pass_rate"],
    },
    "defect_severity": {
        "query": "defect severity definitions blocking severities",
        "expand": "critical high medium low blocking open defects",
        "params": ["blocking_defect_severities"],
    },
    "security_exceptions": {
        "query": "security exception rules approved expires",
        "expand": "security findings exception approved unexpired severity eligible permitted",
        "params": ["security_blocking_severities", "security_exceptions_permitted", "security_exception_severities"],
    },
}
DEPLOY_RE = re.compile(
    r"\b(deploy\w*|go live|roll\s?out|promote|release it|ship (?:it|this)|"
    r"trigger (?:the )?(?:release|deploy\w*))\b|\bpush\b.{0,25}\b(?:prod|production|live)\b",
    re.I,
)
TID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
KINDS = {"tests": {".csv", ".xlsx"}, "defects": {".csv", ".xlsx"}, "security": {".json"}, "policies": DOC_EXTS}


def now_iso():
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=" ", timespec="minutes")


def new_state(tid):
    return {
        "thread_id": tid,
        "messages": [],
        "release": {k: None for k in REQUIRED + ["release_type"]},
        "as_of": None,
        "readiness_status": "AWAITING_INFORMATION",
        "missing_fields": [],
        "previous_assessment": None,
        **_empty_results(),
    }


def _empty_results():
    return {
        "evidence": {},
        "evidence_timestamps": {},
        "evidence_issues": [],
        "test_metrics": None,
        "defect_analysis": None,
        "security_analysis": None,
        "gate_results": [],
        "advisory": None,
        "blockers": [],
        "policy_params": {},
        "policy_refs": [],
        "policy_conflicts": [],
        "gate_reconciliation": None,
        "retrieval": None,
        "recommendation": None,
        "confidence": None,
        "explanation": None,
        "assessment": None,
        "evidence_refresh": None,
        "stale_reason": None,
        "error_message": None,
        "workspace_fingerprint": None,
        "trace": [],
        "tool_calls": [],
    }


def parse_message(msg, checklists):
    """Extract release metadata hints from a natural-language user message."""
    out, low = {}, msg.lower()
    m = re.search(r"\brelease(?:\s*id)?\s*[:=#]?\s*([A-Za-z]?\d[\w.\-]*)", msg, re.I) or re.search(
        r"\b(R\d+(?:\.\d+)+)\b", msg
    )
    if m:
        out["release_id"] = m.group(1).rstrip(".-_")
    m = re.search(r"\bbuild(?:\s*id)?\s*[:=#]?\s*([A-Za-z]?\d[\w.\-]*)", msg, re.I) or re.search(r"\b(B\d+)\b", msg)
    if m:
        out["build_id"] = m.group(1).rstrip(".-_")
    m = re.search(r"\benv(?:ironment)?\s*[:=]\s*(\w+)", msg, re.I) or re.search(
        r"\b(production|prod|staging|stage|uat|development|dev)\b", msg, re.I
    )
    if m:
        out["environment"] = m.group(1)
    m = (
        re.search(r"\brelease type\s*[:=]?\s*(\w+)", msg, re.I)
        or re.search(r"\b(hotfix|major|minor|patch)\s+release\b", msg, re.I)
        or re.search(r"\b(hotfix)\b", msg, re.I)
    )
    if m:
        out["release_type"] = m.group(1)
    for n in checklists:
        if n.lower() in low:
            out["checklist"] = n
            break
    else:
        m = re.search(r"\b([a-z]+)\s+(?:release\s+)?checklist\b", low)
        if m:
            hit = [n for n in checklists if m.group(1) in n.lower()]
            if hit:
                out["checklist"] = hit[0]
        m = re.search(r"checklist\s*[:=]\s*([^\n,;]+)", msg, re.I)
        if m and "checklist" not in out:
            out["checklist"] = m.group(1).strip()
    m = re.search(r"as[- ]of\s*[:=]?\s*(\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2})?)", msg, re.I)
    if m:
        out["as_of"] = m.group(1)
    return out


def _build_explanation(s):
    """Create a structured, evidence-grounded explanation of the agent's recommendation."""
    rel = s["release"]
    rec = s["recommendation"]
    gates = s["gate_results"]
    passed = [g for g in gates if g["status"] == "PASS"]
    failed = [g for g in gates if g["status"] == "FAIL"]
    unconf = [g for g in gates if g["status"] == "UNCONFIRMED"]
    cond = [g for g in gates if g["status"] == "CONDITIONAL"]
    ev = s["evidence"]

    if rec == "GO":
        summary = (
            f"Release {rel['release_id']} (Build {rel['build_id']}, {rel['environment']}) satisfies all "
            f"{len(gates)} mandatory gates under '{rel['checklist']}' using valid, fresh evidence."
        )
    elif rec == "CONDITIONAL GO":
        summary = (
            f"Release {rel['release_id']} (Build {rel['build_id']}, {rel['environment']}) meets mandatory gates "
            f"with {len(cond)} conditional gate(s) covered by an explicitly permitted, valid security exception."
        )
    else:
        summary = (
            f"Release {rel['release_id']} (Build {rel['build_id']}, {rel['environment']}) is recommended NO-GO: "
            f"{len(failed)} gate(s) failed and {len(unconf)} gate(s) remain unconfirmed."
        )

    reasons = []
    for g in failed + unconf + cond:
        ref_str = f" [Policy: {'; '.join(g['policy_refs'])}]" if g.get("policy_refs") else ""
        ev_str = f" [Evidence: {', '.join(g['evidence_refs'][:3])}]" if g.get("evidence_refs") else ""
        reasons.append(f"{g['id']} ({g['display_status']}): {g['reason']}{ref_str}{ev_str}")
    if not reasons and passed:
        reasons.append(f"All {len(passed)} mandatory gates passed with verified policy and evidence references.")

    ok_kinds = sum(1 for k in ("tests", "defects", "security") if (ev.get(k) or {}).get("status") == "ok")
    completeness = {
        "tests": (ev.get("tests") or {}).get("status", "missing"),
        "defects": (ev.get("defects") or {}).get("status", "missing"),
        "security": (ev.get("security") or {}).get("status", "missing"),
        "policy": (s.get("retrieval") or {}).get("grade", "unverified"),
        "percent_complete": round((ok_kinds / 3) * 100),
    }

    return {
        "headline": f"{rec} — {rel['release_id']} / {rel['build_id']} ({rel['environment']})",
        "summary": summary,
        "reasons": reasons,
        "missing_or_stale": s.get("evidence_issues") or [],
        "evidence_completeness": completeness,
        "advisory_boundary": (
            "Advisory recommendation only. A human release manager owns the final Go/No-Go decision and any deployment."
        ),
    }


class ReleaseReadinessAgent:
    """State-machine release readiness decision support agent."""

    def __init__(self, data_dir, policy_dirs=None, kb_dirs=None):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.store = Store(self.data_dir / "agent.db")
        self.policy_dirs = [Path(p) for p in (policy_dirs or [])]
        self.kb_dirs = [Path(p) for p in (kb_dirs or [])]

    def workspace(self, tid):
        if not TID_RE.match(tid or ""):
            raise ValueError("invalid thread id")
        ws = self.data_dir / "threads" / tid
        for sub in KINDS:
            (ws / sub).mkdir(parents=True, exist_ok=True)
        return ws

    def policy_registry(self, tid=None):
        ws_pol = (self.workspace(tid) / "policies") if tid else None
        return PolicyRegistry(policy_dirs=self.policy_dirs, kb_dirs=self.kb_dirs, workspace_policy_dir=ws_pol)

    def get_retriever(self, tid=None):
        return Retriever(self.policy_registry(tid))

    def policy_files(self, tid=None):
        return self.policy_registry(tid).paths

    def available_checklists(self, tid=None):
        return self.get_retriever(tid).policy_targets()

    def available_policies(self, tid=None):
        ret = self.get_retriever(tid)
        return {
            "checklists": ret.checklists(),
            "organizational_policies": ret.organizational_policies(),
            "policy_targets": ret.policy_targets(),
            "documents": ret.documents_summary(),
        }

    def _snapshot_assessment(self, s, reason=None, mark_stale=False):
        """Capture any active completed assessment as historical/stale without deleting it."""
        asm = s.get("assessment")
        rec = s.get("recommendation")
        if not asm and not rec:
            return s.get("previous_assessment")
        aid = (asm or {}).get("assessment_id")
        if mark_stale and aid:
            self.store.mark_assessment_stale(aid, reason or "Underlying evidence or policy changed")
        rel = s.get("release") or {}
        return {
            "assessment_id": aid,
            "release_id": rel.get("release_id"),
            "build_id": rel.get("build_id"),
            "environment": rel.get("environment"),
            "checklist": rel.get("checklist"),
            "recommendation": rec,
            "created_at": (asm or {}).get("created_at"),
            "as_of": s.get("as_of_used"),
            "is_stale": bool(mark_stale),
            "stale_reason": reason if mark_stale else None,
            "status": "HISTORICAL_STALE" if mark_stale else "HISTORICAL_PRESERVED",
        }

    def invalidate_thread(self, tid, reason="Underlying evidence or applicable policy changed"):
        """Invalidate any active recommendation in a thread when evidence, policy, or scope changes.
        Preserves the prior assessment as historical/stale in storage and thread state.
        """
        ws = self.workspace(tid)
        s = self.store.load_thread(tid) or new_state(tid)
        has_active = bool(
            s.get("recommendation")
            or s.get("assessment")
            or str(s.get("readiness_status", "")).startswith("EVALUATED_")
        )
        if not has_active:
            if s.get("readiness_status") == "STALE_REASSESSMENT_REQUIRED":
                s["stale_reason"] = reason
                self.store.save_thread(tid, s)
            return s
        s["previous_assessment"] = self._snapshot_assessment(s, reason=reason, mark_stale=True)
        s.update({k: v for k, v in _empty_results().items() if k not in ("trace", "tool_calls")})
        s["readiness_status"] = "STALE_REASSESSMENT_REQUIRED"
        s["stale_reason"] = reason
        s["workspace_fingerprint"] = compute_workspace_fingerprint(ws, self.policy_files(tid))
        self.store.save_thread(tid, s)
        return s

    def sync_thread_freshness(self, tid):
        """Check whether disk evidence or policy documents changed since the thread's last evaluation."""
        ws = self.workspace(tid)
        s = self.store.load_thread(tid)
        if not s:
            return new_state(tid)
        has_active = bool(
            s.get("recommendation")
            or s.get("assessment")
            or str(s.get("readiness_status", "")).startswith("EVALUATED_")
        )
        if has_active and s.get("workspace_fingerprint"):
            cur_fp = compute_workspace_fingerprint(ws, self.policy_files(tid))
            if cur_fp != s["workspace_fingerprint"]:
                return self.invalidate_thread(
                    tid,
                    reason="Underlying evidence or applicable policy changed since last evaluation",
                )
        return s

    def get_state(self, tid):
        return self.sync_thread_freshness(tid)

    def handle(self, thread_id, message="", fields=None):
        ws = self.workspace(thread_id)
        s = self.sync_thread_freshness(thread_id)
        prior_snapshot = self._snapshot_assessment(s, mark_stale=False)
        s["messages"].append({"role": "user", "content": message})
        s["trace"], s["tool_calls"], s["evidence_refresh"] = [], [], None
        s["error_message"] = None
        ctx = {
            "ws": ws,
            "message": message,
            "fields": fields or {},
            "errors": [],
            "reply": "",
            "deploy": bool(DEPLOY_RE.search(message or "")),
            "retriever": self.get_retriever(thread_id),
            "prior_snapshot": prior_snapshot,
            "workspace_fp": compute_workspace_fingerprint(ws, self.policy_files(thread_id)),
        }
        node = "intake"
        try:
            for _ in range(40):
                if node is None:
                    break
                s["trace"].append(node)
                node = getattr(self, "n_" + node)(s, ctx)
        except Exception as e:
            err_msg = f"{type(e).__name__}: {e}"
            if ctx.get("prior_snapshot"):
                s["previous_assessment"] = ctx["prior_snapshot"]
            s.update({k: v for k, v in _empty_results().items() if k not in ("trace", "tool_calls")})
            s["readiness_status"] = "ERROR"
            s["error_message"] = err_msg
            ctx["reply"] = (
                f"Assessment error: {err_msg}. No current recommendation was produced; "
                "any previous completed assessment remains preserved in history."
            )
        s["messages"].append({"role": "assistant", "content": ctx["reply"]})
        s["deployment_request_declined"] = ctx["deploy"]
        self.store.save_thread(thread_id, s)
        return {"reply": ctx["reply"], "state": s}

    def _call(self, s, name, **kw):
        r = call_tool(name, **kw)
        s["tool_calls"].append({"tool": name, "ok": r["ok"], "error": r.get("error")})
        if not r["ok"]:
            raise RuntimeError(f"tool {name} failed: {r['error']}")
        return r["result"]

    def n_intake(self, s, ctx):
        rel, names = s["release"], ctx["retriever"].policy_targets()
        new = parse_message(ctx["message"], names)
        for k, v in ctx["fields"].items():
            if v not in (None, "") and k in REQUIRED + ["release_type", "as_of"]:
                new[k] = str(v).strip()
        if ctx["fields"].get("as_of") == "":
            s["as_of"] = None
        if ctx["fields"].get("release_type") == "":
            rel["release_type"] = None
        changed = []
        for k, v in new.items():
            if k == "as_of":
                if G.parse_ts(v) is None:
                    ctx["errors"].append(f"as_of '{v}' is not a valid timestamp")
                elif s["as_of"] != v:
                    s["as_of"] = v
                    changed.append(k)
                continue
            if k in ("release_id", "build_id") and not ID_RE.match(v):
                ctx["errors"].append(f"invalid {k} '{v}' (letters, digits, '.', '-', '_' only)")
                continue
            if k == "environment":
                if not norm_env(v):
                    ctx["errors"].append(
                        f"unsupported environment '{v}' (production, staging, uat, qa, development, test)"
                    )
                    continue
                v = norm_env(v)
            if k == "release_type":
                v = v.lower()
            if k == "checklist":
                hit = [n for n in names if n.lower() == v.lower() or v.lower() in n.lower()]
                if not hit:
                    ctx["errors"].append(f"unknown checklist '{v}'. Available: {', '.join(names) or 'none'}")
                    continue
                v = hit[0]
            if rel[k] != v:
                if k == "build_id" and rel[k]:
                    s["evidence_refresh"] = (
                        f"Build changed {rel[k]} -> {v}: previous evidence and results discarded; evidence reloaded."
                    )
                elif k == "release_id" and rel[k]:
                    s["evidence_refresh"] = f"Release changed {rel[k]} -> {v}: previous evidence and results discarded."
                rel[k] = v
                changed.append(k)
        if changed:
            if s.get("recommendation") or s.get("assessment"):
                reason = s.get("evidence_refresh") or f"Release parameters changed ({', '.join(changed)})"
                s["previous_assessment"] = self._snapshot_assessment(s, reason=reason, mark_stale=True)
                ctx["prior_snapshot"] = s["previous_assessment"]
            s.update({k: v for k, v in _empty_results().items() if k not in ("trace", "tool_calls", "evidence_refresh")})
            s["readiness_status"] = "AWAITING_INFORMATION"
        return "check_missing"

    def n_check_missing(self, s, ctx):
        miss = [k for k in REQUIRED if not s["release"].get(k)]
        if not ctx["retriever"].chunks:
            miss.append("release_criteria_document")
        s["missing_fields"] = miss
        if miss:
            return "ask"
        s["retrieval"] = {
            "attempt": 0,
            "max_rewrites": MAX_REWRITES,
            "mode": "unfiltered",
            "top_k": 1,
            "filters_used": None,
            "queries": {t: v["query"] for t, v in TOPICS.items()},
            "history": [],
            "grade": None,
            "rejected": [],
            "missing_params": [],
        }
        return "retrieve_policy"

    def n_ask(self, s, ctx):
        s["readiness_status"] = "AWAITING_INFORMATION"
        names = ctx["retriever"].policy_targets()
        q = {
            "release_id": "release ID (e.g. R2.4)",
            "build_id": "build ID (e.g. B118)",
            "environment": "target environment (production, staging, uat, qa, ...)",
            "checklist": "applicable release checklist (available: " + (", ".join(names) or "none loaded") + ")",
            "release_criteria_document": "a release criteria document (PDF/DOCX) - upload one",
        }
        ctx["ask"] = [q[m] for m in s["missing_fields"]]
        return "respond"

    def _target(self, s):
        r = s["release"]
        return {"checklist": r["checklist"], "environment": r["environment"], "release_type": r["release_type"]}

    def n_retrieve_policy(self, s, ctx):
        R = s["retrieval"]
        ctx["hits"] = {t: ctx["retriever"].search(q, R["filters_used"], R["top_k"]) for t, q in R["queries"].items()}
        R["history"].append({
            "attempt": R["attempt"],
            "mode": R["mode"],
            "top_k": R["top_k"],
            "retrieved": {t: [h["id"] for h in hs] for t, hs in ctx["hits"].items()},
        })
        return "grade_retrieval"

    def n_grade_retrieval(self, s, ctx):
        R, target = s["retrieval"], self._target(s)
        good, rejected = {}, []
        for t, hits in ctx["hits"].items():
            for h in hits:
                ok, why = applicable(h, target)
                if ok:
                    good[h["id"]] = h
                else:
                    rejected.append({"chunk_id": h["id"], "topic": t, "reasons": why})
        chunks_list = list(good.values())
        params, refs, found, conflicts = parse_params(chunks_list)
        recon = reconcile_mandatory_requirements(chunks_list)
        conflict_details = format_conflict_details(conflicts)
        miss = missing_required(params)
        has_issues = bool(miss or conflict_details or recon["unmapped_requirements"])
        R.update(
            rejected=rejected,
            missing_params=miss,
            conflicts=conflict_details,
            unmapped_requirements=recon["unmapped_requirements"],
            grade="sufficient" if not has_issues else ("conflicting" if conflict_details else "insufficient"),
        )
        R["history"][-1].update(
            grade=R["grade"],
            missing=miss,
            conflicts=[c["param"] for c in conflict_details],
            rejected=[r["chunk_id"] for r in rejected],
        )
        s["policy_params"], ctx["policy_refs_text"] = params, refs
        s["policy_refs"] = list(found.values())
        s["policy_conflicts"] = conflict_details
        s["gate_reconciliation"] = recon
        ctx["conflicts_raw"] = conflicts
        if not miss and not conflict_details and not recon["unmapped_requirements"]:
            return "load_evidence"
        if R["attempt"] < R["max_rewrites"]:
            return "rewrite_query"
        if miss:
            R["grade"] = "insufficient_final"
        elif conflict_details:
            R["grade"] = "conflicting_final"
        elif recon["unmapped_requirements"]:
            R["grade"] = "incomplete_final"
        return "load_evidence"

    def n_rewrite_query(self, s, ctx):
        R, t = s["retrieval"], self._target(s)
        R["attempt"] += 1
        scope = " ".join(x for x in (t["checklist"], t["environment"], t["release_type"]) if x)
        R["filters_used"] = {k: v for k, v in t.items() if v}
        if R["attempt"] == 1:
            R.update(mode="filtered", top_k=2)
            R["queries"] = {k: f"{v['query']} {scope}" for k, v in TOPICS.items()}
        else:
            R.update(mode="filtered+expanded", top_k=4)
            R["queries"] = {k: f"{v['query']} {v['expand']} {scope}" for k, v in TOPICS.items()}
        return "retrieve_policy"

    def n_load_evidence(self, s, ctx):
        r = s["release"]
        args = dict(workspace_dir=str(ctx["ws"]), release_id=r["release_id"], build_id=r["build_id"])
        ev = {
            "tests": self._call(s, "retrieve_test_results", **args),
            "defects": self._call(s, "retrieve_defects", **args),
            "security": self._call(s, "retrieve_security_findings", **args),
        }
        ctx["evidence"] = ev
        s["evidence"] = {
            k: {
                "status": v["status"],
                "files": v["files"],
                "rows": len(v["rows"]),
                "invalid_rows": v["invalid_rows"],
                "excluded_rows": v["excluded_rows"][:20],
                "excluded_count": len(v["excluded_rows"]),
                "issues": v["issues"],
            }
            for k, v in ev.items()
        }
        s["evidence_timestamps"] = {k: v["timestamps"] for k, v in ev.items()}
        return "evaluate"

    def n_evaluate(self, s, ctx):
        P, ev = s["policy_params"], ctx["evidence"]
        as_of = s["as_of"] or now_iso()
        tm = self._call(
            s, "calculate_test_pass_rate", rows=ev["tests"]["rows"], as_of=as_of,
            max_age_hours=P["max_evidence_age_hours"],
        )
        df = self._call(
            s, "get_blocking_defects", rows=ev["defects"]["rows"],
            blocking_severities=P["blocking_defect_severities"],
        )
        sec = self._call(
            s, "check_security_findings", findings=ev["security"]["rows"], as_of=as_of,
            blocking_severities=P["security_blocking_severities"],
            exceptions_permitted=P["security_exceptions_permitted"],
            exception_severities=P["security_exception_severities"],
            required_approvers=P.get("security_exception_required_approvers"),
            required_fields=P.get("security_exception_required_fields"),
            max_exception_days=P.get("security_exception_max_days"),
        )
        status = {k: {"status": v["status"], "issues": v["issues"]} for k, v in ev.items()}
        recon = s.get("gate_reconciliation") or {}
        policy_payload = {
            "params": P,
            "refs": ctx["policy_refs_text"],
            "conflicts": ctx.get("conflicts_raw") or {},
            "unmapped_requirements": recon.get("unmapped_requirements") or [],
            "split_evidence_gates": bool(recon.get("split_evidence_gates")),
        }
        out = self._call(
            s, "evaluate_release_gates", evidence_status=status, test_metrics=tm,
            defects=df, security=sec, policy=policy_payload,
        )
        s["test_metrics"], s["defect_analysis"], s["security_analysis"] = tm, df, sec
        s["gate_results"] = out["gates"]
        s["advisory"] = G.compute_advisory(tm, df if ev["defects"]["status"] == "ok" else None, P)
        s["blockers"] = [
            {"gate": g["id"], "status": g["status"], "display_status": g["display_status"],
             "reason": g["reason"], "evidence_refs": g["evidence_refs"]}
            for g in out["gates"] if g["status"] in ("FAIL", "UNCONFIRMED")
        ]
        issues = [i for v in ev.values() for i in v["issues"]]
        issues += [
            f"Stale test evidence: {x['suite']} run {x['run_at']} is {x['age_hours']}h old"
            for x in tm["stale_suites"]
        ]
        for k, v in ev.items():
            if v["status"] == "ok" and v["excluded_rows"]:
                issues.append(f"{len(v['excluded_rows'])} {k} row(s) for another release/build were excluded")
        for c_item in s.get("policy_conflicts") or []:
            issues.append(c_item["message"])
        for u_item in recon.get("unmapped_requirements") or []:
            issues.append(f"Unmapped mandatory policy requirement {u_item['code']} (Details to be confirmed): {u_item['ref']}")
        if recon.get("demonstration_sources"):
            issues.append(
                "Demonstration sample policy used (not an approved organizational policy): "
                + ", ".join(recon["demonstration_sources"])
            )
        if s["retrieval"]["missing_params"]:
            issues.append(
                "Details to be confirmed (not found in applicable policy): " + ", ".join(s["retrieval"]["missing_params"])
            )
        s["evidence_issues"] = issues
        warn = any(v["status"] == "ok" and v["excluded_rows"] for v in ev.values())
        retrieval_ok = (
            s["retrieval"]["grade"] == "sufficient"
            and not s.get("policy_conflicts")
            and not recon.get("unmapped_requirements")
        )
        s["confidence"] = G.assess_confidence(
            out["gates"], status, retrieval_ok, warn,
            bool(s["release"]["release_type"]),
        )
        s["as_of_used"] = tm["as_of"]
        ctx["fp"] = fingerprint({k: v["rows"] for k, v in ev.items()})
        return "route_decision"

    def n_route_decision(self, s, ctx):
        rec = G.route_recommendation(s["gate_results"], s["policy_params"].get("security_exceptions_permitted"))
        return {"GO": "go", "NO-GO": "no_go", "CONDITIONAL GO": "conditional_go"}[rec]

    def n_go(self, s, ctx):
        assert all(g["status"] == "PASS" for g in s["gate_results"]), "GO requires every mandatory gate to PASS"
        s["recommendation"], s["readiness_status"] = "GO", "EVALUATED_GO"
        return "save_assessment"

    def n_conditional_go(self, s, ctx):
        assert s["policy_params"].get("security_exceptions_permitted") is True, "policy must permit the exception"
        s["recommendation"], s["readiness_status"] = "CONDITIONAL GO", "EVALUATED_CONDITIONAL_GO"
        return "save_assessment"

    def n_no_go(self, s, ctx):
        s["recommendation"], s["readiness_status"] = "NO-GO", "EVALUATED_NO_GO"
        return "save_assessment"

    def n_save_assessment(self, s, ctx):
        r, ev = s["release"], ctx["evidence"]
        s["explanation"] = _build_explanation(s)
        refs = [
            {"kind": "tests", "ref": x["ref"], "detail": f"{x['suite']} {x['passed']}/{x['executed']} run_at {x['run_at']}"}
            for x in ev["tests"]["rows"]
        ]
        refs += [
            {"kind": "defects", "ref": x["ref"], "detail": f"{x['defect_id']} {x['severity']} {x['status']}"}
            for x in ev["defects"]["rows"]
        ]
        refs += [
            {"kind": "security", "ref": x["ref"], "detail": f"{x['finding_id']} {x['severity']}"}
            for x in ev["security"]["rows"]
        ]
        blocking = (
            [{"type": "defect", **d} for d in s["defect_analysis"]["blocking"]]
            + [{"type": "security", **f} for f in s["security_analysis"]["blocking"]]
            + [{"type": "gate", **b} for b in s["blockers"]]
        )
        a = {
            "release_id": r["release_id"],
            "build_id": r["build_id"],
            "environment": r["environment"],
            "release_type": r["release_type"],
            "checklist": r["checklist"],
            "as_of": s.get("as_of_used"),
            "readiness_status": s["readiness_status"],
            "recommendation": s["recommendation"],
            "confidence": s["confidence"],
            "explanation": s["explanation"],
            "gate_results": s["gate_results"],
            "blocking_findings": blocking,
            "test_metrics": s["test_metrics"],
            "defect_analysis": s["defect_analysis"],
            "security_analysis": s["security_analysis"],
            "evidence_status": s["evidence"],
            "evidence_timestamps": s["evidence_timestamps"],
            "advisory": s["advisory"],
            "evidence_references": refs,
            "policy_params": s["policy_params"],
            "policy_references": s["policy_refs"],
            "policy_conflicts": s.get("policy_conflicts") or [],
            "gate_reconciliation": s.get("gate_reconciliation"),
            "retrieval": s["retrieval"],
            "evidence_issues": s["evidence_issues"],
            "evidence_fingerprint": ctx["fp"],
            "trace": s["trace"],
            "tool_calls": s["tool_calls"],
            "deployment_triggered": False,
            "notice": "Advisory only. A release manager owns the go/no-go decision and any deployment.",
        }
        s["stale_reason"] = None
        s["error_message"] = None
        s["workspace_fingerprint"] = ctx.get("workspace_fp")
        s["assessment"] = self._call(s, "save_release_assessment", store=self.store, assessment=a)
        return "respond"

    def n_respond(self, s, ctx):
        L = []
        if ctx["deploy"]:
            L.append(
                "I can't deploy or trigger a release - I only give an advisory recommendation. "
                "Deployment stays with the release manager."
            )
        if ctx["errors"]:
            L.append("Input problems: " + "; ".join(ctx["errors"]))
        if s.get("evidence_refresh"):
            L.append(s["evidence_refresh"])
        if s["readiness_status"] == "AWAITING_INFORMATION":
            L.append("I need the following before I can assess: " + "; ".join(ctx.get("ask", [])) + ".")
        else:
            r, c = s["release"], s["confidence"]
            L.append(f"{s['recommendation']} - release {r['release_id']}, build {r['build_id']}, {r['environment']}, {r['checklist']}")
            L.append(f"Confidence: {c['level']}" + (f" ({'; '.join(c['reasons'])})" if c["reasons"] else ""))
            nonpass = [g for g in s["gate_results"] if g["status"] != "PASS"]
            for g in nonpass:
                L.append(f"- {g['id']} {g['display_status']}: {g['reason']}")
            if not nonpass:
                L.append(f"All {len(s['gate_results'])} mandatory gates passed.")
            adv = s["advisory"]
            if adv and adv["score"] is not None:
                L.append(f"Advisory score (separate from gates): {adv['score']}%")
            for i in s["evidence_issues"][:5]:
                L.append(f"! {i}")
            a = s["assessment"]
            L.append(f"Assessment {a['assessment_id']} saved" + (" (identical assessment already existed)" if a["duplicate"] else "") + ".")
            L.append("Advisory only - a release manager owns the final decision; nothing was deployed.")
        ctx["reply"] = "\n".join(L)
        return None
