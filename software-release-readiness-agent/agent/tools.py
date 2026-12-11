"""Agent tools with structured JSON-serializable outputs.
There is deliberately NO deployment tool: the agent is strictly advisory."""
import hashlib
import inspect
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from . import gates
from .loaders import read_json, read_table
from .retriever import norm_env

TOOLS = {}
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,39}$")
TEST_COLS = ["release_id", "build_id", "suite", "executed", "passed", "failed", "run_at"]
DEFECT_COLS = ["defect_id", "release_id", "build_id", "severity", "status", "component"]
SEC_COLS = ["release_id", "finding_id", "severity", "exception_approved", "expires_on"]


def tool(fn):
    """Register a Python function in the structured agent tool registry."""
    TOOLS[fn.__name__] = fn
    return fn


def tool_schemas():
    """Return metadata schemas for all registered tools."""
    out = []
    for n, f in TOOLS.items():
        sig = inspect.signature(f)
        out.append({
            "name": n,
            "description": (f.__doc__ or "").strip().splitlines()[0],
            "parameters": [{"name": p.name, "required": p.default is p.empty} for p in sig.parameters.values()],
        })
    return out


def call_tool(name, **kw):
    """Invoke a registered tool with argument validation and structured error capture."""
    if name not in TOOLS:
        return {"ok": False, "tool": name, "error": f"unknown tool '{name}'"}
    try:
        inspect.signature(TOOLS[name]).bind(**kw)
        return {"ok": True, "tool": name, "result": TOOLS[name](**kw)}
    except (TypeError, ValueError) as e:
        return {"ok": False, "tool": name, "error": str(e)}
    except Exception as e:
        return {"ok": False, "tool": name, "error": f"{type(e).__name__}: {e}"}


def validate_ids(release_id, build_id):
    for label, v in (("release_id", release_id), ("build_id", build_id)):
        if not isinstance(v, str) or not ID_RE.match(v):
            raise ValueError(f"invalid {label} '{v}': use letters, digits, '.', '-', '_' (max 40 chars)")


def validate_environment(env):
    n = norm_env(env)
    if not n:
        raise ValueError(f"unsupported environment '{env}': use production, staging, uat, qa, development or test")
    return n


def _same(a, b):
    return (a or "").strip().lower() == (b or "").strip().lower()


def _mtime(p):
    return datetime.fromtimestamp(Path(p).stat().st_mtime, timezone.utc).isoformat(timespec="seconds")


def _int(v):
    f = float(v)
    if f != int(f) or f < 0:
        raise ValueError
    return int(f)


def _status(files, schema_issues, all_rows, matching, invalid):
    if schema_issues or invalid:
        return "invalid"
    if not files or not all_rows:
        return "missing"
    return "ok" if matching else "wrong_build"


def _load_tables(folder, cols):
    files, rows, issues = [], [], []
    for p in sorted(Path(folder).glob("*")) if Path(folder).is_dir() else []:
        if p.suffix.lower() not in (".csv", ".xlsx", ".xlsm"):
            continue
        files.append(p.name)
        try:
            headers, rs = read_table(p)
        except Exception as e:
            issues.append(f"{p.name}: unreadable ({e})")
            continue
        miss = [c for c in cols if c not in headers]
        if miss:
            issues.append(f"{p.name}: missing required columns {miss}")
        else:
            rows += rs
    return files, rows, issues


def _split_scope(rows, release_id, build_id):
    match, excl = [], []
    for r in rows:
        if _same(r.get("release_id"), release_id) and _same(r.get("build_id"), build_id):
            match.append(r)
        else:
            excl.append({
                "ref": f"{r['_file']}:row{r['_row']}",
                "release_id": r.get("release_id"),
                "build_id": r.get("build_id"),
                "reason": "different build" if _same(r.get("release_id"), release_id) else "different release",
            })
    return match, excl


def _scope_issue(label, status, excl, release_id, build_id):
    if status == "wrong_build":
        seen = sorted({f"{e['release_id']}/{e['build_id']}" for e in excl})
        return [f"{label}: no rows for {release_id}/{build_id}; file(s) only contain {', '.join(seen)}"]
    return []


@tool
def retrieve_test_results(workspace_dir, release_id, build_id):
    """Load and validate test results (CSV/XLSX) for one release and build."""
    validate_ids(release_id, build_id)
    files, rows, issues = _load_tables(Path(workspace_dir) / "tests", TEST_COLS)
    match, excl = _split_scope(rows, release_id, build_id)
    good, invalid = [], []
    for r in match:
        ref = f"{r['_file']}:row{r['_row']}"
        try:
            ex, pa, fa = _int(r["executed"]), _int(r["passed"]), _int(r["failed"])
            ts = gates.parse_ts(r["run_at"])
            if not r["suite"]:
                raise ValueError("suite is empty")
            if ts is None:
                raise ValueError("run_at is not a valid timestamp")
            if pa + fa > ex:
                raise ValueError("passed + failed exceeds executed")
            good.append({
                "suite": r["suite"],
                "executed": ex,
                "passed": pa,
                "failed": fa,
                "run_at": ts.isoformat(sep=" ", timespec="minutes"),
                "ref": ref,
                "release_id": r["release_id"],
                "build_id": r["build_id"],
            })
        except (ValueError, KeyError) as e:
            invalid.append({"ref": ref, "reason": str(e) or "non-numeric or negative count"})

    status = _status(files, issues, rows, match, invalid)
    issues = issues + [f"{i['ref']}: {i['reason']}" for i in invalid] + _scope_issue("Test results", status, excl, release_id, build_id)
    if status == "missing":
        issues.append("Test results: no test result rows found")
    ts_list = [g["run_at"] for g in good]
    return {
        "kind": "tests",
        "status": status,
        "files": files,
        "rows": good,
        "invalid_rows": invalid,
        "excluded_rows": excl,
        "issues": issues,
        "timestamps": {"earliest_run_at": min(ts_list), "latest_run_at": max(ts_list)} if ts_list else {},
    }


@tool
def retrieve_defects(workspace_dir, release_id, build_id):
    """Load and validate defect reports (CSV/XLSX) for one release and build."""
    validate_ids(release_id, build_id)
    folder = Path(workspace_dir) / "defects"
    files, rows, issues = _load_tables(folder, DEFECT_COLS)
    match, excl = _split_scope(rows, release_id, build_id)
    good, invalid = [], []
    for r in match:
        ref = f"{r['_file']}:row{r['_row']}"
        if not (r["defect_id"] and r["severity"] and r["status"]):
            invalid.append({"ref": ref, "reason": "defect_id, severity and status are required"})
        else:
            good.append({**{k: r[k] for k in DEFECT_COLS}, "ref": ref})

    status = _status(files, issues, rows, match, invalid)
    issues = issues + [f"{i['ref']}: {i['reason']}" for i in invalid] + _scope_issue("Defects", status, excl, release_id, build_id)
    if status == "missing":
        issues.append("Defects: no defect rows found (an empty export is treated as missing evidence)")
    return {
        "kind": "defects",
        "status": status,
        "files": files,
        "rows": good,
        "invalid_rows": invalid,
        "excluded_rows": excl,
        "issues": issues,
        "timestamps": {"file_modified_at": max(_mtime(folder / f) for f in files)} if files else {},
    }


@tool
def retrieve_security_findings(workspace_dir, release_id, build_id):
    """Load and validate security findings (JSON list or {release_id, build_id, findings}) for one release/build."""
    validate_ids(release_id, build_id)
    folder = Path(workspace_dir) / "security"
    files = sorted(p.name for p in folder.glob("*.json")) if folder.is_dir() else []
    allrows, excl, good, invalid, issues, explicit_empty = [], [], [], [], [], False
    for fn in files:
        try:
            data = read_json(folder / fn)
        except Exception as e:
            issues.append(f"{fn}: unreadable JSON ({e})")
            continue
        env = {}
        if isinstance(data, dict):
            env, data = data, data.get("findings")
        if not isinstance(data, list):
            issues.append(f"{fn}: expected a JSON list of findings (or an object with 'findings')")
            continue
        scope_ok = (not env.get("release_id") or _same(env["release_id"], release_id)) and (
            not env.get("build_id") or _same(env["build_id"], build_id)
        )
        if env and data == []:
            if not env.get("release_id") or not env.get("build_id"):
                issues.append(
                    f"{fn}: explicit zero-finding security scan must declare both release_id and build_id"
                )
                continue
            if not (_same(env["release_id"], release_id) and _same(env["build_id"], build_id)):
                excl.append({
                    "ref": fn,
                    "release_id": env.get("release_id"),
                    "build_id": env.get("build_id"),
                    "reason": "file declared for a different release/build",
                })
                allrows.append(fn)
                continue
            explicit_empty = True
            continue
        if env and not scope_ok:
            excl.append({
                "ref": fn,
                "release_id": env.get("release_id"),
                "build_id": env.get("build_id"),
                "reason": "file declared for a different release/build",
            })
            allrows.append(fn)
            continue
        for i, f in enumerate(data):
            ref = f"{fn}[{i}]:{f.get('finding_id', '?') if isinstance(f, dict) else '?'}"
            if not isinstance(f, dict) or any(k not in f for k in SEC_COLS):
                invalid.append({"ref": ref, "reason": f"required keys: {SEC_COLS}"})
                continue
            allrows.append(ref)
            if not _same(f["release_id"], release_id) or (f.get("build_id") and not _same(f["build_id"], build_id)):
                excl.append({
                    "ref": ref,
                    "release_id": f["release_id"],
                    "build_id": f.get("build_id"),
                    "reason": "different build" if _same(f["release_id"], release_id) else "different release",
                })
            elif not str(f["severity"]).strip():
                invalid.append({"ref": ref, "reason": "severity is empty"})
            else:
                good.append({**f, "severity": str(f["severity"]).strip(), "ref": ref})

    if issues or invalid:
        status = "invalid"
    elif not files or (not allrows and not explicit_empty):
        status = "missing"
    elif not good and not explicit_empty:
        status = "wrong_build"
    else:
        status = "ok"
    issues = issues + [f"{i['ref']}: {i['reason']}" for i in invalid] + _scope_issue("Security findings", status, excl, release_id, build_id)
    if status == "missing":
        issues.append("Security findings: none found (a scan with no findings must be an object with release_id and an empty 'findings' list)")
    return {
        "kind": "security",
        "status": status,
        "files": files,
        "rows": good,
        "invalid_rows": invalid,
        "excluded_rows": excl,
        "issues": issues,
        "timestamps": {"file_modified_at": max(_mtime(folder / f) for f in files)} if files else {},
    }


def inspect_workspace_evidence(workspace_dir, release_id=None, build_id=None):
    """Return file metadata and optional validation status for each evidence category in a workspace."""
    ws = Path(workspace_dir)
    out = {}
    has_ids = bool(release_id and build_id and ID_RE.match(release_id) and ID_RE.match(build_id))
    validators = {
        "tests": retrieve_test_results,
        "defects": retrieve_defects,
        "security": retrieve_security_findings,
    }
    for kind in ("tests", "defects", "security", "policies"):
        folder = ws / kind
        files_meta = []
        if folder.is_dir():
            for p in sorted(folder.iterdir()):
                if not p.is_file():
                    continue
                files_meta.append({
                    "name": p.name,
                    "format": p.suffix.lower().lstrip(".").upper(),
                    "size_bytes": p.stat().st_size,
                    "uploaded_at": _mtime(p),
                })
        validation = None
        if kind in validators and has_ids:
            validation = validators[kind](str(ws), release_id, build_id)
        out[kind] = {
            "files": files_meta,
            "count": len(files_meta),
            "validation": {
                "status": validation["status"],
                "matching_rows": len(validation["rows"]),
                "excluded_rows": len(validation["excluded_rows"]),
                "invalid_rows": validation["invalid_rows"],
                "issues": validation["issues"],
                "timestamps": validation["timestamps"],
            } if validation else None,
        }
    return out


@tool
def calculate_test_pass_rate(rows, as_of, max_age_hours=None):
    """Compute pass rate from the latest run per suite; stale suites excluded; zero executed never divides."""
    return gates.calculate_test_pass_rate(rows, as_of, max_age_hours)


@tool
def get_blocking_defects(rows, blocking_severities=None):
    """List open defects whose severity is blocking under the retrieved policy."""
    return gates.get_blocking_defects(rows, blocking_severities)


@tool
def check_security_findings(findings, as_of, blocking_severities=None, exceptions_permitted=None,
                            exception_severities=None, required_approvers=None,
                            required_fields=None, max_exception_days=None):
    """Classify security findings as blocking, waived by a valid policy exception, or non-blocking."""
    return gates.check_security_findings(
        findings,
        as_of,
        blocking_severities,
        exceptions_permitted,
        exception_severities,
        required_approvers=required_approvers,
        required_fields=required_fields,
        max_exception_days=max_exception_days,
    )


@tool
def evaluate_release_gates(evidence_status, test_metrics, defects, security, policy):
    """Evaluate each mandatory gate separately (PASS / FAIL / CONDITIONAL / UNCONFIRMED)."""
    return gates.evaluate_release_gates(evidence_status, test_metrics, defects, security, policy)


@tool
def save_release_assessment(store, assessment):
    """Persist an advisory assessment with a unique ID; identical re-assessments are not duplicated."""
    for k in ("release_id", "build_id", "gate_results", "blocking_findings", "recommendation", "evidence_references"):
        if k not in assessment:
            raise ValueError(f"assessment missing '{k}'")
    if assessment["recommendation"] not in ("GO", "NO-GO", "CONDITIONAL GO"):
        raise ValueError("unsupported recommendation")
    if assessment.get("deployment_triggered"):
        raise ValueError("deployment must never be triggered by this agent")
    return store.save_assessment(assessment)


def fingerprint(*objs):
    """Compute a deterministic short SHA-256 fingerprint of evidence payloads."""
    return hashlib.sha256(json.dumps(objs, sort_keys=True, default=str).encode()).hexdigest()[:16]


def compute_workspace_fingerprint(workspace_dir, policy_paths=None):
    """Compute a deterministic SHA-256 snapshot of all workspace evidence files and policy files.
    Detects file uploads, replacements (even with identical filename), deletions, and policy edits.
    """
    ws = Path(workspace_dir)
    h = hashlib.sha256()
    for kind in ("tests", "defects", "security", "policies"):
        folder = ws / kind
        if not folder.is_dir():
            continue
        for p in sorted(folder.iterdir()):
            if not p.is_file():
                continue
            data = p.read_bytes()
            h.update(f"ws:{kind}/{p.name}:{len(data)}:".encode())
            h.update(hashlib.sha256(data).digest())
    seen = set()
    for p in sorted((Path(x) for x in (policy_paths or [])), key=lambda x: str(x)):
        try:
            rp = str(p.resolve())
        except OSError:
            rp = str(p)
        if rp in seen or not p.is_file():
            continue
        seen.add(rp)
        data = p.read_bytes()
        h.update(f"pol:{rp}:{len(data)}:".encode())
        h.update(hashlib.sha256(data).digest())
    return h.hexdigest()[:24]
