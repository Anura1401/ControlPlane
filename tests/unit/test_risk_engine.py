import pytest

from app.engine.risk_engine import RiskEngine, FEATURE_ORDER


def test_missing_risk_model_fails_clearly(tmp_path):
    with pytest.raises(FileNotFoundError, match="Risk model artifact not found"):
        RiskEngine(model_path=str(tmp_path / "missing.joblib"))


def test_risk_model_feature_dimension_is_validated(tmp_path):
    import joblib
    from sklearn.dummy import DummyClassifier
    import numpy as np

    model = DummyClassifier(strategy="prior")
    model.fit(np.zeros((4, len(FEATURE_ORDER) - 1)), [0, 0, 1, 1])
    path = tmp_path / "wrong-dimension.joblib"
    joblib.dump(model, path)

    with pytest.raises(ValueError, match="expects"):
        RiskEngine(model_path=str(path))
