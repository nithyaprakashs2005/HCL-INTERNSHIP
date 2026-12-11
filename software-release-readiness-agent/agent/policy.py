"""Extract machine-usable thresholds, detect policy conflicts, and reconcile declared
mandatory gates/clauses against implemented checks.
Anything unconfirmed or conflicting stays None => 'Details to be confirmed' (never invented)."""
import re

LIST, NUM, BOOL = "list", "num", "bool"

PARAM_SPECS = {
    "required_suites": (LIST, r"required test suites?\s*:\s*(.+)", True),
    "max_evidence_age_hours": (NUM, r"maximum evidence age\s*:\s*([\d.]+)\s*hours?", True),
    "min_pass_rate": (NUM, r"minimum (?:overall )?pass[- ]rate\s*:\s*([\d.]+)\s*%?", True),
    "blocking_defect_severities": (LIST, r"blocking defect severities\s*:\s*(.+)", True),
    "security_blocking_severities": (LIST, r"security blocking severities\s*:\s*(.+)", True),
    "security_exceptions_permitted": (BOOL, r"security exceptions? permitted\s*:\s*(yes|no)\b", True),
    "security_exception_severities": (LIST, r"exception[- ]eligible (?:security )?severities\s*:\s*(.+)", False),
    "security_exception_required_approvers": (LIST, r"required (?:security )?exception approvers?\s*:\s*(.+)", False),
    "security_exception_required_fields": (LIST, r"required (?:security )?exception fields?\s*:\s*(.+)", False),
    "security_exception_max_days": (NUM, r"max(?:imum)? (?:security )?exception (?:validity|duration)\s*:\s*([\d.]+)\s*(?:calendar\s*)?days?", False),
    "advisory_pass_rate_target": (NUM, r"advisory pass[- ]rate target\s*:\s*([\d.]+)\s*%?", False),
    "advisory_max_open_nonblocking_defects": (NUM, r"advisory max(?:imum)? open non-blocking defects\s*:\s*(\d+)", False),
}

# Prose/table clause extractors for organizational policies such as REL-POL-001
PROSE_EXTRACTORS = {
    "max_evidence_age_hours": [
        (r"no more than\s+([\d.]+)\s+hours?\s+old", lambda m: float(m.group(1))),
    ],
    "min_pass_rate": [
        (r"(?:overall\s+)?pass\s+rate\s+is\s+at\s+least\s+([\d.]+)\s*%", lambda m: float(m.group(1))),
    ],
    "blocking_defect_severities": [
        (
            r"no\s+open\s+or\s+reopened\s+(critical)\s+defects?;\s*no\s+unexcepted\s+(high)\s+defects?",
            lambda m: [m.group(1).title(), m.group(2).title()],
        ),
    ],
    "security_blocking_severities": [
        (
            r"no\s+unresolved\s+non-exemptible\s+(critical)\s+finding;\s*(high)\s+findings?\s+meet\s+exception",
            lambda m: [m.group(1).title(), m.group(2).title()],
        ),
    ],
    "security_exceptions_permitted": [
        (r"only\s+[a-z]+\s+security\s+findings?\s+are\s+eligible\s+for\s+an\s+exception", lambda _m: True),
    ],
    "security_exception_severities": [
        (r"only\s+([a-z]+)\s+security\s+findings?\s+are\s+eligible\s+for\s+an\s+exception", lambda m: [m.group(1).title()]),
    ],
    "security_exception_required_approvers": [
        (
            r"approval\s+must\s+be\s+recorded\s+from\s+both\s+(?:the\s+)?([a-z ]+?)\s+and\s+(?:the\s+)?([a-z ]+?)(?:\.|$)",
            lambda m: [m.group(1).strip().title(), m.group(2).strip().title()],
        ),
    ],
    "security_exception_required_fields": [
        (
            r"identify\s+the\s+finding,\s*affected\s+release/build,\s*business\s+justification,\s*risk\s+owner,\s*and\s+compensating\s+controls",
            lambda _m: ["release_build", "business_justification", "risk_owner", "compensating_controls"],
        ),
    ],
    "security_exception_max_days": [
        (r"valid\s+for\s+no\s+more\s+than\s+([\d.]+)\s+calendar\s+days?\s+from\s+approval", lambda m: float(m.group(1))),
    ],
}

CLAUSE_LINE = re.compile(r"^\s*(?:clause\s+)?(SEC-EX-\d+|[A-Z]{2,4}-\d+|G-\d+)\b", re.I)
DECLARED_REQ_RE = re.compile(
    r"^\s*(?:(?:clause|rule|gate|mandatory\s+gate)\s+([A-Z]{2,4}-\d+|SEC-EX-\d+|G-\d+)|(SEC-EX-\d+|G-\d+))\s*[:\s\-]+(.+)$",
    re.I,
)
CUSTOM_MANDATORY_RE = re.compile(
    r"^\s*mandatory\s+gate\s*[:\-]\s*(.+)$",
    re.I,
)

# Known clause codes mapped to implemented engine capabilities
_KNOWN_CODE_CAPABILITIES = {
    "MG-1": "general_gate_rule",
    "MG-2": "evidence_completeness_and_build",
    "MG-3": "test_execution",
    "MG-4": "evidence_freshness",
    "PR-1": "pass_rate",
    "PR-2": "advisory_only",
    "PR-3": "advisory_only",
    "DS-1": "blocking_defects",
    "SE-1": "security_findings",
    "SE-2": "security_findings",
    "SE-3": "security_findings",
    "SE-4": "security_findings",
    "HM-1": "test_execution",
    "HM-2": "evidence_freshness",
    "HP-1": "pass_rate",
    "HD-1": "blocking_defects",
    "HS-1": "security_findings",
    "HS-2": "security_findings",
    "G-01": "evidence_completeness",
    "G-02": "build_consistency",
    "G-03": "test_execution",
    "G-04": "pass_rate",
    "G-05": "evidence_freshness",
    "G-06": "blocking_defects",
    "G-07": "security_findings",
    "SEC-EX-01": "security_findings",
    "SEC-EX-02": "security_findings",
    "SEC-EX-03": "security_findings",
    "SEC-EX-04": "security_findings",
    "SEC-EX-05": "security_findings",
    "SEC-EX-06": "security_findings",
    "SEC-EX-07": "security_findings",
}


def _convert(kind, raw):
    raw = raw.strip().rstrip(".")
    if kind == NUM:
        return float(raw)
    if kind == BOOL:
        return raw.lower() == "yes"
    return [x.strip() for x in re.split(r"[,;]|\band\b", raw) if x.strip() and x.strip().lower() != "none"]


def _norm_val(val):
    if isinstance(val, list):
        return sorted(str(x).strip().lower() for x in val)
    return val


def _make_ref(param_name, val, line, chunk):
    cl = CLAUSE_LINE.match(line)
    return {
        "param": param_name,
        "value": val,
        "clause": cl.group(1).upper() if cl else None,
        "policy_id": chunk.get("policy_id"),
        "version": chunk.get("version"),
        "source_role": chunk.get("source_role"),
        "demonstration_sample": bool(chunk.get("demonstration_sample")),
        "source": chunk["source"],
        "page": chunk.get("page"),
        "section": chunk.get("section"),
        "section_title": chunk.get("section_title"),
        "chunk_id": chunk["id"],
        "text": line.strip(),
    }


def parse_params(chunks):
    """Extract policy parameters and source references from applicable chunks.
    Conflicting values across chunks or policies are NEVER silently merged: they are
    recorded in `conflicts` and reset to None ('Details to be confirmed').
    """
    found, conflicts = {}, {}

    def record(name, val, line, chunk):
        ref = _make_ref(name, val, line, chunk)
        if name in found and _norm_val(found[name]["value"]) != _norm_val(val):
            pair = conflicts.setdefault(name, [found[name]])
            if all(r["chunk_id"] != ref["chunk_id"] or r["text"] != ref["text"] for r in pair):
                pair.append(ref)
        found.setdefault(name, ref)

    for c in chunks:
        for line in c["text"].splitlines():
            matched_param = False
            for name, (kind, rx, _) in PARAM_SPECS.items():
                m = re.search(rx, line, re.I)
                if m:
                    record(name, _convert(kind, m.group(1)), line, c)
                    matched_param = True
            if matched_param:
                continue
            for name, specs in PROSE_EXTRACTORS.items():
                for rx, fn in specs:
                    m = re.search(rx, line, re.I)
                    if m:
                        record(name, fn(m), line, c)
                        break

    for name in conflicts:
        found.pop(name, None)

    params = {n: found[n]["value"] if n in found else None for n in PARAM_SPECS}
    refs = {n: format_ref(found[n]) for n in found}
    return params, refs, found, conflicts


def format_ref(r):
    """Format a policy reference including policy ID, version, source, page, section, and clause."""
    parts = []
    if r.get("policy_id") and r.get("policy_id") != r.get("source") and not r.get("checklist"):
        parts.append(r["policy_id"])
    parts.append(r["source"])
    if r.get("version"):
        parts.append(f"v{r['version']}")
    if r.get("page"):
        parts.append(f"p{r['page']}")
    if r.get("section"):
        parts.append(f"§{r['section']} {r.get('section_title') or ''}".strip())
    elif r.get("section_title") and r.get("section_title") != "Preamble":
        parts.append(r["section_title"])
    if r.get("clause"):
        parts.append(f"clause {r['clause']}")
    return " ".join(parts)


def format_conflict_details(conflicts):
    """Build structured conflict descriptions for reporting without inventing precedence."""
    out = []
    for param, refs in conflicts.items():
        sides = "; ".join(f"{r['value']} ({format_ref(r)})" for r in refs)
        out.append({
            "param": param,
            "values": [r["value"] for r in refs],
            "refs": [format_ref(r) for r in refs],
            "message": f"Conflicting policy values for '{param}' without defined precedence (Details to be confirmed): {sides}",
        })
    return out


def reconcile_mandatory_requirements(chunks):
    """Reconcile mandatory clauses/gates declared in retrieved chunks with implemented gate checks.
    Returns:
      - declared_codes: all detected gate/clause codes
      - mapped_capabilities: set of implemented capabilities referenced by the policy
      - split_evidence_gates: True if G-01 and G-02 are declared as separate mandatory gates
      - unmapped_requirements: list of mandatory requirements that cannot be automatically verified
      - demonstration_sources: sources marked as demonstration samples
    """
    seen_codes = set()
    declared = []
    unmapped = []
    mapped_caps = set()
    demo_sources = sorted({c["source"] for c in chunks if c.get("demonstration_sample")})

    for c in chunks:
        for line in c["text"].splitlines():
            sline = line.strip()
            if not sline:
                continue
            m = DECLARED_REQ_RE.match(sline)
            if m:
                code = (m.group(1) or m.group(2)).upper()
                body = m.group(3).strip()
                if code in seen_codes:
                    continue
                seen_codes.add(code)
                cap = _KNOWN_CODE_CAPABILITIES.get(code)
                ref_obj = {
                    "code": code,
                    "title": body[:90],
                    "text": sline,
                    "policy_id": c.get("policy_id"),
                    "version": c.get("version"),
                    "source": c["source"],
                    "page": c.get("page"),
                    "section": c.get("section"),
                    "section_title": c.get("section_title"),
                    "clause": code,
                }
                ref_obj["ref"] = format_ref(ref_obj)
                declared.append({"code": code, "capability": cap, **ref_obj})
                if cap:
                    mapped_caps.add(cap)
                else:
                    unmapped.append(ref_obj)
                continue

            cm = CUSTOM_MANDATORY_RE.match(sline)
            if cm:
                body = cm.group(1).strip()
                code = f"CUSTOM_{len(unmapped) + 1}"
                ref_obj = {
                    "code": code,
                    "title": body[:90],
                    "text": sline,
                    "policy_id": c.get("policy_id"),
                    "version": c.get("version"),
                    "source": c["source"],
                    "page": c.get("page"),
                    "section": c.get("section"),
                    "section_title": c.get("section_title"),
                    "clause": None,
                }
                ref_obj["ref"] = format_ref(ref_obj)
                declared.append({"code": code, "capability": None, **ref_obj})
                unmapped.append(ref_obj)

    split_evidence = ("evidence_completeness" in mapped_caps and "build_consistency" in mapped_caps)
    return {
        "declared_codes": sorted(seen_codes),
        "mapped_capabilities": sorted(mapped_caps),
        "split_evidence_gates": split_evidence,
        "unmapped_requirements": unmapped,
        "demonstration_sources": demo_sources,
    }


def missing_required(params):
    """Return required parameter keys that remain unconfirmed."""
    miss = [n for n, (_, _, req) in PARAM_SPECS.items() if req and params.get(n) is None]
    if params.get("security_exceptions_permitted") is True and params.get("security_exception_severities") is None:
        miss.append("security_exception_severities")
    return miss
