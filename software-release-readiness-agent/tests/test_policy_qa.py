"""Grounded Policy Q&A tests verifying citations and strict out-of-scope rejection."""
from pathlib import Path

from agent.policy_qa import INSUFFICIENT_EVIDENCE_TEXT, PolicyQAService

ROOT = Path(__file__).resolve().parent.parent
POLICY_FILES = sorted((ROOT / "sample_data" / "policies").glob("*")) + sorted(
    (ROOT / "sample_data" / "knowledge_base").glob("*")
)


def test_relevant_policy_questions_return_grounded_citations():
    qa = PolicyQAService(POLICY_FILES)
    questions = [
        ("Can an open Critical defect block a release?", "release_criteria"),
        ("What is the minimum test pass rate?", "release_criteria"),
        ("How long can a security exception remain valid?", "release_criteria.pdf"),
        ("What are the four groups in the Secure Software Development Framework?", "NIST.SP.800-218.pdf"),
    ]
    for q, expected_src_prefix in questions:
        res = qa.answer_question(q, use_llm=False)
        assert res["sufficient_evidence"] is True, f"Expected evidence for: {q}"
        assert res["citations"], f"Expected citations for: {q}"
        assert any(expected_src_prefix in c["source"] for c in res["citations"])


def test_out_of_scope_and_overlap_traps_rejected():
    qa = PolicyQAService(POLICY_FILES)
    traps = [
        "What is the recipe for chocolate chip cookies?",
        "Who won the FIFA World Cup in 2022?",
        "What is the release date of iPhone 16?",
        "How do I tune an acoustic guitar?",
    ]
    for q in traps:
        res = qa.answer_question(q, use_llm=False)
        assert res["sufficient_evidence"] is False, f"Trap unexpectedly passed: {q}"
        assert res["answer"].startswith(INSUFFICIENT_EVIDENCE_TEXT)
        assert res["citations"] == []
