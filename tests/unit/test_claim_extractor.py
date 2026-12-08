from app.verification.claim_extractor import ClaimExtractor


def test_financial_claim_is_classified_as_financial():
    claims = ClaimExtractor().extract("Company X revenue was $10B in 2025.")
    assert len(claims) == 1
    assert claims[0]["claim_type"] == "financial_claim"


def test_recommendation_is_not_misclassified_as_financial():
    claims = ClaimExtractor().extract("The company should improve its reporting process.")
    assert len(claims) == 1
    assert claims[0]["claim_type"] == "recommendation"
