import chromadb

from src.document_loader import (
    POLICY_EXTENSIONS,
    compute_file_hash,
    load_document,
    scan_policy_directory,
)
from src.text_chunker import create_chunks


class VectorStore:

    def __init__(self, database_path="./chroma_db", collection_name="release_policies"):
        self.database_path = str(database_path)
        self.collection_name = collection_name
        self.client = chromadb.PersistentClient(path=self.database_path)
        self.collection = self.client.get_or_create_collection(
            name=self.collection_name,
            metadata={"hnsw:space": "cosine"},
        )

    def get_source_records(self, source):
        """Return existing ids and metadatas stored for a given source document."""
        return self.collection.get(
            where={"source": source},
            include=["metadatas"],
        )

    def needs_indexing(self, source, file_hash, expected_chunk_count=None, force=False):
        """Return True if a source document is missing, outdated, or forced to re-index."""
        if force:
            return True

        existing = self.get_source_records(source)
        existing_ids = existing.get("ids") or []
        if not existing_ids:
            return True

        if not file_hash:
            return True

        metadatas = existing.get("metadatas") or []
        stored_hashes = {meta.get("file_hash", "") for meta in metadatas if meta}
        if stored_hashes != {file_hash}:
            return True

        if expected_chunk_count is not None and len(existing_ids) != expected_chunk_count:
            return True

        return False

    def delete_source(self, source):
        """Delete all stored chunks belonging to a source document."""
        existing = self.get_source_records(source)
        existing_ids = existing.get("ids") or []
        if existing_ids:
            self.collection.delete(where={"source": source})
        return len(existing_ids)

    def add_documents(self, chunks, embeddings, force=False):
        """
        Store document chunks and embeddings in ChromaDB.
        Prevents duplicate indexing of unchanged documents and deletes obsolete
        chunks before indexing updated documents.
        """
        if len(chunks) != len(embeddings):
            raise ValueError("Number of chunks and embeddings must match")

        if not chunks:
            return {"indexed": [], "skipped": []}

        grouped = {}
        for chunk, embedding in zip(chunks, embeddings):
            source = str(chunk.get("source", "unknown"))
            grouped.setdefault(source, []).append((chunk, embedding))

        indexed_sources = []
        skipped_sources = []

        for source, items in grouped.items():
            source_chunks = [item[0] for item in items]
            source_embeddings = [item[1] for item in items]
            file_hash = str(source_chunks[0].get("file_hash") or "")

            if not self.needs_indexing(
                source=source,
                file_hash=file_hash,
                expected_chunk_count=len(source_chunks),
                force=force,
            ):
                skipped_sources.append(source)
                continue

            # Remove all prior chunks for this source so obsolete chunks never linger
            self.delete_source(source)

            ids = [str(chunk["chunk_id"]) for chunk in source_chunks]
            documents = [str(chunk["text"]) for chunk in source_chunks]
            metadatas = [
                {
                    "source": str(chunk.get("source", "unknown")),
                    "page": int(chunk["page"]) if chunk.get("page") is not None else 0,
                    "chunk_id": str(chunk["chunk_id"]),
                    "section_heading": str(chunk.get("section_heading") or "Document Overview"),
                    "document_version": str(chunk.get("document_version") or "Unknown"),
                    "file_hash": str(chunk.get("file_hash") or ""),
                }
                for chunk in source_chunks
            ]

            embedding_vectors = [
                emb.tolist() if hasattr(emb, "tolist") else list(emb)
                for emb in source_embeddings
            ]

            self.collection.upsert(
                ids=ids,
                documents=documents,
                metadatas=metadatas,
                embeddings=embedding_vectors,
            )
            indexed_sources.append(source)

        return {"indexed": indexed_sources, "skipped": skipped_sources}

    def list_indexed_documents(self):
        """Return a summary list of all indexed policy documents."""
        total = self.collection.count()
        if total == 0:
            return []

        records = self.collection.get(include=["metadatas"])
        metadatas = records.get("metadatas") or []

        summary = {}
        for meta in metadatas:
            if not meta:
                continue
            source = meta.get("source", "unknown")
            entry = summary.setdefault(
                source,
                {
                    "source": source,
                    "document_version": meta.get("document_version", "Unknown"),
                    "file_hash": meta.get("file_hash", ""),
                    "chunks": 0,
                    "pages": set(),
                },
            )
            entry["chunks"] += 1
            page = meta.get("page")
            if isinstance(page, int) and page > 0:
                entry["pages"].add(page)

        result = []
        for entry in sorted(summary.values(), key=lambda item: item["source"].lower()):
            result.append({
                "source": entry["source"],
                "document_version": entry["document_version"],
                "file_hash": entry["file_hash"],
                "chunks": entry["chunks"],
                "page_count": len(entry["pages"]),
            })
        return result

    def remove_missing_sources(self, active_sources):
        """Remove chunks whose source file no longer exists in active_sources."""
        active_set = set(active_sources)
        removed = []
        for doc in self.list_indexed_documents():
            if doc["source"] not in active_set:
                self.delete_source(doc["source"])
                removed.append(doc["source"])
        return removed

    def get_collection_count(self):
        return self.collection.count()

    def close(self):
        """Release underlying ChromaDB resources when closing temporary stores."""
        system = getattr(self.client, "_system", None)
        if system is not None and hasattr(system, "stop"):
            try:
                system.stop()
            except Exception:
                pass


def sync_policy_directory(
    directory_path="data/policies",
    embedding_manager=None,
    vector_store=None,
    force=False,
    chunk_size=800,
    overlap=120,
    supported_extensions=POLICY_EXTENSIONS,
):
    """
    Synchronize all supported policy documents in directory_path with ChromaDB.
    Skips unchanged files, replaces updated files without retaining obsolete chunks,
    removes chunks for deleted files, and reports unsupported files.
    """
    if embedding_manager is None:
        raise ValueError("embedding_manager is required")
    if vector_store is None:
        raise ValueError("vector_store is required")

    supported_files, unsupported_files = scan_policy_directory(
        directory_path=directory_path,
        supported_extensions=supported_extensions,
    )

    indexed = []
    skipped = []

    for file_path in supported_files:
        file_hash = compute_file_hash(file_path)
        if not vector_store.needs_indexing(file_path.name, file_hash, force=force):
            skipped.append(file_path.name)
            continue

        documents = load_document(file_path)
        chunks = create_chunks(documents, chunk_size=chunk_size, overlap=overlap)
        if not chunks:
            vector_store.delete_source(file_path.name)
            skipped.append(file_path.name)
            continue

        embeddings = embedding_manager.generate_embeddings(
            [chunk["text"] for chunk in chunks]
        )
        result = vector_store.add_documents(chunks, embeddings, force=True)
        indexed.extend(result["indexed"])

    removed = vector_store.remove_missing_sources(
        [file_path.name for file_path in supported_files]
    )

    unsupported = [
        {
            "file": path.name,
            "reason": f"Unsupported document format: {path.suffix or '(none)'}",
        }
        for path in unsupported_files
    ]

    return {
        "indexed": indexed,
        "skipped": skipped,
        "removed": removed,
        "unsupported": unsupported,
        "total_chunks": vector_store.get_collection_count(),
    }
