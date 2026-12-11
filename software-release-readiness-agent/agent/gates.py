"""Pure decision logic: no I/O, no wall-clock access (as_of is always passed in).
Mandatory gates are evaluated individually and are never averaged or offset by advisory scores."""
import re
from datetime import datetime, timezone

CLOSED_STATUSES = {"closed", "resolved", "fixed", "verified", "done"}
TRUTHY = {"true", "yes", "y", "1", "approved"}


def parse_ts(value):
    """Parse an ISO timestamp to a naive UTC datetime (naive inputs assumed UTC). None if invalid."""
    if isinstance(value, datetime):
        dt = value
    else:
        s = str(value or "").strip()
        if not s:
            return None
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def parse_date(value):
    """Parse a date/timestamp string into a UTC date object, or None if invalid."""
    dt = parse_ts(value)
    return dt.date() if dt else None


def meets(passed, executed, minimum):
    """Exact pass-rate comparison without float rounding or zero division."""
    return executed > 0 and passed * 100 >= minimum * executed


def calculate_test_pass_rate(rows, as_of, max_age_hours=None):
    """Compute pass rate using the latest run per suite; stale suites are excluded from pass rate;
    zero executed tests never divide by zero."""
    as_of_dt = parse_ts(as_of)
    latest, superseded = {}, []
    for r in rows:
        key, ts = r["suite"].strip().lower(), parse_ts(r["run_at"])
        cur = latest.get(key)
        if cur is None or ts > cur["_ts"]:
            if cur:
                superseded.append(cur["ref"])
            latest[key] = {**r, "_ts": ts}
        else:
            superseded.append(r["ref"])

    suites, usable = [], []
    for key, r in sorted(latest.items()):
        age = (as_of_dt - r["_ts"]).total_seconds() / 3600
        fresh = None if max_age_hours is None else (0 <= age <= max_age_hours)
        s = {
            "suite": key,
            "executed": r["executed"],
            "passed": r["passed"],
            "failed": r["failed"],
            "run_at": r["run_at"],
            "age_hours": round(age, 2),
            "fresh": fresh,
            "ref": r["ref"],
            "pass_rate": None if r["executed"] == 0 else round(r["passed"] * 100 / r["executed"], 2),
            "note": "run_at is after as_of" if age < 0 else None,
        }
        suites.append(s)
        if fresh is not False:
            usable.append(s)

    ex = sum(s["executed"] for s in usable)
    pa = sum(s["passed"] for s in usable)
    fa = sum(s["failed"] for s in usable)
    return {
        "as_of": as_of_dt.isoformat(sep=" ", timespec="minutes"),
        "suites": suites,
        "superseded_refs": superseded,
        "stale_suites": [s for s in suites if s["fresh"] is False],
        "freshness_confirmed": max_age_hours is not None,
        "overall": {
            "executed": ex,
            "passed": pa,
            "failed": fa,
            "pass_rate": None if ex == 0 else round(pa * 100 / ex, 2),
        },
    }


def get_blocking_defects(rows, blocking_severities=None):
    """Classify defects into open blocking, open non-blocking, and resolved, keeping counts by severity."""
    blocking = {s.lower() for s in blocking_severities} if blocking_severities is not None else None
    out = {
        "severities_confirmed": blocking is not None,
        "blocking": [],
        "open_non_blocking": [],
        "resolved": [],
        "all_defects": [],
        "open_by_severity": {},
        "by_severity_total": {},
        "open_count": 0,
        "resolved_count": 0,
        "total": len(rows),
    }
    for r in rows:
        sev = r["severity"].strip()
        is_closed = r["status"].strip().lower() in CLOSED_STATUSES
        is_blocking = (not is_closed) and (blocking is not None and sev.lower() in blocking)
        entry = {
            "defect_id": r["defect_id"],
            "release_id": r.get("release_id", ""),
            "build_id": r.get("build_id", ""),
            "severity": sev,
            "status": r["status"],
            "component": r.get("component", ""),
            "is_open": not is_closed,
            "is_blocking": is_blocking,
            "ref": r["ref"],
        }
        out["all_defects"].append(entry)
        sev_bucket = out["by_severity_total"].setdefault(
            sev, {"open": 0, "resolved": 0, "total": 0, "blocking": blocking is not None and sev.lower() in blocking}
        )
        sev_bucket["total"] += 1
        if is_closed:
            sev_bucket["resolved"] += 1
            out["resolved_count"] += 1
            out["resolved"].append(entry)
        else:
            sev_bucket["open"] += 1
            out["open_count"] += 1
            out["open_by_severity"][sev] = out["open_by_severity"].get(sev, 0) + 1
            (out["blocking"] if is_blocking else out["open_non_blocking"]).append(entry)
    return out


def _extract_approvers(f):
    """Collect normalized approver role names from a security finding record."""
    found = set()
    raw = f.get("approved_by")
    if isinstance(raw, list):
        for item in raw:
            if str(item or "").strip():
                found.add(str(item).strip().lower())
    elif isinstance(raw, str) and raw.strip():
        for item in re.split(r"[,;]", raw):
            if item.strip():
                found.add(item.strip().lower())
    approvals = f.get("approvals")
    if isinstance(approvals, dict):
        for k, v in approvals.items():
            if str(v).strip().lower() in TRUTHY:
                found.add(str(k).replace("_", " ").strip().lower())
    if str(f.get("security_lead_approved", "")).strip().lower() in TRUTHY:
        found.add("security lead")
    if str(f.get("release_manager_approved", "")).strip().lower() in TRUTHY:
        found.add("release manager")
    return found


def _has_nonempty(val):
    if isinstance(val, list):
        return any(str(x or "").strip() for x in val)
    return bool(str(val or "").strip())


def _exception_check(f, as_of_date, permitted, eligible, required_approvers=None,
                     required_fields=None, max_days=None):
    if str(f.get("exception_approved", "")).strip().lower() not in TRUTHY:
        return False, "unapproved", "no approved exception"
    if permitted is not True:
        return False, "policy_forbidden", "policy does not permit security exceptions"
    if f["severity"].strip().lower() not in {s.lower() for s in (eligible or [])}:
        return False, "ineligible_severity", f"{f['severity']} findings are not exception-eligible under policy"

    if required_approvers:
        present = _extract_approvers(f)
        missing_appr = [a for a in required_approvers if a.strip().lower() not in present]
        if missing_appr:
            return False, "missing_approver", f"missing required approval from: {', '.join(missing_appr)}"

    if required_fields:
        missing_flds = []
        for fld in required_fields:
            key = fld.strip().lower()
            if key in ("release_build", "affected_release_build"):
                if not (_has_nonempty(f.get("release_id")) and _has_nonempty(f.get("build_id"))):
                    missing_flds.append("affected release/build (build_id)")
            elif not _has_nonempty(f.get(key)):
                missing_flds.append(key)
        if missing_flds:
            return False, "incomplete_exception", f"incomplete exception record: missing {', '.join(missing_flds)}"

    exp = parse_date(f.get("expires_on"))
    if not str(f.get("expires_on") or "").strip():
        return False, "invalid_expiry", "exception has no expiry date"
    if exp is None:
        return False, "invalid_expiry", f"unparseable expires_on '{f.get('expires_on')}'"
    if exp < as_of_date:
        return False, "expired", f"exception expired on {exp.isoformat()}"

    if max_days is not None:
        raw_app = f.get("approved_on") or f.get("approval_date")
        if not str(raw_app or "").strip():
            return False, "missing_approval_date", f"approval date (approved_on) is required to verify {max_days:g}-day maximum validity"
        app_date = parse_date(raw_app)
        if app_date is None:
            return False, "invalid_approval_date", f"unparseable approved_on '{raw_app}'"
        if exp < app_date:
            return False, "invalid_expiry", f"expires_on ({exp.isoformat()}) is earlier than approved_on ({app_date.isoformat()})"
        duration_days = (exp - app_date).days
        if duration_days > max_days:
            return False, "exceeded_max_duration", f"exception duration ({duration_days} days) exceeds policy maximum of {max_days:g} days"

    return True, "approved_valid", f"approved exception valid until {exp.isoformat()}"


def check_security_findings(findings, as_of, blocking_severities=None, exceptions_permitted=None,
                            exception_severities=None, required_approvers=None,
                            required_fields=None, max_exception_days=None):
    """Classify security findings as blocking, waived (valid exception), or non-blocking.
    Preserves original finding and severity even when waived by a valid policy exception.
    """
    as_of_date = parse_ts(as_of).date()
    blocking_set = {s.lower() for s in blocking_severities} if blocking_severities is not None else None
    out = {
        "parameters_confirmed": blocking_set is not None
        and exceptions_permitted is not None
        and (exceptions_permitted is False or exception_severities is not None),
        "blocking": [],
        "waived": [],
        "non_blocking": [],
        "all_findings": [],
        "exception_summary": {
            "approved_valid": 0,
            "expired": 0,
            "unapproved": 0,
            "policy_forbidden": 0,
            "ineligible_severity": 0,
            "invalid_expiry": 0,
            "missing_approver": 0,
            "incomplete_exception": 0,
            "missing_approval_date": 0,
            "invalid_approval_date": 0,
            "exceeded_max_duration": 0,
            "non_blocking": 0,
        },
        "total": len(findings),
    }
    for f in findings:
        base = {
            "finding_id": f["finding_id"],
            "release_id": f.get("release_id", ""),
            "build_id": f.get("build_id", ""),
            "severity": f["severity"],
            "exception_approved": f.get("exception_approved"),
            "expires_on": f.get("expires_on"),
            "approved_on": f.get("approved_on") or f.get("approval_date"),
            "approved_by": f.get("approved_by"),
            "business_justification": f.get("business_justification"),
            "risk_owner": f.get("risk_owner"),
            "compensating_controls": f.get("compensating_controls"),
            "ref": f["ref"],
        }
        if blocking_set is None or f["severity"].strip().lower() not in blocking_set:
            item = {**base, "exception_status": "non_blocking", "reason": "non-blocking severity under policy"}
            out["non_blocking"].append(item)
            out["all_findings"].append(item)
            out["exception_summary"]["non_blocking"] += 1
            continue
        ok, ex_status, why = _exception_check(
            f,
            as_of_date,
            exceptions_permitted,
            exception_severities,
            required_approvers=required_approvers,
            required_fields=required_fields,
            max_days=max_exception_days,
        )
        item = {**base, "exception_status": ex_status, "reason": why}
        out["exception_summary"][ex_status] = out["exception_summary"].get(ex_status, 0) + 1
        out["all_findings"].append(item)
        (out["waived"] if ok else out["blocking"]).append(item)
    return out


def _gate(gid, name, category, status, reason, evidence_refs=None, policy_refs=None,
          display_status=None, missing_requirements=None):
    return {
        "id": gid,
        "name": name,
        "category": category,
        "mandatory": True,
        "status": status,
        "display_status": display_status or status,
        "reason": reason,
        "missing_requirements": missing_requirements or [],
        "evidence_refs": evidence_refs or [],
        "policy_refs": policy_refs or [],
    }


def _ev_display_status(ev_status):
    if ev_status == "missing":
        return "MISSING EVIDENCE"
    if ev_status in ("invalid", "wrong_build"):
        return "INVALID EVIDENCE"
    return "FAIL"


def evaluate_release_gates(evidence_status, test_metrics, defects, security, policy):
    """Evaluate every mandatory gate individually.
    Canonical status values: PASS, FAIL, CONDITIONAL, UNCONFIRMED.
    Supports split evidence completeness / build consistency gates (7+ gates), policy
    conflict flagging, and dynamic UNCONFIRMED gates for unmapped mandatory requirements.
    """
    P, R = policy["params"], policy["refs"]
    conflicts = policy.get("conflicts") or {}
    unmapped = policy.get("unmapped_requirements") or []
    split_evidence = bool(policy.get("split_evidence_gates"))

    def pr(*names):
        return [R[n] for n in names if n in R]

    def bad(kind):
        return evidence_status[kind]["status"] != "ok"

    def conflict_msg(*names):
        msgs = []
        for n in names:
            if n in conflicts:
                sides = "; ".join(f"{r.get('value')} ({r.get('source')})" for r in conflicts[n])
                msgs.append(f"Conflicting policy rule for '{n}' (Details to be confirmed): {sides}")
        return "; ".join(msgs)

    gates = []

    # G1 (or split G-01 Evidence completeness + G-02 Build consistency)
    if split_evidence:
        missing_ev = [k for k, v in evidence_status.items() if v["status"] == "missing"]
        other_bad = [
            f"{k}: {v['status']}" + (f" ({'; '.join(v['issues'][:2])})" if v.get("issues") else "")
            for k, v in evidence_status.items() if v["status"] not in ("ok", "missing")
        ]
        if missing_ev:
            gates.append(_gate(
                "G01_EVIDENCE_COMPLETENESS",
                "Evidence completeness",
                "evidence",
                "FAIL",
                "Missing required evidence: " + ", ".join(missing_ev),
                display_status="MISSING EVIDENCE",
                missing_requirements=[f"{k} evidence (missing)" for k in missing_ev],
            ))
        else:
            gates.append(_gate(
                "G01_EVIDENCE_COMPLETENESS",
                "Evidence completeness",
                "evidence",
                "PASS",
                "Required test, defect and security evidence files are present",
            ))

        wrong_or_inv = [
            f"{k}: {v['status']}" + (f" ({'; '.join(v['issues'][:2])})" if v.get("issues") else "")
            for k, v in evidence_status.items() if v["status"] in ("wrong_build", "invalid")
        ]
        if wrong_or_inv or missing_ev:
            reason = "; ".join(wrong_or_inv) if wrong_or_inv else "Missing evidence prevents build consistency verification"
            gates.append(_gate(
                "G02_BUILD_CONSISTENCY",
                "Build consistency",
                "evidence",
                "FAIL",
                reason,
                display_status="INVALID EVIDENCE" if wrong_or_inv else "MISSING EVIDENCE",
                missing_requirements=[f"{k} evidence matching release/build" for k, v in evidence_status.items() if v["status"] != "ok"],
            ))
        else:
            gates.append(_gate(
                "G02_BUILD_CONSISTENCY",
                "Build consistency",
                "evidence",
                "PASS",
                "All supplied evidence matches the selected release ID and build ID",
            ))
    else:
        probs = [
            f"{k}: {v['status']}" + (f" ({'; '.join(v['issues'][:2])})" if v.get("issues") else "")
            for k, v in evidence_status.items() if v["status"] != "ok"
        ]
        g1_miss = [f"{k} evidence ({v['status']})" for k, v in evidence_status.items() if v["status"] != "ok"]
        if probs:
            statuses = {v["status"] for v in evidence_status.values() if v["status"] != "ok"}
            g1_disp = "MISSING EVIDENCE" if statuses == {"missing"} else "INVALID EVIDENCE"
            gates.append(_gate(
                "G1_EVIDENCE_VALID",
                "Evidence present, valid and for the selected release/build",
                "evidence",
                "FAIL",
                "; ".join(probs),
                display_status=g1_disp,
                missing_requirements=g1_miss,
            ))
        else:
            gates.append(_gate(
                "G1_EVIDENCE_VALID",
                "Evidence present, valid and for the selected release/build",
                "evidence",
                "PASS",
                "Test, defect and security evidence found for the selected release/build",
            ))

    # G2: Evidence freshness
    age = P.get("max_evidence_age_hours")
    c_age = conflict_msg("max_evidence_age_hours")
    if c_age:
        gates.append(_gate(
            "G2_EVIDENCE_FRESH",
            "Test evidence is fresh",
            "testing",
            "UNCONFIRMED",
            c_age,
            missing_requirements=["Resolve conflicting maximum evidence age policy rules"],
        ))
    elif bad("tests"):
        t_st = evidence_status["tests"]["status"]
        gates.append(_gate(
            "G2_EVIDENCE_FRESH",
            "Test evidence is fresh",
            "testing",
            "FAIL",
            "Test evidence unavailable; freshness cannot be established",
            display_status=_ev_display_status(t_st),
            missing_requirements=["Valid test execution report for selected release/build"],
        ))
    elif age is None:
        gates.append(_gate(
            "G2_EVIDENCE_FRESH",
            "Test evidence is fresh",
            "testing",
            "UNCONFIRMED",
            "Maximum evidence age: Details to be confirmed",
            missing_requirements=["Policy parameter: maximum evidence age (hours)"],
        ))
    elif test_metrics["stale_suites"]:
        st = test_metrics["stale_suites"]
        gates.append(_gate(
            "G2_EVIDENCE_FRESH",
            "Test evidence is fresh",
            "testing",
            "FAIL",
            f"Stale test evidence (limit {age:g}h): " + ", ".join(
                f"{s['suite']} {s['age_hours']}h old" for s in st
            ),
            [s["ref"] for s in st],
            pr("max_evidence_age_hours"),
            display_status="STALE EVIDENCE",
            missing_requirements=[f"Fresh test run within {age:g}h for: {', '.join(s['suite'] for s in st)}"],
        ))
    else:
        gates.append(_gate(
            "G2_EVIDENCE_FRESH",
            "Test evidence is fresh",
            "testing",
            "PASS",
            f"All test runs within {age:g}h of {test_metrics['as_of']}",
            [s["ref"] for s in test_metrics["suites"]],
            pr("max_evidence_age_hours"),
        ))

    # G3: Required test suites executed
    req = P.get("required_suites")
    c_req = conflict_msg("required_suites")
    by = {s["suite"]: s for s in test_metrics["suites"]}
    if c_req:
        gates.append(_gate(
            "G3_TEST_EXECUTION",
            "Required test suites executed",
            "testing",
            "UNCONFIRMED",
            c_req,
            missing_requirements=["Resolve conflicting required test suites policy rules"],
        ))
    elif bad("tests"):
        t_st = evidence_status["tests"]["status"]
        gates.append(_gate(
            "G3_TEST_EXECUTION",
            "Required test suites executed",
            "testing",
            "FAIL",
            "Test evidence unavailable",
            display_status=_ev_display_status(t_st),
            missing_requirements=["Test execution CSV/XLSX for required suites"],
        ))
    elif req is None:
        gates.append(_gate(
            "G3_TEST_EXECUTION",
            "Required test suites executed",
            "testing",
            "UNCONFIRMED",
            "Required test suites: Details to be confirmed",
            missing_requirements=["Policy parameter: required test suites"],
        ))
    else:
        missing = [s for s in req if s.lower() not in by]
        zero = [s for s in req if s.lower() in by and by[s.lower()]["executed"] == 0]
        if missing or zero:
            why, reqs = [], []
            if missing:
                why.append("missing suites: " + ", ".join(missing))
                reqs.append("Missing required suites: " + ", ".join(missing))
            if zero:
                why.append("zero tests executed: " + ", ".join(zero))
                reqs.append("Non-zero execution required for: " + ", ".join(zero))
            gates.append(_gate(
                "G3_TEST_EXECUTION",
                "Required test suites executed",
                "testing",
                "FAIL",
                "; ".join(why),
                [by[s.lower()]["ref"] for s in zero],
                pr("required_suites"),
                display_status="MISSING EVIDENCE" if (missing and not zero) else "FAIL",
                missing_requirements=reqs,
            ))
        else:
            gates.append(_gate(
                "G3_TEST_EXECUTION",
                "Required test suites executed",
                "testing",
                "PASS",
                "All required suites executed: " + ", ".join(req),
                [by[s.lower()]["ref"] for s in req],
                pr("required_suites"),
            ))

    # G4: Pass rate
    mn, ov = P.get("min_pass_rate"), test_metrics["overall"]
    c_mn = conflict_msg("min_pass_rate")
    if c_mn:
        gates.append(_gate(
            "G4_PASS_RATE",
            "Test pass rate meets threshold",
            "testing",
            "UNCONFIRMED",
            c_mn,
            missing_requirements=["Resolve conflicting minimum pass-rate policy rules"],
        ))
    elif bad("tests"):
        t_st = evidence_status["tests"]["status"]
        gates.append(_gate(
            "G4_PASS_RATE",
            "Test pass rate meets threshold",
            "testing",
            "FAIL",
            "Test evidence unavailable",
            display_status=_ev_display_status(t_st),
            missing_requirements=["Valid test execution report"],
        ))
    elif mn is None:
        gates.append(_gate(
            "G4_PASS_RATE",
            "Test pass rate meets threshold",
            "testing",
            "UNCONFIRMED",
            "Minimum pass rate: Details to be confirmed",
            missing_requirements=["Policy parameter: minimum pass rate"],
        ))
    elif ov["executed"] == 0:
        gates.append(_gate(
            "G4_PASS_RATE",
            "Test pass rate meets threshold",
            "testing",
            "FAIL",
            "No executed tests in fresh evidence; pass rate cannot be computed (treated as failure)",
            policy_refs=pr("min_pass_rate"),
            display_status="FAIL",
            missing_requirements=["Fresh test execution with executed > 0"],
        ))
    elif not meets(ov["passed"], ov["executed"], mn):
        gates.append(_gate(
            "G4_PASS_RATE",
            "Test pass rate meets threshold",
            "testing",
            "FAIL",
            f"Pass rate {ov['pass_rate']}% is below the required {mn:g}% ({ov['passed']}/{ov['executed']})",
            [s["ref"] for s in test_metrics["suites"]],
            pr("min_pass_rate"),
            missing_requirements=[f"Pass rate >= {mn:g}%"],
        ))
    else:
        gates.append(_gate(
            "G4_PASS_RATE",
            "Test pass rate meets threshold",
            "testing",
            "PASS",
            f"Pass rate {ov['pass_rate']}% meets the required {mn:g}% ({ov['passed']}/{ov['executed']})",
            [s["ref"] for s in test_metrics["suites"]],
            pr("min_pass_rate"),
        ))

    # G5: Blocking defects
    c_def = conflict_msg("blocking_defect_severities")
    if c_def:
        gates.append(_gate(
            "G5_BLOCKING_DEFECTS",
            "No open blocking defects",
            "defects",
            "UNCONFIRMED",
            c_def,
            missing_requirements=["Resolve conflicting blocking defect severity policy rules"],
        ))
    elif bad("defects"):
        d_st = evidence_status["defects"]["status"]
        gates.append(_gate(
            "G5_BLOCKING_DEFECTS",
            "No open blocking defects",
            "defects",
            "FAIL",
            "Defect evidence unavailable",
            display_status=_ev_display_status(d_st),
            missing_requirements=["Valid defect report for selected release/build"],
        ))
    elif not defects["severities_confirmed"]:
        gates.append(_gate(
            "G5_BLOCKING_DEFECTS",
            "No open blocking defects",
            "defects",
            "UNCONFIRMED",
            "Blocking defect severities: Details to be confirmed",
            missing_requirements=["Policy parameter: blocking defect severities"],
        ))
    elif defects["blocking"]:
        b = defects["blocking"]
        gates.append(_gate(
            "G5_BLOCKING_DEFECTS",
            "No open blocking defects",
            "defects",
            "FAIL",
            f"{len(b)} open blocking defect(s): " + ", ".join(
                f"{d['defect_id']} ({d['severity']}, {d['component']})" for d in b
            ),
            [d["ref"] for d in b],
            pr("blocking_defect_severities"),
            missing_requirements=[f"Resolve or close blocking defect(s): {', '.join(d['defect_id'] for d in b)}"],
        ))
    else:
        gates.append(_gate(
            "G5_BLOCKING_DEFECTS",
            "No open blocking defects",
            "defects",
            "PASS",
            "No open defects with blocking severity",
            [],
            pr("blocking_defect_severities"),
        ))

    # G6: Security findings
    sp = pr(
        "security_blocking_severities",
        "security_exceptions_permitted",
        "security_exception_severities",
        "security_exception_required_approvers",
        "security_exception_required_fields",
        "security_exception_max_days",
    )
    c_sec = conflict_msg(
        "security_blocking_severities",
        "security_exceptions_permitted",
        "security_exception_severities",
        "security_exception_required_approvers",
        "security_exception_required_fields",
        "security_exception_max_days",
    )
    if c_sec:
        gates.append(_gate(
            "G6_SECURITY",
            "Security findings acceptable",
            "security",
            "UNCONFIRMED",
            c_sec,
            missing_requirements=["Resolve conflicting security policy rules"],
        ))
    elif bad("security"):
        s_st = evidence_status["security"]["status"]
        gates.append(_gate(
            "G6_SECURITY",
            "Security findings acceptable",
            "security",
            "FAIL",
            "Security evidence unavailable",
            display_status=_ev_display_status(s_st),
            missing_requirements=["Valid security findings JSON for selected release/build"],
        ))
    elif not security["parameters_confirmed"]:
        gates.append(_gate(
            "G6_SECURITY",
            "Security findings acceptable",
            "security",
            "UNCONFIRMED",
            "Security severity / exception rules: Details to be confirmed",
            missing_requirements=["Policy parameters: security blocking severities and exception rules"],
        ))
    elif security["blocking"]:
        b = security["blocking"]
        gates.append(_gate(
            "G6_SECURITY",
            "Security findings acceptable",
            "security",
            "FAIL",
            f"{len(b)} blocking security finding(s) without a valid exception: " + "; ".join(
                f"{f['finding_id']} ({f['severity']}) - {f['reason']}" for f in b
            ),
            [f["ref"] for f in b],
            sp,
            missing_requirements=[f"Remediate or obtain valid policy exception for: {', '.join(f['finding_id'] for f in b)}"],
        ))
    elif security["waived"]:
        w = security["waived"]
        gates.append(_gate(
            "G6_SECURITY",
            "Security findings acceptable",
            "security",
            "CONDITIONAL",
            "Blocking finding(s) covered by policy-permitted exception: " + "; ".join(
                f"{f['finding_id']} ({f['severity']}) - {f['reason']}" for f in w
            ),
            [f["ref"] for f in w],
            sp,
            display_status="CONDITIONAL",
            missing_requirements=[f"Verify exception expiry conditions: {', '.join(f['finding_id'] for f in w)}"],
        ))
    else:
        gates.append(_gate(
            "G6_SECURITY",
            "Security findings acceptable",
            "security",
            "PASS",
            "No blocking security findings",
            [],
            sp,
        ))

    # Reconciled unmapped mandatory policy requirements (never assume 6 gates are sufficient)
    for req_item in unmapped:
        code = re.sub(r"[^A-Za-z0-9_\-]", "_", req_item["code"])
        gates.append(_gate(
            f"UNMAPPED_{code}",
            f"Policy requirement {req_item['code']}: {req_item['title']}",
            "policy",
            "UNCONFIRMED",
            f"Mandatory policy requirement '{req_item['code']}' is not mapped to an implemented automated gate: Details to be confirmed",
            [],
            [req_item["ref"]],
            display_status="UNCONFIRMED",
            missing_requirements=[f"Verify or implement {req_item['code']}: {req_item['text']}"],
        ))

    st = [g["status"] for g in gates]
    return {
        "gates": gates,
        "all_mandatory_passed": all(s == "PASS" for s in st),
        "failed": [g["id"] for g in gates if g["status"] == "FAIL"],
        "unconfirmed": [g["id"] for g in gates if g["status"] == "UNCONFIRMED"],
        "conditional": [g["id"] for g in gates if g["status"] == "CONDITIONAL"],
    }


def route_recommendation(gates, exceptions_permitted):
    """GO only when every mandatory gate PASSes. CONDITIONAL GO only if policy explicitly permits exceptions."""
    st = [g["status"] for g in gates]
    if not st or any(s in ("FAIL", "UNCONFIRMED") for s in st):
        return "NO-GO"
    if "CONDITIONAL" in st:
        return "CONDITIONAL GO" if exceptions_permitted is True else "NO-GO"
    return "GO"


def compute_advisory(test_metrics, defects, params):
    """Advisory indicators only. Reported separately and never override a mandatory gate."""
    ind = []
    t = params.get("advisory_pass_rate_target")
    if t is not None:
        ov = test_metrics["overall"]
        ind.append({
            "id": "pass_rate_target",
            "label": f"Pass rate target {t:g}%",
            "actual": ov["pass_rate"],
            "met": meets(ov["passed"], ov["executed"], t),
        })
    m = params.get("advisory_max_open_nonblocking_defects")
    if m is not None:
        actual = None if defects is None else len(defects["open_non_blocking"])
        ind.append({
            "id": "open_nonblocking_defects",
            "label": f"Open non-blocking defects <= {m:g}",
            "actual": actual,
            "met": actual is not None and actual <= m,
        })
    score = round(100 * sum(i["met"] for i in ind) / len(ind)) if ind else None
    return {
        "score": score,
        "indicators": ind,
        "note": "Advisory only. It cannot override or offset a mandatory gate.",
    }


def assess_confidence(gates, evidence_status, retrieval_ok, has_warnings, release_type_given):
    """Compute evidence-grounded confidence level. Evidence gaps only lower confidence."""
    order, level, why = ["LOW", "MEDIUM", "HIGH"], 2, []

    def lower(to, reason):
        nonlocal level
        level = min(level, order.index(to))
        why.append(reason)

    if any(v["status"] != "ok" for v in evidence_status.values()):
        lower("LOW", "missing or invalid evidence")
    if any(g["status"] == "UNCONFIRMED" for g in gates):
        lower("LOW", "policy details to be confirmed")
    if not retrieval_ok:
        lower("LOW", "applicable policy could not be fully retrieved")
    if has_warnings:
        lower("MEDIUM", "some evidence rows were excluded (other build/release)")
    if not release_type_given:
        lower("MEDIUM", "release type not provided; policy applicability checked on checklist and environment only")
    return {"level": order[level], "reasons": why}
