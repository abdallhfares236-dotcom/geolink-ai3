import json
from urllib.parse import parse_qs, urlparse

from free_first_capability_discovery import (
    CATEGORIES, MAX_RESPONSE_BYTES, _candidate, discover_candidates,
)


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit):
        return self.payload[:limit]


def repo(name, **overrides):
    value = {
        "full_name": name,
        "description": "Candidate repository",
        "license": {"spdx_id": "Apache-2.0"},
        "stargazers_count": 123,
        "pushed_at": "2026-12-01T00:00:00Z",
        "archived": False,
        "fork": False,
        "default_branch": "main",
    }
    value.update(overrides)
    return value


def test_candidate_is_proposal_not_activation():
    item = _candidate("local_inference", repo("owner/runtime"))
    assert item["license_id"] == "Apache-2.0"
    assert item["license_evidence"] == "github_repository_metadata_only"
    assert item["activation_permitted"] is False
    assert item["assessment"] == "proposal_requires_primary_license_and_security_review"


def test_missing_license_is_unknown_not_free():
    item = _candidate("retrieval_memory", repo("owner/vector", license=None))
    assert item["license_id"] == "unknown"


def test_invalid_repository_name_is_discarded():
    assert _candidate("local_inference", repo("https://evil.example/x")) is None
    assert _candidate("local_inference", repo("../secret")) is None


def test_searches_fixed_categories_and_deduplicates_candidates():
    calls = []

    def fake_opener(request, timeout):
        calls.append((request, timeout))
        payload = json.dumps({"items": [
            repo("owner/shared"),
            repo("owner/tool-" + str(len(calls))),
        ]}).encode()
        return FakeResponse(payload)

    result = discover_candidates(opener=fake_opener, max_results=2)
    assert len(calls) == len(CATEGORIES)
    assert result["query_count"] == len(CATEGORIES)
    assert result["candidate_count"] == len(CATEGORIES) + 1
    assert result["activation_permitted"] is False
    assert all(timeout == 12 for _, timeout in calls)
    assert all(urlparse(req.full_url).hostname == "api.github.com" for req, _ in calls)


def test_token_is_only_sent_as_authorization_header():
    captured = []

    def fake_opener(request, timeout):
        captured.append(request.get_header("Authorization"))
        return FakeResponse(b'{"items": []}')

    discover_candidates(opener=fake_opener, token="test-token")
    assert captured == ["Bearer test-token"] * len(CATEGORIES)


def test_oversized_response_is_rejected_and_reported():
    def fake_opener(request, timeout):
        return FakeResponse(b"x" * (MAX_RESPONSE_BYTES + 1))

    result = discover_candidates(opener=fake_opener)
    assert result["candidate_count"] == 0
    assert len(result["failures"]) == len(CATEGORIES)
    assert all(item["error"] == "ValueError" for item in result["failures"])


def test_upstream_errors_are_best_effort_not_crashes():
    def broken_opener(request, timeout):
        raise TimeoutError("private details should not leak")

    result = discover_candidates(opener=broken_opener)
    assert result["candidate_count"] == 0
    assert len(result["failures"]) == len(CATEGORIES)
    assert "private details" not in json.dumps(result)


def test_max_results_is_bounded():
    try:
        discover_candidates(opener=lambda *args, **kwargs: FakeResponse(b'{"items": []}'),
                            max_results=1000)
    except ValueError as exc:
        assert "between 1 and 10" in str(exc)
    else:
        raise AssertionError("expected max_results validation")
