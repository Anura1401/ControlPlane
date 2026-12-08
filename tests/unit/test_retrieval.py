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
