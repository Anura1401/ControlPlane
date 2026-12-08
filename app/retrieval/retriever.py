from typing import List, Optional

from app.retrieval.indexer import FAISSIndexManager
from app.schemas import EvidenceChunk


class Retriever:
    """Application-scoped semantic retrieval with a similarity threshold."""

    def __init__(self, index_manager: Optional[FAISSIndexManager] = None):
        self.index_manager = index_manager or FAISSIndexManager()

    def retrieve(
        self,
        query: str,
        threshold: float = 0.65,
        k: int = 3,
        app_id: str = "default",
    ) -> List[EvidenceChunk]:
        raw_matches = self.index_manager.search(query, k=k, app_id=app_id)
        return [
            EvidenceChunk(
                document_id=match["document_id"],
                chunk_id=match["chunk_id"],
                text=match["text"],
                similarity=float(match["similarity"]),
            )
            for match in raw_matches
            if float(match["similarity"]) >= threshold
        ]
