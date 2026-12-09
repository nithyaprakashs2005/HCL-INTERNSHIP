import argparse
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.embedding_manager import EmbeddingManager
from src.vector_store import VectorStore, sync_policy_directory


def main():
    parser = argparse.ArgumentParser(
        description="Index policy PDF documents from data/policies/ into ChromaDB."
    )
    parser.add_argument(
        "--policies-dir",
        default="data/policies",
        help="Directory containing policy PDF files.",
    )
    parser.add_argument(
        "--db-path",
        default="./chroma_db",
        help="ChromaDB persistence directory.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force re-indexing of all policy documents even if unchanged.",
    )
    args = parser.parse_args()

    embedding_manager = EmbeddingManager()
    vector_store = VectorStore(database_path=args.db_path)

    summary = sync_policy_directory(
        directory_path=args.policies_dir,
        embedding_manager=embedding_manager,
        vector_store=vector_store,
        force=args.force,
    )

    print("Sync complete:")
    print(f"  Indexed: {summary['indexed']}")
    print(f"  Skipped (unchanged): {summary['skipped']}")
    print(f"  Removed (missing): {summary['removed']}")
    if summary["unsupported"]:
        print(f"  Unsupported skipped: {summary['unsupported']}")
    print(f"  Total chunks in ChromaDB: {summary['total_chunks']}")


if __name__ == "__main__":
    main()
