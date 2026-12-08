import pytest


@pytest.fixture(autouse=True)
def force_mock_embeddings(monkeypatch):
    # Isolate tests from cached model state and the developer's .env settings.
    import app.retrieval.embedder as embedder_module
    monkeypatch.setattr(embedder_module, "MOCK_ML", True)
    monkeypatch.setattr(embedder_module, "_model", "MOCK")


from app.retrieval.indexer import FAISSIndexManager


def test_indexes_are_isolated_by_application(tmp_path, monkeypatch):
    import app.retrieval.indexer as indexer_module
    import app.config as config_module

    monkeypatch.setattr(indexer_module, "FAISS_AVAILABLE", False)
    monkeypatch.setattr(config_module, "MOCK_ML", True)
    manager = FAISSIndexManager(index_dir=tmp_path)

    manager.build_and_save(
        [{"document_id": "finance", "text": "Company X revenue was ten billion dollars in 2025."}],
        app_id="finance_support",
    )
    manager.build_and_save(
        [{"document_id": "hr", "text": "Employee headcount was twelve thousand people in 2025."}],
        app_id="hr_support",
    )

    finance_results = manager.search("Company X revenue ten billion", app_id="finance_support")
    hr_results = manager.search("Employee headcount twelve thousand", app_id="hr_support")

    assert finance_results
    assert hr_results
    assert all(item["document_id"] == "finance" for item in finance_results)
    assert all(item["document_id"] == "hr" for item in hr_results)



def test_index_persists_embedding_provenance_and_reloads(tmp_path, monkeypatch):
    import json
    import app.retrieval.indexer as indexer_module
    import app.config as config_module

    monkeypatch.setattr(indexer_module, "FAISS_AVAILABLE", False)
    monkeypatch.setattr(config_module, "MOCK_ML", True)
    docs = [{"document_id": "doc", "text": "Company revenue was ten billion dollars in 2025."}]

    manager = FAISSIndexManager(index_dir=tmp_path)
    manager.build_and_save(docs, app_id="finance")
    manifest = json.loads((tmp_path / "finance" / "manifest.json").read_text())
    assert manifest["index_metadata"]["embedding_mode"] == "mock"
    assert manifest["index_metadata"]["embedding_model_id"] == "mock"

    reloaded = FAISSIndexManager(index_dir=tmp_path)
    assert reloaded.load("finance") is True
    assert reloaded.search("Company revenue ten billion", app_id="finance")


def test_index_rejects_embedding_model_mismatch(tmp_path, monkeypatch):
    import json
    import pytest
    import app.retrieval.indexer as indexer_module
    import app.config as config_module

    monkeypatch.setattr(indexer_module, "FAISS_AVAILABLE", False)
    monkeypatch.setattr(config_module, "MOCK_ML", True)
    manager = FAISSIndexManager(index_dir=tmp_path)
    manager.build_and_save(
        [{"document_id": "doc", "text": "Company revenue was ten billion dollars in 2025."}],
        app_id="finance",
    )

    manifest_path = tmp_path / "finance" / "manifest.json"
    payload = json.loads(manifest_path.read_text())
    payload["index_metadata"]["embedding_model_id"] = "some-other-model"
    manifest_path.write_text(json.dumps(payload))

    reloaded = FAISSIndexManager(index_dir=tmp_path)
    with pytest.raises(ValueError, match="does not match runtime"):
        reloaded.load("finance")


def test_legacy_index_without_provenance_is_rejected(tmp_path, monkeypatch):
    import json
    import pytest
    import app.retrieval.indexer as indexer_module
    import app.config as config_module

    monkeypatch.setattr(indexer_module, "FAISS_AVAILABLE", False)
    monkeypatch.setattr(config_module, "MOCK_ML", True)
    app_dir = tmp_path / "finance"
    app_dir.mkdir()
    (app_dir / "manifest.json").write_text(json.dumps({
        "0": {"document_id": "doc", "chunk_id": "chunk_0", "text": "Some old text"}
    }))
    import numpy as np
    np.save(str(app_dir / "index.faiss") + ".npy", np.zeros((1, 768), dtype=np.float32))

    manager = FAISSIndexManager(index_dir=tmp_path)
    with pytest.raises(ValueError, match="no embedding provenance"):
        manager.load("finance")



def test_lexical_fallback_retrieves_financial_evidence_despite_claim_number(tmp_path, monkeypatch):
    import app.retrieval.indexer as indexer_module

    monkeypatch.setattr(indexer_module, "FAISS_AVAILABLE", False)
    manager = FAISSIndexManager(index_dir=tmp_path)
    manager.build_and_save(
        [{
            "document_id": "revenue_record",
            "text": "Quarterly revenue for the fiscal year was $10B.",
        }],
        app_id="finance_support",
    )

    from app.retrieval.retriever import Retriever

    results = Retriever(manager).retrieve(
        "Company X revenue was $15B.",
        threshold=0.65,
        app_id="finance_support",
    )

    assert results
    assert results[0].document_id == "revenue_record"
    assert results[0].similarity >= 0.65
