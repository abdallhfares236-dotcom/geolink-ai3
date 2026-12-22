from sqlalchemy import create_engine, text

from model_knowledge_store import ModelKnowledgeStore


def _store():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as connection:
        connection.execute(text("""
            CREATE TABLE geolink_model_studies (
                study_id VARCHAR(64) PRIMARY KEY,
                model_name VARCHAR(160) NOT NULL,
                family_id VARCHAR(64) NOT NULL,
                license_status VARCHAR(32) NOT NULL,
                study_json TEXT NOT NULL,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """))
        connection.execute(text("""
            CREATE INDEX idx_geolink_model_studies_family
            ON geolink_model_studies(family_id, created_at DESC)
        """))
    return engine, ModelKnowledgeStore(engine)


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
    engine, store = _store()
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
    # Apply the test schema first so this test isolates source validation rather than
    # accidentally passing because persistence is unavailable.
    engine, store = _store()
    study = _study()
    study["source_urls"] = ["http://invalid.example"]
    import pytest
    with pytest.raises(ValueError, match="HTTPS"):
        store.record_study(study)
    assert store.list_studies() == []
    engine.dispose()


def test_model_knowledge_store_does_not_create_schema_implicitly():
    import pytest
    engine = create_engine("sqlite+pysqlite:///:memory:")
    store = ModelKnowledgeStore(engine)
    assert store.schema_ready is False
    with pytest.raises(RuntimeError, match="apply migrations") as error:
        store.list_studies()
    assert getattr(error.value, "retryable", False) is True
    engine.dispose()
