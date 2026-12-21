from sqlalchemy import create_engine

from model_knowledge_store import ModelKnowledgeStore


def _study():
    return {
        "model_name": "Example public model",
        "family_id": "decoder_transformer",
        "source_urls": ["https://example.org/paper", "https://example.org/model-card"],
        "license_status": "open_restrictive",
        "capabilities_claimed": ["tool calling"],
        "benchmark_protocol": {"dataset": "held-out tool tasks", "metrics": ["exact_match"]},
        "limitations": ["small evaluation set"],
    }


def test_model_knowledge_store_persists_and_deduplicates_validated_studies():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    store = ModelKnowledgeStore(engine)
    first = store.record_study(_study())
    second = store.record_study(_study())
    assert first["stored"] is True
    assert second["stored"] is False
    assert first["study_id"] == second["study_id"]
    rows = store.list_studies(family_id="decoder_transformer")
    assert len(rows) == 1
    assert rows[0]["study"]["claims_verified"] is False
    assert rows[0]["study"]["requires_human_review"] is True
    engine.dispose()


def test_model_knowledge_store_rejects_unverifiable_studies():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    store = ModelKnowledgeStore(engine)
    study = _study()
    study["source_urls"] = ["http://invalid.example"]
    import pytest
    with pytest.raises(ValueError):
        store.record_study(study)
    assert store.list_studies() == []
    engine.dispose()
