import numpy as np
from app.config import MOCK_ML, EMBEDDING_MODEL_ID, DEVICE

_model = None


def get_model():
    global _model
    if _model is None:
        if MOCK_ML:
            _model = "MOCK"
        else:
            try:
                from sentence_transformers import SentenceTransformer
                _model = SentenceTransformer(EMBEDDING_MODEL_ID, device=DEVICE)
            except Exception as exc:
                print(
                    f"Warning: Failed to load embedding model {EMBEDDING_MODEL_ID}. "
                    f"Semantic retrieval is unavailable: {exc}"
                )
                _model = "MOCK_FALLBACK"
    return _model


class Embedder:
    """Sentence embedding wrapper with explicit semantic/mock readiness."""

    def __init__(self):
        pass

    @property
    def mode(self):
        model = get_model()
        if model == "MOCK":
            return "mock"
        if model == "MOCK_FALLBACK":
            return "fallback"
        return "semantic"

    @property
    def model_id(self):
        return EMBEDDING_MODEL_ID if self.mode == "semantic" else self.mode

    def embed_query(self, text: str) -> np.ndarray:
        return self.embed_documents([text])[0]

    def embed_documents(self, texts: list) -> np.ndarray:
        model = get_model()
        if model in ("MOCK", "MOCK_FALLBACK"):
            # Stable pseudo-vectors are only a local test fixture. They are not
            # semantic embeddings and must never be used for semantic retrieval.
            embeddings = []
            for text in texts:
                seed = sum(ord(char) for char in text) % (2**32)
                rng = np.random.default_rng(seed)
                vector = rng.normal(size=768)
                norm = np.linalg.norm(vector)
                if norm > 0:
                    vector = vector / norm
                embeddings.append(vector)
            return np.asarray(embeddings, dtype=np.float32)

        embeddings = model.encode(
            texts, convert_to_numpy=True, normalize_embeddings=True
        )
        return np.asarray(embeddings, dtype=np.float32)
