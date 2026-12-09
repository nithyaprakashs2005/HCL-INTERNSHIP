from src.embedding_manager import EmbeddingManager
from src.retriever import PolicyRetriever
from src.vector_store import VectorStore, sync_policy_directory


POLICIES_DIR = "data/policies"


def main():
    # 1. Initialize embedding model and persistent vector store
    embedding_manager = EmbeddingManager()
    vector_store = VectorStore()

    # 2. Sync all policy PDFs from data/policies/ (skips unchanged, replaces updated)
    sync_summary = sync_policy_directory(
        directory_path=POLICIES_DIR,
        embedding_manager=embedding_manager,
        vector_store=vector_store,
    )

    print("Indexed sources:", sync_summary["indexed"])
    print("Skipped (unchanged):", sync_summary["skipped"])
    if sync_summary["unsupported"]:
        print("Unsupported files skipped:", sync_summary["unsupported"])
    print("Total documents in ChromaDB:", vector_store.get_collection_count())

    # 3. Create the retriever with calibrated relevance threshold
    retriever = PolicyRetriever(embedding_manager, vector_store)

    # 4. Test policy and out-of-scope questions
    test_questions = [
        "Can an open Critical defect block a release?",
        "What is the minimum test pass rate?",
        "When can a High security finding receive an exception?",
        "What happens when no tests have been executed?",
        "How long can a security exception remain valid?",
        "Can the agent deploy software automatically?",
        "What is the recipe for chocolate chip cookies?",
    ]

    for question in test_questions:
        print("\n" + "=" * 70)
        print("QUESTION:", question)
        print("=" * 70)

        validation = retriever.retrieve_validated(question, top_k=3)
        if not validation["has_relevant_evidence"]:
            print(
                f"Insufficient policy evidence found "
                f"(best distance={validation['best_distance']:.4f}, "
                f"threshold={validation['threshold']:.2f})"
            )
            continue

        for result in validation["relevant_chunks"]:
            meta = result["metadata"]
            print(
                f"\nRank: {result['rank']} | Source: {meta.get('source')} | "
                f"Page: {meta.get('page')} | Section: {meta.get('section_heading')} | "
                f"Version: {meta.get('document_version')}"
            )
            print("Distance:", round(result["distance"], 4))
            print("Retrieved policy:")
            print(result["text"])


if __name__ == "__main__":
    main()
