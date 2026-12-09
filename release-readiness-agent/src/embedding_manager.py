
from sentence_transformers import SentenceTransformer


class EmbeddingManager:

    def __init__(self, model_name="sentence-transformers/all-MiniLM-L6-v2"):

        print("Loading embedding model...")

        self.model = SentenceTransformer(
            model_name,
            device="cpu"
        )

        print("Embedding model loaded successfully!")

    def generate_embeddings(self, texts, show_progress_bar=False):

        if not texts:
            return []

        embeddings = self.model.encode(
            texts,
            convert_to_numpy=True,
            normalize_embeddings=True,
            show_progress_bar=show_progress_bar
        )

        return embeddings

    def generate_query_embedding(self, query):

        if not isinstance(query, str) or not query.strip():
            raise ValueError("Query cannot be empty")

        embedding = self.model.encode(
            query,
            convert_to_numpy=True,
            normalize_embeddings=True
        )

        return embedding
