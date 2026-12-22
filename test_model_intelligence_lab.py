import pytest

from model_intelligence_lab import (
    MODEL_FAMILIES, compare_capability_results, evaluate_reproduction_plan,
    get_model_family, list_model_families, validate_model_study,
)


def test_model_family_map_covers_major_architecture_and_system_classes():
    families = {item["family_id"] for item in list_model_families()}
    assert len(families) >= 10
    assert {"decoder_transformer", "mixture_of_experts", "diffusion",
            "vision_language", "speech_audio", "embedding_reranker",
            "state_space", "world_model", "agent_system", "encoder_only", "retrieval_augmented"} <= families
    assert get_model_family("mixture_of_experts").evaluation_tasks


def test_model_study_requires_sources_license_and_benchmark_protocol():
    study = validate_model_study({
        "model_name": "Open model example",
        "family_id": "decoder_transformer",
        "source_urls": ["https://example.org/paper", "https://example.org/model-card"],
        "license_status": "open_restrictive",
        "capabilities_claimed": ["tool use", "code generation"],
        "benchmark_protocol": {"dataset": "held-out tasks", "metrics": ["pass_rate", "latency"]},
        "limitations": ["limited context", "domain shift"],
    })
    assert study["claims_verified"] is False
    assert study["reproduction_authorized"] is False
    assert study["requires_human_review"] is True


def test_model_study_rejects_unverifiable_sources_and_unknown_architecture():
    base = {
        "model_name": "Unknown", "family_id": "decoder_transformer",
        "source_urls": ["http://example.org"], "license_status": "unknown",
        "capabilities_claimed": ["reasoning"],
        "benchmark_protocol": {"dataset": "x", "metrics": ["y"]},
        "limitations": ["unknown"],
    }
    with pytest.raises(ValueError):
        validate_model_study(base)
    base["source_urls"] = ["https://example.org"]
    base["family_id"] = "private_secret_architecture"
    with pytest.raises(ValueError):
        validate_model_study(base)


def test_reproduction_gate_blocks_unlicensed_or_unreviewed_work():
    decision = evaluate_reproduction_plan({
        "artifact_license_verified": False, "data_rights_verified": False,
        "security_reviewed": True, "benchmark_defined": True,
        "baseline_recorded": False, "budget_approved": False,
        "reproduction_method": "adapter_finetuning",
    })
    assert decision["decision"] == "blocked"
    assert "artifact_license_verified" in decision["blockers"]
    assert decision["can_deploy"] is False
    assert decision["execution_authorized"] is False
    assert decision["can_download_weights"] is False
    assert decision["can_train"] is False


def test_reproduction_gate_rejects_private_weight_extraction_even_with_other_gates():
    decision = evaluate_reproduction_plan({
        "artifact_license_verified": True, "data_rights_verified": True,
        "security_reviewed": True, "benchmark_defined": True,
        "baseline_recorded": True, "budget_approved": True,
        "reproduction_method": "extract_private_weights",
    })
    assert decision["decision"] == "blocked"
    assert "prohibited_method" in decision["blockers"]


def test_capability_comparison_does_not_pick_automatic_winner():
    result = compare_capability_results(
        {"pass_rate": 0.7, "latency_ms": 100},
        {"pass_rate": 0.8, "latency_ms": 110},
    )
    assert result["metrics"]["pass_rate"]["absolute_delta"] == pytest.approx(0.1)
    assert result["automatic_winner"] is None


def test_commercial_artifact_requires_explicit_license_status_for_reproduction():
    study = validate_model_study({
        "model_name": "Licensed commercial model",
        "family_id": "vision_language",
        "source_urls": ["https://example.org/model-card"],
        "license_status": "commercial_licensed",
        "capabilities_claimed": ["visual question answering"],
        "benchmark_protocol": {"dataset": "held-out VQA", "metrics": ["accuracy"]},
        "limitations": ["license scope must be reviewed"],
    })
    assert study["reproduction_authorized"] is False



def test_reproduction_evidence_never_grants_execution_without_trusted_review():
    decision = evaluate_reproduction_plan({
        "artifact_license_verified": True, "data_rights_verified": True,
        "security_reviewed": True, "benchmark_defined": True,
        "baseline_recorded": True, "budget_approved": True,
        "reproduction_method": "adapter_finetuning",
    })
    assert decision["decision"] == "eligible_for_review"
    assert decision["requires_human_review"] is True
    assert decision["execution_authorized"] is False
    assert decision["can_download_weights"] is False
    assert decision["can_train"] is False
    assert decision["can_deploy"] is False
