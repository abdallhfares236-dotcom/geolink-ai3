from skill_effectiveness_review_summary import render_review_summary


def test_review_summary_includes_bound_evaluation_metrics_and_escapes_cells():
    rendered = render_review_summary({
        "requests": [{
            "request_id": "req|1",
            "evaluation_id": "eval-1",
            "benchmark_id": "bench",
            "candidate_revision": "rev`x",
            "candidate_win_rate": 0.75,
            "mean_score_delta": 0.125,
            "verification_status": "verified",
            "expires_at": 123,
        }]
    })
    assert "eval-1" in rendered
    assert "75.0%" in rendered
    assert "+0.1250" in rendered
    assert r"req\\|1" in rendered
    assert r"rev\\`x" in rendered


def test_review_summary_handles_empty_inbox_and_decision_without_activation():
    assert "No pending skill effectiveness reviews." in render_review_summary({"requests": []})
    decision = render_review_summary({"status": "approved"})
    assert "Skill activation: not performed." in decision
    assert "Worker permissions changed: not performed." in decision


def test_review_summary_rejects_non_finite_metrics_for_display():
    rendered = render_review_summary({
        "requests": [{"candidate_win_rate": float("nan"), "mean_score_delta": float("inf")}]
    })
    assert rendered.count("—") >= 2
