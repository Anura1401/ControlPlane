import json
import re
from pathlib import Path

import numpy as np

from app.retrieval.embedder import Embedder
from app.config import FAISS_INDEX_DIR

try:
    import faiss
    FAISS_AVAILABLE = True
except ImportError:
    FAISS_AVAILABLE = False
    print("Warning: faiss-cpu is not installed. Falling back to NumPy-based vector search.")


# Terms that add little value to lexical matching. In particular, generic
# placeholders such as "Company X" and response grammar should not outweigh
# the actual subject term (for example, "revenue") in a short factual claim.
_LEXICAL_STOP_WORDS = {
    "a", "an", "and", "are", "as", "at", "be", "been", "being", "by",
    "company", "for", "from", "had", "has", "have", "in", "into", "is",
    "it", "of", "on", "or", "that", "the", "their", "this", "to", "was",
    "were", "with",
}


def _lexical_terms(text: str) -> set:
    """Return content-bearing terms for the explicitly non-semantic fallback."""
    tokens = re.findall(r"\\b\\w{3,}\\b", text.lower())
    return {
        token for token in tokens
        if token not in _LEXICAL_STOP_WORDS and not any(char.isdigit() for char in token)
    }


class FAISSIndexManager:
    """
    Per-application vector index and metadata manifest.

    Each application gets its own directory so building/replacing one tenant's
    corpus cannot overwrite another tenant's index.
    """

    def __init__(self, index_dir: Path = FAISS_INDEX_DIR):
        self.base_dir = Path(index_dir)
        self.embedder = Embedder()
        self.index = None
        self.numpy_embeddings = None
        self.manifest = {}
        self.app_id = None
        self.index_metadata = {}
        self.index_dir = self.base_dir
        self.index_path = self.index_dir / "index.faiss"
        self.manifest_path = self.index_dir / "manifest.json"

    def _activate_app(self, app_id: str) -> None:
        safe_app_id = re.sub(r"[^a-zA-Z0-9_.-]", "_", app_id or "default")
        if self.app_id == safe_app_id:
            return
        self.app_id = safe_app_id
        self.index_dir = self.base_dir / safe_app_id
        self.index_path = self.index_dir / "index.faiss"
        self.manifest_path = self.index_dir / "manifest.json"
        self.index = None
        self.numpy_embeddings = None
        self.manifest = {}
        self.index_metadata = {}

    def build_and_save(self, documents: list, app_id: str = "default"):
        self._activate_app(app_id)
        self.index_dir.mkdir(exist_ok=True, parents=True)
        chunks = []
        chunk_metadata = []

        for doc in documents:
            doc_id = doc.get("document_id", "unknown_doc")
            text = doc.get("text", "")
            meta = doc.get("metadata", {})
            for idx, sentence in enumerate(re_split_sentences(text)):
                sentence = sentence.strip()
                if len(sentence) < 10:
                    continue
                chunks.append(sentence)
                chunk_metadata.append({
                    "document_id": doc_id,
                    "chunk_id": f"chunk_{idx}",
                    "text": sentence,
                    "metadata": meta,
                    "app_id": self.app_id,
                })

        if not chunks:
            raise ValueError(f"No indexable text chunks supplied for application '{self.app_id}'.")

        vectors = self.embedder.embed_documents(chunks)
        if vectors.ndim != 2 or len(vectors) != len(chunk_metadata):
            raise ValueError("Embedding output shape does not match indexed text chunks.")

        self.manifest = {str(i): item for i, item in enumerate(chunk_metadata)}
        self.index_metadata = {
            "embedding_model_id": self.embedder.model_id,
            "embedding_mode": self.embedder.mode,
            "vector_dimension": int(vectors.shape[1]),
            "normalized": True,
            "app_id": self.app_id,
        }
        manifest_payload = {
            "index_metadata": self.index_metadata,
            "chunks": self.manifest,
        }
        with open(self.manifest_path, "w", encoding="utf-8") as manifest_file:
            json.dump(manifest_payload, manifest_file, indent=2)

        if FAISS_AVAILABLE:
            self.index = faiss.IndexFlatIP(vectors.shape[1])
            self.index.add(vectors)
            faiss.write_index(self.index, str(self.index_path))
            self.numpy_embeddings = None
        else:
            self.numpy_embeddings = vectors
            np.save(str(self.index_path) + ".npy", vectors)

        print(f"Indexed {len(chunks)} chunks for application '{self.app_id}'.")

    def load(self, app_id: str = "default") -> bool:
        self._activate_app(app_id)
        if not self.manifest_path.exists():
            return False
        with open(self.manifest_path, "r", encoding="utf-8") as manifest_file:
            manifest_payload = json.load(manifest_file)
        # Legacy manifests have no embedding provenance and cannot be trusted
        # for semantic similarity; require a fresh rebuild.
        if "chunks" not in manifest_payload or "index_metadata" not in manifest_payload:
            self.manifest = {}
            raise ValueError(
                f"Index for '{self.app_id}' has no embedding provenance. Rebuild it."
            )
        self.index_metadata = manifest_payload["index_metadata"]
        if self.index_metadata.get("embedding_model_id") != self.embedder.model_id:
            self.manifest = {}
            raise ValueError(
                f"Index embedding model ({self.index_metadata.get('embedding_model_id')}) "
                f"does not match runtime embedding model ({self.embedder.model_id}). "
                "Rebuild the index with the current model."
            )
        if self.index_metadata.get("embedding_mode") != self.embedder.mode:
            self.manifest = {}
            raise ValueError("Index embedding mode does not match runtime mode. Rebuild the index.")
        self.manifest = manifest_payload["chunks"]

        if FAISS_AVAILABLE and self.index_path.exists():
            self.index = faiss.read_index(str(self.index_path))
            return True
        numpy_path = Path(str(self.index_path) + ".npy")
        if numpy_path.exists():
            self.numpy_embeddings = np.load(numpy_path)
            return True
        self.manifest = {}
        return False

    def search(self, query: str, k: int = 3, app_id: str = "default") -> list:
        self._activate_app(app_id)
        if not self.manifest and not self.load(app_id):
            return []

        if self.embedder.mode != "semantic":
            query_tokens = _lexical_terms(query)
            results = []
            for meta in self.manifest.values():
                doc_tokens = _lexical_terms(meta["text"])
                overlap = query_tokens.intersection(doc_tokens)
                # This is query-term coverage, not a semantic similarity
                # probability. It is used only by the explicitly marked
                # lexical fallback and compared with its configured threshold.
                score = (
                    0.1 + (0.8 * len(overlap) / len(query_tokens))
                    if query_tokens else 0.1
                )
                results.append({
                    "document_id": meta["document_id"],
                    "chunk_id": meta["chunk_id"],
                    "text": meta["text"],
                    "similarity": float(score),
                })
            results.sort(key=lambda item: item["similarity"], reverse=True)
            return results[:k]

        query_vector = self.embedder.embed_query(query).reshape(1, -1)
        if FAISS_AVAILABLE and self.index is not None:
            similarities, indices = self.index.search(query_vector, k)
            matches = []
            for similarity, index in zip(similarities[0], indices[0]):
                if index == -1 or str(index) not in self.manifest:
                    continue
                meta = self.manifest[str(index)]
                matches.append({
                    "document_id": meta["document_id"],
                    "chunk_id": meta["chunk_id"],
                    "text": meta["text"],
                    "similarity": float(similarity),
                })
            return matches

        if self.numpy_embeddings is not None:
            similarities = np.dot(self.numpy_embeddings, query_vector.T).flatten()
            top_indices = np.argsort(similarities)[::-1][:k]
            return [{
                "document_id": self.manifest[str(index)]["document_id"],
                "chunk_id": self.manifest[str(index)]["chunk_id"],
                "text": self.manifest[str(index)]["text"],
                "similarity": float(similarities[index]),
            } for index in top_indices]
        return []


def re_split_sentences(text: str) -> list:
    sentence_end = re.compile(r"(?<!\\w\\.\\w.)(?<![A-Z][a-z]\\.)(?<=[.!?])\\s+")
    return [sentence for sentence in sentence_end.split(text) if sentence.strip()]
