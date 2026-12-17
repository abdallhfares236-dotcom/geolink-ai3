import pytest

from evidence_verifier import verify_github_actions_run


REPOSITORY = "abdallhfares236-dotcom/geolink-ai3"
COMMIT = "a" * 40


def valid_run():
    return {
        "id": 12345,
        "status": "completed",
        "conclusion": "success",
        "head_sha": COMMIT,
        "html_url": f"https://github.com/{REPOSITORY}/actions/runs/12345",
        "repository": {"full_name": REPOSITORY},
    }


def test_verifies_successful_run_for_exact_repository_and_commit():
    result = verify_github_actions_run(
        valid_run(), expected_repository=REPOSITORY, expected_commit_sha=COMMIT
    )

    assert result["verified"] is True
    assert result["reason"] == "verified"
    assert result["run_id"] == 12345
    assert result["evidence_url"].endswith("/actions/runs/12345")


@pytest.mark.parametrize(
    ("updates", "reason"),
    [
        ({"status": "in_progress", "conclusion": None}, "run_not_successful"),
        ({"conclusion": "failure"}, "run_not_successful"),
        ({"head_sha": "b" * 40}, "commit_mismatch"),
        ({"repository": {"full_name": "someone/else"}}, "repository_mismatch"),
        ({"html_url": "https://evil.example/forged"}, "invalid_evidence_url"),
        ({"id": True}, "invalid_run_id"),
    ],
)
def test_rejects_untrusted_or_mismatched_run_metadata(updates, reason):
    run = valid_run()
    run.update(updates)

    result = verify_github_actions_run(
        run, expected_repository=REPOSITORY, expected_commit_sha=COMMIT
    )

    assert result["verified"] is False
    assert result["reason"] == reason
    assert result["evidence_url"] is None


def test_rejects_invalid_expected_repository_and_commit():
    with pytest.raises(ValueError):
        verify_github_actions_run(
            valid_run(), expected_repository="not-a-repository",
            expected_commit_sha=COMMIT,
        )
    with pytest.raises(ValueError):
        verify_github_actions_run(
            valid_run(), expected_repository=REPOSITORY,
            expected_commit_sha="short",
        )


def test_rejects_non_object_run():
    with pytest.raises(ValueError):
        verify_github_actions_run(
            [], expected_repository=REPOSITORY, expected_commit_sha=COMMIT
        )
