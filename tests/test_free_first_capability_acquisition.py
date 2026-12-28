from free_first_capability_acquisition import (
    AccessModel, BenchmarkResult, CapabilityCandidate, PromotionStatus,
    assess_candidate, build_acquisition_plan, evaluate_substitution,
)


def candidate(**overrides):
    values = dict(candidate_id="local-model-v1", capability="text-generation",
                  name="Local model", access_model=AccessModel.OPEN_SOURCE,
                  source_url="https://example.org/model", license_id="Apache-2.0",
                  license_url="https://example.org/license", self_hostable=True,
                  security_review_passed=True)
    values.update(overrides)
    return CapabilityCandidate(**values)


def benchmark(**overrides):
    values = dict(candidate_id="local-model-v1", protocol_id="quality-v1",
                  dataset_version="dataset-2026-01", quality_score=0.91,
                  baseline_quality_score=0.90, latency_ms=120.0,
                  baseline_latency_ms=150.0, reproducible=True,
                  security_passed=True, tests_passed=True, sample_count=100)
    values.update(overrides)
    return BenchmarkResult(**values)


def test_open_source_is_not_assumed_free_without_license():
    result = assess_candidate(candidate(license_id=None, license_url=None))
    assert result["status"] == "rejected"
    assert result["zero_cost_claim"] is False


def test_free_tier_is_quota_limited_not_open_source():
    result = assess_candidate(candidate(
        access_model=AccessModel.FREE_TIER, license_id=None, license_url=None,
        terms_url="https://example.org/terms", self_hostable=False,
        quota_description="100 requests/month"))
    assert result["status"] == "hosted_free_tier_quota_limited"
    assert result["zero_cost_claim"] is False


def test_trial_requires_expiry_and_is_not_durable():
    trial = candidate(access_model=AccessModel.TRIAL, license_id=None,
                      license_url=None, terms_url="https://example.org/terms")
    assert assess_candidate(trial)["status"] == "rejected"
    trial = candidate(access_model=AccessModel.TRIAL, license_id=None,
                      license_url=None, terms_url="https://example.org/terms",
                      expiry="2027-01-31")
    result = evaluate_substitution(trial, benchmark())
    assert result["status"] == PromotionStatus.REJECTED.value
    assert "trial_is_not_a_durable_substitute" in result["reasons"]


def test_substitution_requires_reproducible_benchmarks_security_and_tests():
    result = evaluate_substitution(candidate(), benchmark(reproducible=False))
    assert result["status"] == PromotionStatus.NEEDS_EVIDENCE.value
    assert result["activation_permitted"] is False
    failed = evaluate_substitution(candidate(), benchmark(tests_passed=False))
    assert failed["status"] == PromotionStatus.REJECTED.value


def test_quality_regression_blocks_substitution():
    result = evaluate_substitution(candidate(), benchmark(quality_score=0.70))
    assert result["status"] == PromotionStatus.REJECTED.value
    assert "quality_below_accepted_tolerance" in result["reasons"]


def test_successful_candidate_only_becomes_eligible_for_human_review():
    result = evaluate_substitution(candidate(), benchmark())
    assert result["status"] == PromotionStatus.NEEDS_REVIEW.value
    assert result["activation_permitted"] is False


def test_unknown_access_model_is_never_claimed_free():
    result = assess_candidate(candidate(access_model=AccessModel.UNKNOWN,
                                        license_id=None, license_url=None))
    assert result["status"] == "rejected"


def test_acquisition_plan_prefers_owned_open_source_and_never_auto_activates():
    open_item = candidate()
    hosted = candidate(candidate_id="hosted-v1", name="Hosted",
                       access_model=AccessModel.FREE_TIER, license_id=None,
                       license_url=None, terms_url="https://example.org/terms",
                       self_hostable=False)
    plan = build_acquisition_plan("text-generation", [hosted, open_item])
    assert plan["candidates"][0]["candidate_id"] == "local-model-v1"
    assert plan["automatic_activation"] is False



def test_latency_regression_blocks_substitution():
    slow = benchmark(latency_ms=300.0, baseline_latency_ms=100.0)
    result = evaluate_substitution(candidate(), slow)
    assert result["status"] == PromotionStatus.REJECTED.value
    assert "latency_regression_exceeds_tolerance" in result["reasons"]



def test_self_hosted_open_source_is_not_claimed_zero_operating_cost():
    result = assess_candidate(candidate())
    assert result["provider_license_fee_free"] is True
    assert result["operating_costs_still_apply"] is True
    assert result["zero_cost_claim"] is False
