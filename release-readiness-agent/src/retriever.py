# Calibrated using cosine distance (1 - cosine_similarity) on all-MiniLM-L6-v2
# across 13 in-scope policy queries (top-1 distances: 0.2120 - 0.5847) and
# 10 out-of-scope/irrelevant queries including lexical overlap traps such as
# "What is the release date of iPhone 16?" (top-1 distances: 0.7239 - 0.9004).
# Midpoint = 0.6543 -> threshold set to 0.65 (cosine similarity >= 0.35).
RELEVANCE_DISTANCE_THRESHOLD = 0.65


class PolicyRetriever:

    def __init__(
        self,
        embedding_manager,
        vector_store,
        relevance_threshold=RELEVANCE_DISTANCE_THRESHOLD,
    ):
        self.embedding_manager = embedding_manager
        self.vector_store = vector_store
        self.relevance_threshold = float(relevance_threshold)

    def retrieve(self, query, top_k=5, max_distance=None):
        """Retrieve ranked policy chunks for a non-empty query."""
        if not isinstance(query, str) or not query.strip():
            raise ValueError("Query cannot be empty")

        if top_k <= 0:
            raise ValueError("top_k must be positive")

        collection_count = self.vector_store.get_collection_count()
        if collection_count == 0:
            return []

        query_embedding = self.embedding_manager.generate_query_embedding(query)
        # Oversample slightly before slicing to keep HNSW recall high after deletes/updates
        n_results = min(max(top_k * 4, 20), collection_count)

        results = self.vector_store.collection.query(
            query_embeddings=[query_embedding.tolist()],
            n_results=n_results,
            include=["documents", "metadatas", "distances"],
        )

        ids = (results.get("ids") or [[]])[0]
        documents = (results.get("documents") or [[]])[0]
        metadatas = (results.get("metadatas") or [[]])[0]
        distances = (results.get("distances") or [[]])[0]

        retrieved_chunks = []
        for index in range(len(ids)):
            distance = float(distances[index])
            if max_distance is not None and distance > max_distance:
                continue

            similarity = round(max(0.0, 1.0 - distance), 4)
            metadata = metadatas[index] or {}
            retrieved_chunks.append({
                "rank": len(retrieved_chunks) + 1,
                "chunk_id": ids[index],
                "text": documents[index],
                "metadata": metadata,
                "distance": distance,
                "similarity": similarity,
                "is_relevant": distance <= self.relevance_threshold,
            })
            if len(retrieved_chunks) >= top_k:
                break

        return retrieved_chunks

    def retrieve_validated(self, query, top_k=5, threshold=None):
        """
        Retrieve candidates and enforce relevance validation against the calibrated threshold.
        Returns a structured validation payload for downstream RAG generation.
        """
        active_threshold = self.relevance_threshold if threshold is None else float(threshold)
        candidates = self.retrieve(query, top_k=top_k)

        relevant_chunks = [
            chunk for chunk in candidates if chunk["distance"] <= active_threshold
        ]
        best_distance = candidates[0]["distance"] if candidates else None

        return {
            "query": query.strip(),
            "has_relevant_evidence": len(relevant_chunks) > 0,
            "relevant_chunks": relevant_chunks,
            "all_candidates": candidates,
            "best_distance": best_distance,
            "threshold": active_threshold,
        }
