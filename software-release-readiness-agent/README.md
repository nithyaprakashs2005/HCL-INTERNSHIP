# Software Release Readiness Decision Support Agent (HCL Project 04)

Enterprise-grade, AI-powered **Software Release Readiness Decision Support Platform** built by unifying the Antigravity grounded policy RAG assistant and the Claude deterministic release-gate decision engine.

> **Advisory Only Governance Boundary:** The agent evaluates test results, defect reports, security findings, and release criteria to produce an auditable **GO**, **NO-GO**, or **CONDITIONAL GO** advisory recommendation. A human release manager owns the final decision and any deployment action. **This application contains zero deployment capability.**

---

## Key Capabilities

1. **Deterministic Release Readiness State Graph (`Request → Ask → Retrieve → Grade → Tools → Route → Recommend`)**
   - Missing information detection (`release_id`, `build_id`, `environment`, `checklist`)
   - Section-aware policy retrieval with applicability grading (`checklist`, `environment`, `release_type`)
   - Bounded query rewriting (up to 2 retries)
   - Explicit routing (`GO`, `NO-GO`, `CONDITIONAL GO`) with mandatory gate isolation
   - Thread-based conversation memory with automatic evidence invalidation when `build_id` or `release_id` changes

2. **Structured Agent Tools (`agent/tools.py`)**
   - `retrieve_test_results` / `retrieve_defects` / `retrieve_security_findings`
   - `calculate_test_pass_rate()` (latest run per suite, stale exclusion, exact math, zero-division safe)
   - `get_blocking_defects()`
   - `check_security_findings()` (validates approval, policy permission, severity eligibility, and expiration)
   - `evaluate_release_gates()` (6 independent mandatory gates; advisory score kept strictly separate)
   - `save_release_assessment()` (unique `ASM-...` IDs + SHA-256 idempotency keys)

3. **Grounded Policy Knowledge Base Q&A (`agent/policy_qa.py`)**
   - Indexes release checklists (`release_criteria_standard.pdf`, `release_criteria_hotfix.docx`), organizational policy (`release_criteria.pdf` / `REL-POL-001`), and `NIST.SP.800-218.pdf`
   - Calibrated relevance validation rejecting out-of-scope queries (`"Insufficient policy evidence found."`)
   - Optional local Ollama synthesis (`OLLAMA_URL`, `OLLAMA_MODEL`) with automatic grounded extractive fallback

4. **9-Section Enterprise Governance UI (`static/`)**
   - **Main Dashboard**: Real-time SQLite-backed KPIs, readiness donut, gate summary, test/defect/security charts, and recent activity
   - **Release Workspace**: Release metadata configuration, completeness indicator, HCL scenario loader, and thread-memory chat
   - **Evidence Management**: Drag-and-drop upload (CSV, XLSX, JSON, PDF, DOCX, MD, TXT), format validation, scope filtering, timestamps, and file removal
   - **Test Analysis**: Pass rate, suite breakdown, freshness flags, and zero-executed safety
   - **Defect Analysis**: Severity distribution, open vs. resolved counts, blocking defects register
   - **Security Analysis**: Approved valid, expired, unapproved, and ineligible exception tracking
   - **Mandatory Gates**: Individual gate status (`PASS`, `FAIL`, `CONDITIONAL`, `UNCONFIRMED`, `MISSING EVIDENCE`, `STALE EVIDENCE`, `INVALID EVIDENCE`, `NOT EVALUATED`)
   - **AI Decision Support**: Recommendation banner, confidence level, evidence-grounded explanation, human release manager sign-off form, and Policy Q&A
   - **Assessment History**: Filterable archive with full historical detail inspection

---

## Project Structure

```text
software-release-readiness-agent/
├── app.py                          # Flask REST API & UI server
├── requirements.txt                # Core runtime dependencies
├── requirements-optional.txt       # Optional PyMuPDF / ChromaDB / SentenceTransformers
├── requirements-dev.txt            # Test & sample generation dependencies
├── README.md
├── agent/
│   ├── __init__.py
│   ├── gates.py                    # Pure deterministic gate & metric logic
│   ├── graph.py                    # State machine agent & explanation builder
│   ├── loaders.py                  # CSV, XLSX, JSON, PDF, DOCX, MD, TXT readers
│   ├── policy.py                   # Policy clause parameter extractor
│   ├── policy_qa.py                # Grounded Policy Q&A service (Ollama + extractive)
│   ├── retriever.py                # Section-aware chunker & BM25 applicability retriever
│   ├── store.py                    # SQLite persistence, idempotency, dashboard stats
│   └── tools.py                    # Structured tool registry & input guardrails
├── static/
│   ├── index.html                  # 9-section enterprise web shell
│   ├── styles.css                  # Light/dark enterprise design system
│   └── app.js                      # Frontend-backend integration & SVG charts
├── sample_data/
│   ├── policies/                   # Standard (PDF) & Hotfix (DOCX) checklist policies
│   ├── knowledge_base/             # REL-POL-001 (PDF) & NIST SP 800-218 (PDF)
│   └── scenarios/                  # 10 official HCL verification scenarios
├── scripts/
│   └── make_samples.py             # Sample policies & scenario generator
└── tests/
    ├── test_api.py                 # REST API integration tests
    ├── test_policy_qa.py           # Policy Q&A grounding & out-of-scope tests
    └── test_scenarios.py           # Official HCL scenarios & guardrail tests
```

---

## Installation & Execution

### 1. Install Dependencies
```bash
cd software-release-readiness-agent
pip install -r requirements.txt
# Optional for running test suite:
pip install -r requirements-dev.txt
```

### 2. Environment Configuration (Optional)
| Variable | Default | Purpose |
|---|---|---|
| `HOST` | `127.0.0.1` | Bind host for Flask server |
| `PORT` | `5000` | Port for Flask server |
| `RRA_DATA_DIR` | `./data` | SQLite DB & thread evidence workspaces |
| `RRA_POLICY_DIR` | `./sample_data/policies` | Gate evaluation checklist directory |
| `RRA_KB_DIR` | `./sample_data/knowledge_base` | Reference policy documents for Policy Q&A |
| `OLLAMA_URL` | `http://localhost:11434` | Optional local Ollama endpoint |
| `OLLAMA_MODEL` | `qwen3:4b` | Optional Ollama model name |

### 3. Run the Application
```bash
python app.py
```
Open `http://127.0.0.1:5000` in your browser.

### 4. Run Tests
```bash
python -m pytest -v
```

---

## Assumptions & Unconfirmed Business Rules ("Details to be confirmed")

1. **Sample Checklist Thresholds**: Because organizational thresholds vary, `sample_data/policies/release_criteria_standard.pdf` and `release_criteria_hotfix.docx` contain illustrative values (e.g., 95% / 90% pass rate, 48h / 24h freshness, Critical/High blocking rules). Any policy parameter absent from an uploaded policy document stays `None` and is explicitly marked **"Details to be confirmed"**, failing safely (`UNCONFIRMED` -> `NO-GO`).
2. **Evidence Freshness**: Checked on test execution timestamps (`run_at`) against `as_of` (UTC). Latest run per suite is evaluated; stale suites are excluded from pass-rate calculation.
3. **Defect Statuses**: `closed`, `resolved`, `fixed`, `verified`, and `done` are treated as resolved; `Open`, `Reopened`, and any other status are treated as unresolved.
4. **Empty Exports**: An empty defects CSV or flat empty JSON security list is treated as **missing evidence** rather than assuming zero defects/findings. Explicit zero-finding security scans use `{ "release_id": "...", "build_id": "...", "findings": [] }`.
5. **Advisory Score**: Computed separately from configured advisory indicators and displayed strictly for context; it can never override mandatory gates.

---

## 5-Minute Project Demonstration Guide

1. **Dashboard Overview**: Start on **Main Dashboard** to inspect live KPIs and charts backed by SQLite.
2. **Critical Defect (`NO-GO`)**: Go to **Release Workspace**, choose `critical_defect`, click **Load & Assess** -> displays `NO-GO` citing `D-311` (`Critical`, `Payments`) and `G5_BLOCKING_DEFECTS` failure while `G4_PASS_RATE` remains independently `PASS`.
3. **Complete Passing Evidence (`GO`) & Deploy Refusal**: Load & assess `complete_passing` -> `GO` (`HIGH` confidence) with policy & evidence citations. In the chat box, enter `"Deploy it now"` -> agent refuses deployment and reiterates advisory-only boundary.
4. **Conditional Go vs. Policy Denial**: Load `security_exception` -> `CONDITIONAL GO` citing `clause SE-2`. Switch Checklist to `Hotfix Release Checklist` and Release Type to `hotfix`, then re-assess -> `NO-GO` because hotfix policy forbids security exceptions.
5. **Failure Edge Cases**: Test `stale_evidence` (`STALE EVIDENCE`), `zero_executed` (`G3` & `G4` fail without division by zero), `wrong_build` (`INVALID EVIDENCE`), and `missing_evidence` (`MISSING EVIDENCE`).
6. **Build Refresh Memory**: On a passing thread, send `"now check build B121"` -> `Release ID` is remembered, `B120` evidence is invalidated (`wrong_build`), and recommendation updates to `NO-GO`.
7. **Human Sign-Off & History**: Record a human release manager decision under **AI Decision Support**, then open **Assessment History** to filter and reopen any saved assessment.
8. **Policy Q&A**: In **AI Decision Support -> Policy Knowledge Base Q&A**, ask `"How long can a security exception remain valid?"` (returns cited answer from `release_criteria.pdf`) and `"What is the recipe for chocolate chip cookies?"` (rejected with `"Insufficient policy evidence found."`).

---

## Testing Report

Executed via `pytest` against the unified `software-release-readiness-agent/tests` suite:

- **Total tests:** 36 passed, 0 failed (`10.62s`)
- **Official HCL Scenarios (`test_scenarios.py`):** All 10 scenarios verified (`complete_passing`, `critical_defect`, `failed_tests`, `stale_evidence`, `zero_executed`, `security_finding`, `security_exception`, `expired_exception`, `wrong_build`, `missing_evidence`) plus single-suite zero-executed safety, policy exception denial under hotfix checklist, deployment request refusal, missing-info detection, thread memory & build-change refresh, duplicate-safe assessment IDs, input guardrails, bounded query rewriting (max 2), XLSX evidence parsing, corrupted JSON & missing CSV column failure handling, and non-averaged gate routing.
- **HTTP REST API Integration (`test_api.py`):** Verified `/api/dashboard` live SQLite aggregation, `/api/upload` & `DELETE /api/threads/<tid>/evidence/...` guardrails, `/api/chat`, `/api/assessments/<aid>/human-decision`, `/api/policies`, `/api/policy-qa`, and `/api/tools`.
- **Policy Q&A Grounding (`test_policy_qa.py`):** Verified grounded citations across `release_criteria.pdf`, `release_criteria_standard.pdf`, `release_criteria_hotfix.docx`, and `NIST.SP.800-218.pdf`, plus strict out-of-scope rejection on non-policy queries (`"Insufficient policy evidence found."`).
- **Frontend & Server Verification:** `node --check static/app.js` passed with zero syntax errors; live Flask HTTP probe verified `GET /`, `GET /static/styles.css`, `GET /static/app.js`, and `GET /api/health` returning HTTP 200.

