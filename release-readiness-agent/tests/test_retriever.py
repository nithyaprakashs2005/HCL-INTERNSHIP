from pathlib import Path
from unittest.mock import MagicMock

import pymupdf
import pytest

from src.document_loader import (
    load_document,
    load_policies_from_directory,
    scan_policy_directory,
)
from src.embedding_manager import EmbeddingManager
from src.rag_assistant import (
    INSUFFICIENT_EVIDENCE_TEXT,
    OllamaClient,
    OllamaUnavailableError,
    ReleasePolicyAssistant,
)
from src.retriever import PolicyRetriever, RELEVANCE_DISTANCE_THRESHOLD
from src.text_chunker import create_chunks, split_text
from src.vector_store import VectorStore, sync_policy_directory


POLICIES_DIR = Path("data/policies")


def _create_sample_pdf(path: Path, pages_text: list[str], title: str = ""):
    """Helper to generate a real multi-page PDF for indexing/update tests."""
    doc = pymupdf.open()
    if title:
        doc.set_metadata({"title": title})
    for page_text in pages_text:
        page = doc.new_page()
        page.insert_text((50, 72), page_text, fontsize=11)
    doc.save(path)
    doc.close()


@pytest.fixture(scope="module")
def embedding_manager():
    return EmbeddingManager()


@pytest.fixture(scope="module")
def indexed_policy_store(tmp_path_factory, embedding_manager):
    """Index real policy PDFs from data/policies/ into an isolated test ChromaDB."""
    db_dir = tmp_path_factory.mktemp("chroma_policies")
    vector_store = VectorStore(database_path=db_dir)
    sync_summary = sync_policy_directory(
        directory_path=POLICIES_DIR,
        embedding_manager=embedding_manager,
        vector_store=vector_store,
    )
    retriever = PolicyRetriever(
        embedding_manager=embedding_manager,
        vector_store=vector_store,
        relevance_threshold=RELEVANCE_DISTANCE_THRESHOLD,
    )
    yield vector_store, retriever, sync_summary
    vector_store.close()


def test_relevant_policy_questions_and_complete_statements(indexed_policy_store):
    _vs, retriever, _summary = indexed_policy_store

    cases = [
        (
            "Can an open Critical defect block a release?",
            "release_criteria.pdf",
            2,
            "Open or Reopened: mandatory No-Go",
        ),
        (
            "What is the minimum test pass rate?",
            "release_criteria.pdf",
            2,
            "Pass rate = (Total passed tests / Total executed tests)",
        ),
        (
            "How long can a security exception remain valid?",
            "release_criteria.pdf",
            2,
            "14 calendar days from approval",
        ),
        (
            "Can the agent deploy software automatically?",
            "release_criteria.pdf",
            3,
            "must not initiate, schedule, or execute deployment",
        ),
        (
            "What are the four groups in the Secure Software Development Framework?",
            "NIST.SP.800-218.pdf",
            13,
            "Prepare the Organization (PO)",
        ),
    ]

    for question, expected_source, expected_page, expected_phrase in cases:
        validation = retriever.retrieve_validated(question, top_k=5)
        assert validation["has_relevant_evidence"] is True, f"Failed relevance for: {question}"
        assert validation["best_distance"] <= RELEVANCE_DISTANCE_THRESHOLD

        top_chunk = validation["relevant_chunks"][0]
        assert top_chunk["metadata"]["source"] == expected_source
        assert top_chunk["metadata"]["page"] == expected_page

        combined_text = "\n".join(c["text"] for c in validation["relevant_chunks"])
        assert expected_phrase in combined_text


def test_irrelevant_questions_rejected_by_calibrated_threshold(indexed_policy_store):
    _vs, retriever, _summary = indexed_policy_store

    irrelevant_questions = [
        "What is the recipe for chocolate chip cookies?",
        "Who won the FIFA World Cup in 2022?",
        "What is the release date of iPhone 16?",
        "How do I tune an acoustic guitar?",
    ]

    mock_llm = MagicMock()
    assistant = ReleasePolicyAssistant(retriever=retriever, llm_client=mock_llm)

    for question in irrelevant_questions:
        validation = retriever.retrieve_validated(question, top_k=5)
        assert validation["has_relevant_evidence"] is False, (
            f"Irrelevant question unexpectedly passed threshold: {question} "
            f"(distance={validation['best_distance']})"
        )
        assert validation["best_distance"] > RELEVANCE_DISTANCE_THRESHOLD

        response = assistant.answer_question(question)
        assert response["sufficient_evidence"] is False
        assert response["answer"].startswith(INSUFFICIENT_EVIDENCE_TEXT)
        assert response["citations"] == []
        mock_llm.generate.assert_not_called()


def test_missing_policy_documents_raise_file_not_found(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_document(tmp_path / "does_not_exist.pdf")

    with pytest.raises(FileNotFoundError):
        scan_policy_directory(tmp_path / "missing_policies_dir")


def test_empty_questions_raise_value_error(indexed_policy_store):
    _vs, retriever, _summary = indexed_policy_store
    assistant = ReleasePolicyAssistant(retriever=retriever, llm_client=MagicMock())

    for empty_query in ["", "   ", "\n\t  ", None]:
        with pytest.raises(ValueError, match="empty"):
            retriever.retrieve(empty_query)
        with pytest.raises(ValueError, match="empty"):
            assistant.answer_question(empty_query)


def test_unsupported_file_formats_handled(tmp_path, embedding_manager):
    txt_file = tmp_path / "notes.txt"
    txt_file.write_text("Some plain text note", encoding="utf-8")

    with pytest.raises(ValueError, match="Unsupported document format"):
        load_document(txt_file)

    pdf_file = tmp_path / "valid_policy.pdf"
    _create_sample_pdf(
        pdf_file,
        ["Version 1.0\n\nPurpose\nAll production releases require peer code review."],
    )

    docs, skipped = load_policies_from_directory(tmp_path, return_skipped=True)
    assert len(docs) == 1
    assert docs[0]["source"] == "valid_policy.pdf"
    assert len(skipped) == 1
    assert skipped[0]["file"] == "notes.txt"

    db_dir = tmp_path / "db"
    vs = VectorStore(database_path=db_dir)
    try:
        summary = sync_policy_directory(
            directory_path=tmp_path,
            embedding_manager=embedding_manager,
            vector_store=vs,
        )
        assert summary["indexed"] == ["valid_policy.pdf"]
        assert len(summary["unsupported"]) == 1
        assert summary["unsupported"][0]["file"] == "notes.txt"
    finally:
        vs.close()


def test_duplicate_document_indexing_prevented(tmp_path, embedding_manager):
    pdf_file = tmp_path / "policy_dup.pdf"
    _create_sample_pdf(
        pdf_file,
        [
            "Version 2.1\n\n1. Gate Rules\nReleases must achieve at least 95% test pass rate.",
            "2. Approval\nBoth Release Manager and Security Lead must sign off.",
        ],
    )

    vs = VectorStore(database_path=tmp_path / "db")
    try:
        first_sync = sync_policy_directory(
            directory_path=tmp_path,
            embedding_manager=embedding_manager,
            vector_store=vs,
        )
        initial_count = vs.get_collection_count()
        assert first_sync["indexed"] == ["policy_dup.pdf"]
        assert initial_count >= 2

        second_sync = sync_policy_directory(
            directory_path=tmp_path,
            embedding_manager=embedding_manager,
            vector_store=vs,
        )
        assert second_sync["indexed"] == []
        assert second_sync["skipped"] == ["policy_dup.pdf"]
        assert vs.get_collection_count() == initial_count
    finally:
        vs.close()


def test_updated_pdf_replaces_obsolete_chunks(tmp_path, embedding_manager):
    pdf_file = tmp_path / "evolving_policy.pdf"
    _create_sample_pdf(
        pdf_file,
        [
            "Version 1.0\n\n1. Exception Validity\nSecurity exceptions expire after 30 calendar days.",
            "2. Legacy Rule\nLegacy smoke suite requires manual spreadsheet signoff.",
            "3. Deprecated Appendix\nOld staging environment ZETA-99 must be audited weekly.",
        ],
    )

    vs = VectorStore(database_path=tmp_path / "db")
    try:
        sync_policy_directory(
            directory_path=tmp_path,
            embedding_manager=embedding_manager,
            vector_store=vs,
        )
        v1_count = vs.get_collection_count()
        assert v1_count >= 3

        # Update PDF: fewer pages, new rule (14 days instead of 30 days), remove ZETA-99
        _create_sample_pdf(
            pdf_file,
            [
                "Version 2.0\n\n1. Exception Validity\nSecurity exceptions expire after 14 calendar days.",
            ],
        )

        resync = sync_policy_directory(
            directory_path=tmp_path,
            embedding_manager=embedding_manager,
            vector_store=vs,
        )
        assert resync["indexed"] == ["evolving_policy.pdf"]
        v2_count = vs.get_collection_count()
        assert v2_count < v1_count

        stored = vs.get_source_records("evolving_policy.pdf")
        stored_docs = vs.collection.get(where={"source": "evolving_policy.pdf"})["documents"]
        combined = "\n".join(stored_docs)
        assert "14 calendar days" in combined
        assert "30 calendar days" not in combined
        assert "ZETA-99" not in combined
        assert stored["metadatas"][0]["document_version"] == "2.0"
    finally:
        vs.close()


def test_source_page_section_and_version_metadata(indexed_policy_store):
    _vs, retriever, _summary = indexed_policy_store

    sec_results = retriever.retrieve("Security exception rules SEC-EX-05 14 calendar days", top_k=3)
    assert sec_results
    top_meta = sec_results[0]["metadata"]
    assert top_meta["source"] == "release_criteria.pdf"
    assert top_meta["page"] == 2
    assert top_meta["section_heading"] == "3. Security exception rules"
    assert top_meta["document_version"] == "1.0"

    nist_results = retriever.retrieve("four groups Prepare the Organization Protect Software", top_k=3)
    assert nist_results
    nist_meta = nist_results[0]["metadata"]
    assert nist_meta["source"] == "NIST.SP.800-218.pdf"
    assert nist_meta["page"] == 13
    assert nist_meta["document_version"] == "1.1"
    assert "Secure Software Development Framework" in nist_meta["section_heading"]


def test_chunker_preserves_complete_sentences_and_paragraphs():
    sample_text = (
        "First complete policy paragraph explaining that every release gate must pass. "
        "Mandatory gates must not be averaged into an overall score.\n\n"
        "Second complete policy paragraph stating that Open and Reopened Critical defects "
        "always result in a mandatory No-Go recommendation. "
        "Closed defects do not block release if backed by a defect record."
    )
    chunks = split_text(sample_text, chunk_size=220, overlap=60)
    assert len(chunks) >= 2
    for chunk in chunks:
        # Every chunk starts with a capital letter (no mid-word / mid-sentence fragments)
        assert chunk[0].isupper(), f"Chunk started mid-sentence: {chunk!r}"
        assert chunk.endswith("."), f"Chunk ended mid-sentence: {chunk!r}"

    docs = load_document(POLICIES_DIR / "release_criteria.pdf")
    policy_chunks = create_chunks(docs, chunk_size=800, overlap=120)
    assert any(
        "Pass rate = (Total passed tests / Total executed tests)" in c["text"]
        and "do not treat missing test evidence as a pass." in c["text"]
        for c in policy_chunks
    )


def test_rag_pipeline_uses_retrieval_before_llm_and_handles_ollama_errors(
    indexed_policy_store, monkeypatch
):
    _vs, retriever, _summary = indexed_policy_store

    # 1. Grounded path with mocked OllamaClient
    mock_llm = MagicMock()
    mock_llm.generate.return_value = (
        "**Explicit Policy Statements**\n"
        "A security exception may be valid for no more than 14 calendar days "
        "from approval [release_criteria.pdf, Page 2]."
    )
    assistant = ReleasePolicyAssistant(retriever=retriever, llm_client=mock_llm)
    result = assistant.answer_question("How long can a security exception remain valid?")

    assert result["sufficient_evidence"] is True
    assert "14 calendar days" in result["answer"]
    assert any(
        c["source"] == "release_criteria.pdf" and c["page"] == 2
        for c in result["citations"]
    )
    assert len(result["evidence"]) >= 1
    assert mock_llm.generate.call_count == 1
    _sys_prompt, user_prompt = mock_llm.generate.call_args[0]
    assert "<policy_context>" in user_prompt
    assert "release_criteria.pdf" in user_prompt

    # 2. Ollama unreachable raises clear OllamaUnavailableError
    import requests as req_lib

    def _fail_get(*args, **kwargs):
        raise req_lib.ConnectionError("Connection refused")

    monkeypatch.setattr(req_lib, "get", _fail_get)
    offline_client = OllamaClient(base_url="http://localhost:11434", model="qwen3:4b")
    offline_assistant = ReleasePolicyAssistant(retriever=retriever, llm_client=offline_client)

    with pytest.raises(OllamaUnavailableError, match="unavailable"):
        offline_assistant.answer_question("Can an open Critical defect block a release?")


def test_ollama_client_disables_qwen_thinking_and_allows_slow_inference(monkeypatch):
    import requests as req_lib

    class FakeResponse:
        status_code = 200
        text = ""

        def raise_for_status(self):
            pass

        def json(self):
            return {"message": {"content": "Grounded answer."}}

    post_calls = []

    def fake_get(*args, **kwargs):
        response = FakeResponse()
        response.json = lambda: {"models": [{"name": "qwen3:4b"}]}
        return response

    def fake_post(url, json, timeout):
        post_calls.append({"url": url, "json": json, "timeout": timeout})
        return FakeResponse()

    monkeypatch.setattr(req_lib, "get", fake_get)
    monkeypatch.setattr(req_lib, "post", fake_post)

    client = OllamaClient()
    assert client.generate("System prompt", "Policy question") == "Grounded answer."

    request = post_calls[0]
    assert request["timeout"] == (10, 600)
    assert request["json"]["think"] is False
    assert request["json"]["options"]["num_predict"] == 384
    assert request["json"]["messages"][1]["content"].startswith("/no_think\n\n")
