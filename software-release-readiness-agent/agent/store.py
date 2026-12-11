"""SQLite persistence: release assessments (unique IDs, duplicate-safe), thread state,
human release-manager decision audit log, and real-time dashboard aggregations."""
import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path


class Store:
    def __init__(self, path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._c() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS assessments(
                assessment_id TEXT PRIMARY KEY,
                idempotency_key TEXT UNIQUE NOT NULL,
                release_id TEXT,
                build_id TEXT,
                recommendation TEXT,
                created_at TEXT,
                payload TEXT
            )""")
            c.execute("""CREATE TABLE IF NOT EXISTS threads(
                thread_id TEXT PRIMARY KEY,
                state TEXT,
                updated_at TEXT
            )""")
            c.execute("""CREATE TABLE IF NOT EXISTS human_decisions(
                decision_id TEXT PRIMARY KEY,
                assessment_id TEXT NOT NULL,
                decision TEXT NOT NULL,
                reviewer TEXT NOT NULL,
                notes TEXT,
                decided_at TEXT NOT NULL
            )""")
            c.execute("""CREATE TABLE IF NOT EXISTS stale_assessments(
                assessment_id TEXT PRIMARY KEY,
                stale_reason TEXT,
                marked_at TEXT NOT NULL
            )""")

    def _c(self):
        return sqlite3.connect(self.path, timeout=10)

    @staticmethod
    def idempotency_key(a):
        basis = {
            k: a.get(k)
            for k in ("release_id", "build_id", "environment", "release_type", "checklist",
                      "recommendation", "evidence_fingerprint")
        }
        basis["gates"] = [(g["id"], g["status"]) for g in a["gate_results"]]
        basis["policy"] = sorted(r.get("chunk_id", "") for r in a.get("policy_references", []))
        return hashlib.sha256(json.dumps(basis, sort_keys=True, default=str).encode()).hexdigest()

    def save_assessment(self, a):
        key = self.idempotency_key(a)
        aid = f"ASM-{datetime.now(timezone.utc):%Y%m%d%H%M%S}-{uuid.uuid4().hex[:8].upper()}"
        created = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._c() as c:
            try:
                rec = {**a, "assessment_id": aid, "created_at": created}
                c.execute(
                    "INSERT INTO assessments VALUES(?,?,?,?,?,?,?)",
                    (aid, key, a["release_id"], a["build_id"], a["recommendation"], created,
                     json.dumps(rec, default=str)),
                )
                return {"assessment_id": aid, "duplicate": False, "created_at": created}
            except sqlite3.IntegrityError:
                row = c.execute(
                    "SELECT assessment_id, created_at FROM assessments WHERE idempotency_key=?",
                    (key,),
                ).fetchone()
                return {"assessment_id": row[0], "duplicate": True, "created_at": row[1]}

    def mark_assessment_stale(self, assessment_id, reason="Underlying evidence or policy changed"):
        """Mark an existing assessment as historical/stale without deleting it."""
        if not assessment_id:
            return
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._c() as c:
            c.execute(
                "INSERT OR REPLACE INTO stale_assessments VALUES(?,?,?)",
                (assessment_id, reason, now),
            )

    def get_assessment(self, aid):
        with self._c() as c:
            row = c.execute("SELECT payload FROM assessments WHERE assessment_id=?", (aid,)).fetchone()
            if not row:
                return None
            rec = json.loads(row[0])
            hrow = c.execute(
                "SELECT decision_id, decision, reviewer, notes, decided_at "
                "FROM human_decisions WHERE assessment_id=? ORDER BY decided_at DESC LIMIT 1",
                (aid,),
            ).fetchone()
            srow = c.execute(
                "SELECT stale_reason, marked_at FROM stale_assessments WHERE assessment_id=?",
                (aid,),
            ).fetchone()
            if hrow:
                rec["human_decision"] = {
                    "decision_id": hrow[0],
                    "decision": hrow[1],
                    "reviewer": hrow[2],
                    "notes": hrow[3],
                    "decided_at": hrow[4],
                }
            else:
                rec["human_decision"] = None
            rec["is_stale"] = bool(srow)
            rec["stale_reason"] = srow[0] if srow else None
            rec["stale_marked_at"] = srow[1] if srow else None
            if srow:
                rec["status"] = "HISTORICAL_STALE"
            return rec

    def list_assessments(self, release_id=None, build_id=None, recommendation=None):
        q = "SELECT assessment_id, release_id, build_id, recommendation, created_at, payload FROM assessments"
        cond, args = [], []
        if release_id:
            cond.append("LOWER(release_id) LIKE ?")
            args.append(f"%{release_id.strip().lower()}%")
        if build_id:
            cond.append("LOWER(build_id) LIKE ?")
            args.append(f"%{build_id.strip().lower()}%")
        if recommendation:
            cond.append("recommendation=?")
            args.append(recommendation.strip().upper())
        if cond:
            q += " WHERE " + " AND ".join(cond)
        with self._c() as c:
            rows = c.execute(q + " ORDER BY created_at DESC", args).fetchall()
            decisions = {}
            for drow in c.execute(
                "SELECT assessment_id, decision, reviewer, decided_at FROM human_decisions ORDER BY decided_at ASC"
            ).fetchall():
                decisions[drow[0]] = {"decision": drow[1], "reviewer": drow[2], "decided_at": drow[3]}
            stale_map = {
                r[0]: {"reason": r[1], "marked_at": r[2]}
                for r in c.execute("SELECT assessment_id, stale_reason, marked_at FROM stale_assessments").fetchall()
            }
        out = []
        for aid, rel_id, bld_id, rec_val, created_at, payload_str in rows:
            p = json.loads(payload_str)
            st_info = stale_map.get(aid)
            base_status = p.get("readiness_status") or f"EVALUATED_{rec_val.replace(' ', '_').replace('-', '_')}"
            out.append({
                "assessment_id": aid,
                "release_id": rel_id,
                "build_id": bld_id,
                "environment": p.get("environment"),
                "release_type": p.get("release_type"),
                "checklist": p.get("checklist"),
                "recommendation": rec_val,
                "status": "HISTORICAL_STALE" if st_info else base_status,
                "is_stale": bool(st_info),
                "stale_reason": st_info["reason"] if st_info else None,
                "confidence": (p.get("confidence") or {}).get("level"),
                "blockers_count": len(p.get("blocking_findings") or []),
                "created_at": created_at,
                "human_decision": decisions.get(aid),
            })
        return out

    def record_human_decision(self, assessment_id, decision, reviewer, notes=""):
        """Record an explicit human release manager decision (separate from AI advisory; never deploys)."""
        allowed = {"APPROVED_FOR_RELEASE", "HOLD_RELEASE", "DEFERRED"}
        if decision not in allowed:
            raise ValueError(f"decision must be one of {sorted(allowed)}")
        if not (reviewer or "").strip():
            raise ValueError("reviewer name is required")
        with self._c() as c:
            exists = c.execute("SELECT 1 FROM assessments WHERE assessment_id=?", (assessment_id,)).fetchone()
            if not exists:
                raise KeyError("assessment not found")
            did = f"DEC-{datetime.now(timezone.utc):%Y%m%d%H%M%S}-{uuid.uuid4().hex[:6].upper()}"
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            c.execute(
                "INSERT INTO human_decisions VALUES(?,?,?,?,?,?)",
                (did, assessment_id, decision, reviewer.strip(), (notes or "").strip(), now),
            )
            return {
                "decision_id": did,
                "assessment_id": assessment_id,
                "decision": decision,
                "reviewer": reviewer.strip(),
                "notes": (notes or "").strip(),
                "decided_at": now,
                "deployment_triggered": False,
            }

    def save_thread(self, tid, state):
        with self._c() as c:
            c.execute(
                "INSERT OR REPLACE INTO threads VALUES(?,?,?)",
                (tid, json.dumps(state, default=str), datetime.now(timezone.utc).isoformat()),
            )

    def load_thread(self, tid):
        with self._c() as c:
            row = c.execute("SELECT state FROM threads WHERE thread_id=?", (tid,)).fetchone()
        return json.loads(row[0]) if row else None

    def get_dashboard_stats(self):
        """Aggregate real dashboard KPIs and chart datasets directly from SQLite records."""
        with self._c() as c:
            assessment_rows = c.execute(
                "SELECT assessment_id, release_id, build_id, recommendation, created_at, payload "
                "FROM assessments ORDER BY created_at DESC"
            ).fetchall()
            thread_rows = c.execute("SELECT thread_id, state, updated_at FROM threads").fetchall()
            decisions = {
                r[0]: r[1]
                for r in c.execute(
                    "SELECT assessment_id, decision FROM human_decisions ORDER BY decided_at ASC"
                ).fetchall()
            }
            stale_map = {
                r[0]: r[1]
                for r in c.execute("SELECT assessment_id, stale_reason FROM stale_assessments").fetchall()
            }

        go_count = 0
        no_go_count = 0
        cond_go_count = 0
        total_blockers = 0
        unique_releases = set()
        ev_valid_assessments = 0
        ev_issue_assessments = 0
        test_totals = {"executed": 0, "passed": 0, "failed": 0}
        defect_sev = {}
        security_dist = {"blocking": 0, "waived": 0, "non_blocking": 0}
        gate_summary = {}
        recent = []

        for idx, (aid, rel_id, bld_id, rec, created_at, payload_str) in enumerate(assessment_rows):
            p = json.loads(payload_str)
            if rel_id:
                unique_releases.add(rel_id)
            if rec == "GO":
                go_count += 1
            elif rec == "NO-GO":
                no_go_count += 1
            elif rec == "CONDITIONAL GO":
                cond_go_count += 1

            blockers = p.get("blocking_findings") or []
            total_blockers += len(blockers)

            ev = p.get("evidence_status") or {}
            if ev and all(v.get("status") == "ok" for v in ev.values()):
                ev_valid_assessments += 1
            else:
                ev_issue_assessments += 1

            tm = (p.get("test_metrics") or {}).get("overall") or {}
            test_totals["executed"] += int(tm.get("executed") or 0)
            test_totals["passed"] += int(tm.get("passed") or 0)
            test_totals["failed"] += int(tm.get("failed") or 0)

            df = p.get("defect_analysis") or {}
            for sev, cnt in (df.get("open_by_severity") or {}).items():
                defect_sev[sev] = defect_sev.get(sev, 0) + int(cnt)

            sec = p.get("security_analysis") or {}
            security_dist["blocking"] += len(sec.get("blocking") or [])
            security_dist["waived"] += len(sec.get("waived") or [])
            security_dist["non_blocking"] += len(sec.get("non_blocking") or [])

            for g in p.get("gate_results") or []:
                gs = gate_summary.setdefault(
                    g["id"],
                    {"id": g["id"], "name": g["name"], "PASS": 0, "FAIL": 0, "CONDITIONAL": 0, "UNCONFIRMED": 0},
                )
                st = g.get("status", "FAIL")
                gs[st] = gs.get(st, 0) + 1

            if idx < 10:
                recent.append({
                    "assessment_id": aid,
                    "release_id": rel_id,
                    "build_id": bld_id,
                    "environment": p.get("environment"),
                    "checklist": p.get("checklist"),
                    "recommendation": rec,
                    "is_stale": aid in stale_map,
                    "stale_reason": stale_map.get(aid),
                    "confidence": (p.get("confidence") or {}).get("level"),
                    "blockers_count": len(blockers),
                    "created_at": created_at,
                    "human_decision": decisions.get(aid),
                })

        pending_threads = 0
        stale_threads = 0
        error_threads = 0
        for _tid, state_str, _upd in thread_rows:
            st = json.loads(state_str)
            rel = st.get("release") or {}
            if rel.get("release_id"):
                unique_releases.add(rel["release_id"])
            rs = st.get("readiness_status")
            if rs == "STALE_REASSESSMENT_REQUIRED":
                stale_threads += 1
                pending_threads += 1
            elif rs == "ERROR":
                error_threads += 1
                pending_threads += 1
            elif rs == "AWAITING_INFORMATION" and (
                rel.get("release_id") or rel.get("build_id") or st.get("messages")
            ):
                pending_threads += 1

        overall_pass_rate = (
            round(test_totals["passed"] * 100 / test_totals["executed"], 2)
            if test_totals["executed"] > 0
            else None
        )

        return {
            "total_assessments": len(assessment_rows),
            "releases_under_review": len(unique_releases),
            "go_count": go_count,
            "no_go_count": no_go_count,
            "conditional_go_count": cond_go_count,
            "pending_assessments": pending_threads,
            "stale_threads_count": stale_threads,
            "error_threads_count": error_threads,
            "stale_assessments_count": len(stale_map),
            "critical_blockers": total_blockers,
            "evidence_validation": {
                "valid_assessments": ev_valid_assessments,
                "issues_assessments": ev_issue_assessments,
            },
            "test_execution_stats": {
                **test_totals,
                "pass_rate": overall_pass_rate,
            },
            "defect_severity_distribution": defect_sev,
            "security_findings_distribution": security_dist,
            "gate_evaluation_summary": list(gate_summary.values()),
            "recent_activity": recent,
        }
