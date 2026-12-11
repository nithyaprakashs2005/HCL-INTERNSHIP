"""Policy retriever and explicit policy-source registry:
- Distinguishes checklists, organizational policies, and reference standards
- Preserves policy ID, version, source, section, clause, page, and applicability metadata
- Enforces applicability grading and prevents reference standards from substituting for approval criteria
"""
import math
import re
from pathlib import Path

from .loaders import read_document

DOC_EXTS = {".pdf", ".docx", ".md", ".txt"}

ROLE_CHECKLIST = "checklist"
ROLE_ORG_POLICY = "organizational_policy"
ROLE_REFERENCE = "reference_standard"

HEADING_RE = re.compile(r"^\s*#*\s*(\d+(?:\.\d+)*)[.)]?\s+([A-Za-z][^:]{2,80})$")
UNNUMBERED_SECTION_RE = re.compile(
    r"^(Purpose|Scope|Test pass-rate calculation|Defect status handling|End of sample policy\b.*)$",
    re.I,
)
CLAUSE_RE = re.compile(r"\b(?:[A-Z]{2,4}-\d+|SEC-EX-\d+|G-\d+)\b")
ENV_ALIASES = {
    "prod": "production",
    "production": "production",
    "stage": "staging",
    "staging": "staging",
    "uat": "uat",
    "qa": "qa",
    "dev": "development",
    "development": "development",
    "test": "test",
}


def norm_env(v):
    """Normalize environment alias to canonical lowercase name or None if unsupported."""
    return ENV_ALIASES.get((v or "").strip().lower())


def _split(v):
    return [x.strip().lower() for x in re.split(r"[,;]", v) if x.strip()]


def _doc_meta(text, path=None):
    def find(rx):
        m = re.search(rx, text, re.I | re.M)
        return m.group(1).strip() if m else None

    fname = Path(path).name if path else ""
    checklist = find(r"^checklist\s*:\s*(.+)$")
    policy_id = find(r"\bPolicy\s+ID\s*[:\s]+([A-Z0-9][A-Z0-9.\-]+)")
    if not policy_id and re.search(r"\bNIST\s+SP\s+800-218\b", text, re.I):
        policy_id = "NIST.SP.800-218"
    if not policy_id and checklist:
        policy_id = checklist

    version = (
        find(r"^version\s*:\s*(.+)$")
        or find(r"\bVersion\s*[:\s]+v?(\d+(?:\.\d+)+)\b")
        or find(r"\bSSDF\s+VERSION\s+(\d+\.\d+)\b")
    )
    envs = _split(find(r"^applies to environments?\s*:\s*(.+)$") or "")
    rts = _split(find(r"^applies to release types?\s*:\s*(.+)$") or "")
    scope_m = re.search(r"(?:^|\n)Scope\s*\n+([^\n]+(?:\n[^\n]+)?)", text, re.I)
    scope_text = " ".join(scope_m.group(1).split()).strip() if scope_m else None

    low_head = text[:1600].lower()
    is_nist = "nist sp 800-218" in low_head or "nist.sp.800-218" in fname.lower()
    is_sample = bool(
        re.search(r"\b(demonstration sample|illustrative|not an approved organizational policy)\b", low_head)
    )

    if checklist:
        role = ROLE_CHECKLIST
    elif is_nist:
        role = ROLE_REFERENCE
    elif policy_id or re.search(r"\b(mandatory release gates|release criteria|release readiness policy)\b", low_head):
        role = ROLE_ORG_POLICY
    else:
        role = ROLE_REFERENCE

    return {
        "policy_id": policy_id,
        "checklist": checklist,
        "version": version,
        "source_role": role,
        "demonstration_sample": is_sample,
        "scope_text": scope_text,
        "release_types": rts,
        "environments": [ENV_ALIASES.get(e, e) for e in envs],
    }


_CACHE = {}


def chunk_document(path, source_priority=2, origin="policy_dir"):
    """Parse and chunk a policy document into section-aware chunks with full governance metadata."""
    path = Path(path)
    key = (str(path.resolve()), path.stat().st_mtime_ns)
    if key in _CACHE:
        cached = _CACHE[key]
        return [{**c, "source_priority": source_priority, "source_origin": origin} for c in cached]

    pages = read_document(path)
    full_text = "\n".join(t for _, t in pages)
    meta = _doc_meta(full_text, path)
    chunks, cur = [], None

    def flush():
        nonlocal cur
        if cur and "".join(cur["lines"]).strip():
            text = "\n".join(l for l in cur["lines"] if l.strip())
            for part in _split_long(text):
                chunks.append({
                    "id": f"{path.name}::{cur['num'] or 'x'}::{len(chunks)}",
                    "text": part,
                    "source": path.name,
                    "source_path": str(path.resolve()),
                    "page": cur["page"],
                    "section": cur["num"],
                    "section_title": cur["title"],
                    "clauses": sorted(set(CLAUSE_RE.findall(part))),
                    **meta,
                })
        cur = None

    for page, text in pages:
        for line in text.splitlines():
            sline = line.strip()
            m = HEADING_RE.match(sline)
            if m and len(sline) < 90:
                flush()
                cur = {"num": m.group(1), "title": m.group(2).strip(), "page": page, "lines": []}
            elif UNNUMBERED_SECTION_RE.match(sline) and len(sline) < 60:
                flush()
                cur = {"num": None, "title": sline, "page": page, "lines": []}
            else:
                if cur is None:
                    cur = {"num": None, "title": "Preamble", "page": page, "lines": []}
                cur["lines"].append(sline)
    flush()
    _CACHE[key] = chunks
    return [{**c, "source_priority": source_priority, "source_origin": origin} for c in chunks]


def _split_long(text, limit=1200):
    if len(text) <= limit:
        return [text]
    out, buf = [], ""
    for line in text.splitlines():
        if len(buf) + len(line) > limit and buf:
            out.append(buf)
            buf = ""
        buf += line + "\n"
    return out + ([buf] if buf.strip() else [])


def _tok(s):
    return [t[:-1] if len(t) > 3 and t.endswith("s") else t for t in re.findall(r"[a-z0-9]+", s.lower())]


class PolicyRegistry:
    """Explicit registry of policy sources shared identically by the decision engine and Policy Q&A."""

    def __init__(self, policy_dirs=None, kb_dirs=None, workspace_policy_dir=None):
        self.entries = []
        seen = set()

        def add_dir(directory, origin, priority):
            if not directory:
                return
            d = Path(directory)
            if not d.is_dir():
                return
            for p in sorted(d.iterdir()):
                if not p.is_file() or p.suffix.lower() not in DOC_EXTS:
                    continue
                rp = str(p.resolve())
                if rp in seen:
                    continue
                seen.add(rp)
                self.entries.append({"path": p, "origin": origin, "priority": priority})

        # Priority 1: thread-uploaded policies; 2: checklist policy dirs; 3: knowledge-base dirs
        add_dir(workspace_policy_dir, "uploaded", 1)
        for d in (policy_dirs or []):
            add_dir(d, "policy_dir", 2)
        for d in (kb_dirs or []):
            add_dir(d, "knowledge_base", 3)

    @property
    def paths(self):
        return [e["path"] for e in self.entries]


def applicable(chunk, flt):
    """Check whether a policy chunk applies to the requested checklist/policy, environment, and release type."""
    reasons = []
    role = chunk.get("source_role") or (ROLE_CHECKLIST if chunk.get("checklist") else ROLE_REFERENCE)

    if role == ROLE_REFERENCE:
        reasons.append("reference standard cannot substitute for organizational release approval criteria")
        return False, reasons

    want_target = (flt.get("checklist") or "").strip().lower()
    want_pid = (flt.get("policy_id") or "").strip().lower()
    have_cl = (chunk.get("checklist") or "").lower()
    have_pid = (chunk.get("policy_id") or "").lower()

    if role == ROLE_CHECKLIST:
        if want_target:
            if not have_cl or not (want_target == have_cl or want_target in have_cl or have_cl in want_target):
                reasons.append(f"checklist '{chunk.get('checklist')}' != '{flt['checklist']}'")
        if flt.get("environment"):
            envs = chunk.get("environments") or []
            if not envs:
                reasons.append("environment applicability not declared")
            elif "all" not in envs and flt["environment"] not in envs:
                reasons.append(f"environment {flt['environment']} not in {envs}")
        if flt.get("release_type"):
            rts = chunk.get("release_types") or []
            if not rts:
                reasons.append("release-type applicability not declared")
            elif "all" not in rts and flt["release_type"].lower() not in rts:
                reasons.append(f"release type {flt['release_type']} not in {rts}")
        return (not reasons), reasons

    # Organizational policy (e.g. REL-POL-001)
    if want_target or want_pid:
        target_key = want_pid or want_target
        pid_match = bool(have_pid and (target_key == have_pid or target_key in have_pid or have_pid in target_key))
        src_match = target_key in (chunk.get("source") or "").lower()
        if not (pid_match or src_match):
            reasons.append(
                f"organizational policy '{chunk.get('policy_id') or chunk.get('source')}' != '{flt.get('policy_id') or flt.get('checklist')}'"
            )
    if flt.get("environment"):
        envs = chunk.get("environments") or []
        if envs and "all" not in envs and flt["environment"] not in envs:
            reasons.append(f"environment {flt['environment']} not in {envs}")
    if flt.get("release_type"):
        rts = chunk.get("release_types") or []
        if rts and "all" not in rts and flt["release_type"].lower() not in rts:
            reasons.append(f"release type {flt['release_type']} not in {rts}")

    return (not reasons), reasons


class Retriever:
    """BM25 policy chunk retriever operating over a unified PolicyRegistry or path list."""

    def __init__(self, sources):
        self.chunks = []
        if isinstance(sources, PolicyRegistry):
            entries = sources.entries
        else:
            entries = [{"path": Path(p), "origin": "policy_dir", "priority": 2} for p in sources]

        for entry in entries:
            p = entry["path"]
            try:
                self.chunks += chunk_document(p, source_priority=entry["priority"], origin=entry["origin"])
            except Exception as e:
                self.chunks.append({
                    "id": f"{Path(p).name}::error",
                    "text": "",
                    "source": Path(p).name,
                    "source_path": str(Path(p)),
                    "source_priority": entry["priority"],
                    "source_origin": entry["origin"],
                    "source_role": ROLE_REFERENCE,
                    "policy_id": None,
                    "demonstration_sample": False,
                    "scope_text": None,
                    "page": None,
                    "section": None,
                    "section_title": f"UNREADABLE: {e}",
                    "clauses": [],
                    "checklist": None,
                    "version": None,
                    "release_types": [],
                    "environments": [],
                })

        self.by_id = {c["id"]: c for c in self.chunks}
        self._docs = [_tok(c["text"] + " " + (c["section_title"] or "") * 3) for c in self.chunks]
        self._doc_sets = [set(d) for d in self._docs]
        n = len(self._docs) or 1
        self._avg = sum(len(d) for d in self._docs) / n or 1
        df = {}
        for d in self._doc_sets:
            for t in d:
                df[t] = df.get(t, 0) + 1
        self._idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def checklists(self):
        return sorted({c["checklist"] for c in self.chunks if c.get("checklist")})

    def organizational_policies(self):
        return sorted({
            c["policy_id"]
            for c in self.chunks
            if c.get("source_role") == ROLE_ORG_POLICY and c.get("policy_id")
        })

    def policy_targets(self):
        """All selectable evaluation targets: declared checklists + organizational policies."""
        return sorted(set(self.checklists()) | set(self.organizational_policies()))

    def documents_summary(self):
        """Return summary metadata per indexed policy source file."""
        docs = {}
        for c in self.chunks:
            src = c["source"]
            entry = docs.setdefault(src, {
                "source": src,
                "policy_id": c.get("policy_id"),
                "source_role": c.get("source_role"),
                "source_origin": c.get("source_origin"),
                "source_priority": c.get("source_priority"),
                "demonstration_sample": bool(c.get("demonstration_sample")),
                "checklist": c.get("checklist"),
                "version": c.get("version") or "Unknown",
                "release_types": c.get("release_types") or [],
                "environments": c.get("environments") or [],
                "scope_text": c.get("scope_text"),
                "chunks": 0,
                "pages": set(),
                "clauses": set(),
                "error": c["section_title"] if str(c["id"]).endswith("::error") else None,
            })
            entry["chunks"] += 1
            if c.get("page"):
                entry["pages"].add(c["page"])
            entry["clauses"].update(c.get("clauses") or [])
        out = []
        for entry in sorted(docs.values(), key=lambda x: (x["source_priority"] or 99, x["source"].lower())):
            out.append({
                "source": entry["source"],
                "policy_id": entry["policy_id"],
                "source_role": entry["source_role"],
                "source_origin": entry["source_origin"],
                "source_priority": entry["source_priority"],
                "demonstration_sample": entry["demonstration_sample"],
                "checklist": entry["checklist"],
                "version": entry["version"],
                "release_types": entry["release_types"],
                "environments": entry["environments"],
                "scope_text": entry["scope_text"],
                "chunks": entry["chunks"],
                "page_count": len(entry["pages"]),
                "clauses": sorted(entry["clauses"]),
                "error": entry["error"],
            })
        return out

    def _score(self, q, i):
        d, s = self._docs[i], 0.0
        for t in set(q):
            f = d.count(t)
            if f:
                s += self._idf.get(t, 0) * f * 2.5 / (f + 1.5 * (0.25 + 0.75 * len(d) / self._avg))
        return s

    def search(self, query, flt=None, top_k=3):
        q = _tok(query)
        res = []
        for i, c in enumerate(self.chunks):
            if flt and not applicable(c, flt)[0]:
                continue
            s = self._score(q, i)
            if s > 0:
                res.append({**c, "score": round(s, 3)})
        return sorted(res, key=lambda r: (-r["score"], r.get("source_priority", 99)))[:top_k]
