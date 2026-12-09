import streamlit as st

from src.embedding_manager import EmbeddingManager
from src.rag_assistant import (
    DEFAULT_OLLAMA_MODEL,
    DEFAULT_OLLAMA_URL,
    OllamaClient,
    OllamaUnavailableError,
    ReleasePolicyAssistant,
    extract_citations,
)
from src.retriever import PolicyRetriever, RELEVANCE_DISTANCE_THRESHOLD
from src.vector_store import VectorStore, sync_policy_directory


POLICIES_DIR = "data/policies"
CHROMA_DB_DIR = "./chroma_db"


st.set_page_config(
    page_title="Software Release Readiness Assistant",
    page_icon="🛡️",
    layout="wide",
    initial_sidebar_state="expanded",
)


def inject_dashboard_styles():
    st.markdown(
        """
        <style>
        .stApp {
            background-color: #0B1120;
            color: #E5E7EB;
        }
        section[data-testid="stSidebar"] {
            background-color: #0F172A;
            border-right: 1px solid #1E293B;
        }
        .dashboard-banner {
            background: linear-gradient(135deg, #0F172A 0%, #172554 100%);
            border: 1px solid #1E3A8A;
            border-radius: 12px;
            padding: 1.15rem 1.4rem;
            margin-bottom: 1rem;
        }
        .dashboard-banner h1 {
            margin: 0;
            font-size: 1.65rem;
            font-weight: 700;
            color: #F8FAFC;
            letter-spacing: -0.01em;
        }
        .dashboard-banner p {
            margin: 0.35rem 0 0 0;
            font-size: 0.92rem;
            color: #CBD5E1;
        }
        .citation-grid {
            display: flex;
            flex-wrap: wrap;
            gap: 0.5rem;
            margin-top: 0.5rem;
            margin-bottom: 0.5rem;
        }
        .citation-pill {
            background-color: #1E293B;
            border: 1px solid #334155;
            border-left: 3px solid #38BDF8;
            border-radius: 8px;
            padding: 0.45rem 0.75rem;
            font-size: 0.82rem;
            color: #E2E8F0;
        }
        .citation-pill strong {
            color: #7DD3FC;
        }
        .doc-card {
            background-color: #111827;
            border: 1px solid #1F2937;
            border-radius: 8px;
            padding: 0.65rem 0.8rem;
            margin-bottom: 0.5rem;
            font-size: 0.84rem;
        }
        .doc-card-title {
            font-weight: 600;
            color: #F1F5F9;
            word-break: break-word;
        }
        .doc-card-meta {
            color: #94A3B8;
            font-size: 0.78rem;
            margin-top: 0.2rem;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


@st.cache_resource(show_spinner="Loading sentence-transformer embedding model...")
def get_embedding_manager():
    return EmbeddingManager()


@st.cache_resource
def get_vector_store():
    return VectorStore(database_path=CHROMA_DB_DIR)


def get_assistant():
    embedding_manager = get_embedding_manager()
    vector_store = get_vector_store()
    retriever = PolicyRetriever(
        embedding_manager=embedding_manager,
        vector_store=vector_store,
        relevance_threshold=RELEVANCE_DISTANCE_THRESHOLD,
    )
    llm_client = OllamaClient(
        base_url=DEFAULT_OLLAMA_URL,
        model=DEFAULT_OLLAMA_MODEL,
    )
    return ReleasePolicyAssistant(retriever=retriever, llm_client=llm_client)


def run_policy_sync(force=False):
    embedding_manager = get_embedding_manager()
    vector_store = get_vector_store()
    return sync_policy_directory(
        directory_path=POLICIES_DIR,
        embedding_manager=embedding_manager,
        vector_store=vector_store,
        force=force,
    )


def render_citations(citations):
    if not citations:
        return

    st.markdown("**Source Citations**")
    pills_html = ['<div class="citation-grid">']
    for item in citations:
        source = item.get("source", "unknown")
        page = item.get("page", "?")
        section = item.get("section_heading", "Document Overview")
        version = item.get("document_version", "Unknown")
        similarity = item.get("similarity", 0.0)
        pills_html.append(
            f'<div class="citation-pill">'
            f'<strong>{source}</strong> · Page {page} · {section} '
            f'<span style="color:#94A3B8;">(v{version}, sim {similarity:.2f})</span>'
            f"</div>"
        )
    pills_html.append("</div>")
    st.markdown("".join(pills_html), unsafe_allow_html=True)


def render_evidence_expander(evidence):
    if not evidence:
        return

    with st.expander(f"Retrieved Policy Evidence ({len(evidence)} chunks)", expanded=False):
        for idx, chunk in enumerate(evidence, start=1):
            meta = chunk.get("metadata") or {}
            source = meta.get("source", "unknown")
            page = meta.get("page", "?")
            section = meta.get("section_heading", "Document Overview")
            version = meta.get("document_version", "Unknown")
            distance = chunk.get("distance", 0.0)
            similarity = chunk.get("similarity", 0.0)

            st.markdown(
                f"**Excerpt {idx}** — `{source}` | Page `{page}` | "
                f"Section: `{section}` | Version: `{version}` | "
                f"Similarity: `{similarity:.4f}` (Distance: `{distance:.4f}`)"
            )
            st.code(chunk.get("text", ""), language=None)


def initialize_session():
    if "messages" not in st.session_state:
        st.session_state.messages = []

    if "initial_sync_done" not in st.session_state:
        try:
            st.session_state.last_sync_summary = run_policy_sync(force=False)
            st.session_state.sync_error = None
        except FileNotFoundError as exc:
            st.session_state.last_sync_summary = None
            st.session_state.sync_error = str(exc)
        st.session_state.initial_sync_done = True


def render_sidebar():
    vector_store = get_vector_store()
    llm_client = OllamaClient(
        base_url=DEFAULT_OLLAMA_URL,
        model=DEFAULT_OLLAMA_MODEL,
    )

    with st.sidebar:
        st.header("Policy Knowledge Base")

        # Document re-indexing controls
        col1, col2 = st.columns(2)
        with col1:
            if st.button("Sync Policies", use_container_width=True, type="primary"):
                with st.spinner("Syncing policy documents..."):
                    try:
                        st.session_state.last_sync_summary = run_policy_sync(force=False)
                        st.session_state.sync_error = None
                    except Exception as exc:
                        st.session_state.sync_error = str(exc)
        with col2:
            if st.button("Force Re-index", use_container_width=True):
                with st.spinner("Re-indexing all policy PDFs..."):
                    try:
                        st.session_state.last_sync_summary = run_policy_sync(force=True)
                        st.session_state.sync_error = None
                    except Exception as exc:
                        st.session_state.sync_error = str(exc)

        if st.session_state.get("sync_error"):
            st.error(st.session_state.sync_error)

        sync_summary = st.session_state.get("last_sync_summary")
        if sync_summary:
            if sync_summary.get("indexed"):
                st.success(f"Indexed: {', '.join(sync_summary['indexed'])}")
            if sync_summary.get("removed"):
                st.info(f"Removed obsolete: {', '.join(sync_summary['removed'])}")
            for skipped in sync_summary.get("unsupported", []):
                st.warning(f"Skipped `{skipped['file']}` — {skipped['reason']}")

        indexed_docs = vector_store.list_indexed_documents()
        total_chunks = vector_store.get_collection_count()
        st.caption(f"Total indexed chunks: **{total_chunks}** · Relevance distance ≤ `{RELEVANCE_DISTANCE_THRESHOLD:.2f}`")

        if not indexed_docs:
            st.warning("No policy documents indexed in ChromaDB.")
        else:
            for doc in indexed_docs:
                st.markdown(
                    f"""
                    <div class="doc-card">
                        <div class="doc-card-title">📄 {doc['source']}</div>
                        <div class="doc-card-meta">
                            Version: {doc['document_version']} · Pages: {doc['page_count']} · Chunks: {doc['chunks']}
                        </div>
                    </div>
                    """,
                    unsafe_allow_html=True,
                )

        st.divider()
        st.subheader("LLM Backend Status")
        ollama_ok, ollama_msg, _models = llm_client.check_availability()
        if ollama_ok:
            st.success(ollama_msg)
        else:
            st.error(ollama_msg)

        st.divider()
        if st.button("Clear Conversation", use_container_width=True):
            st.session_state.messages = []
            st.rerun()


def main():
    inject_dashboard_styles()
    initialize_session()
    render_sidebar()

    st.markdown(
        """
        <div class="dashboard-banner">
            <h1>Software Release Readiness Assistant</h1>
            <p>
                Evidence-grounded Q&amp;A over indexed release policies and standards.
                Advisory only — all claims require supporting policy citations.
            </p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if not st.session_state.messages:
        st.info(
            "Ask a question about the indexed release policies (e.g., "
            "*\"Can an open Critical defect block a release?\"*, "
            "*\"How long can a security exception remain valid?\"*, or "
            "*\"What are the four groups in the Secure Software Development Framework?\"*)."
        )

    for message in st.session_state.messages:
        with st.chat_message(message["role"]):
            if message.get("error"):
                st.error(message["error"])
            if message.get("content"):
                st.markdown(message["content"])
            if message["role"] == "assistant":
                render_citations(message.get("citations", []))
                render_evidence_expander(message.get("evidence", []))

    user_prompt = st.chat_input("Ask a question about release policies...")
    if user_prompt is not None:
        cleaned_prompt = user_prompt.strip()
        if not cleaned_prompt:
            st.warning("Please enter a non-empty question.")
            return

        st.session_state.messages.append({"role": "user", "content": cleaned_prompt})
        with st.chat_message("user"):
            st.markdown(cleaned_prompt)

        with st.chat_message("assistant"):
            assistant = get_assistant()
            validation = None
            response_payload = None
            error_message = None

            with st.status("Retrieving policy evidence and generating answer...", expanded=True) as status:
                st.write("1. Embedding query and searching ChromaDB...")
                validation = assistant.retriever.retrieve_validated(cleaned_prompt, top_k=5)

                if not validation["has_relevant_evidence"]:
                    status.update(
                        label="Relevance validation: insufficient policy evidence found",
                        state="complete",
                    )
                    response_payload = assistant.answer_from_validation(
                        cleaned_prompt, validation
                    )
                else:
                    st.write(
                        f"2. Validated {len(validation['relevant_chunks'])} relevant policy chunk(s). "
                        f"Querying Ollama ({DEFAULT_OLLAMA_MODEL})..."
                    )
                    try:
                        response_payload = assistant.answer_from_validation(
                            cleaned_prompt, validation
                        )
                        status.update(label="Grounded answer generated", state="complete")
                    except OllamaUnavailableError as exc:
                        error_message = (
                            f"Unable to generate answer because Ollama is unavailable: {exc}"
                        )
                        status.update(label="Ollama unavailable", state="error")
                        response_payload = {
                            "answer": "",
                            "citations": extract_citations(validation["relevant_chunks"]),
                            "evidence": validation["relevant_chunks"],
                        }

            if error_message:
                st.error(error_message)
            if response_payload and response_payload.get("answer"):
                st.markdown(response_payload["answer"])
            if response_payload:
                render_citations(response_payload.get("citations", []))
                render_evidence_expander(response_payload.get("evidence", []))

            st.session_state.messages.append({
                "role": "assistant",
                "content": response_payload.get("answer", "") if response_payload else "",
                "error": error_message,
                "citations": response_payload.get("citations", []) if response_payload else [],
                "evidence": response_payload.get("evidence", []) if response_payload else [],
            })


if __name__ == "__main__":
    main()
