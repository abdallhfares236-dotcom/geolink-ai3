import base64
import json
import os
import uuid
from urllib.error import HTTPError
from urllib.parse import urlparse

import pytest

from free_first_capability_discovery import (
    CATEGORIES, MAX_LICENSE_CHECKS, MAX_RESPONSE_BYTES,
    _candidate, discover_candidates, persist_discovery_report,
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


def license_payload():
    return json.dumps({
        "encoding": "base64",
        "content": base64.b64encode(b"Apache License test content").decode()[:12] + "\n" + base64.b64encode(b"Apache License test content").decode()[12:],
        "path": "LICENSE",
        "license": {"spdx_id": "Apache-2.0"},
    }).encode()


def test_candidate_requires_primary_license_verification():
    item = _candidate("local_inference", repo("owner/runtime"))
    assert item["github_metadata_license_id"] == "Apache-2.0"
    assert item["license_id"] == "unknown"
    assert item["license_file_retrieved"] is False
    assert item["activation_permitted"] is False


def test_missing_metadata_license_is_unknown_not_free():
    item = _candidate("retrieval_memory", repo("owner/vector", license=None))
    assert item["license_id"] == "unknown"
    assert item["github_metadata_license_id"] == "unknown"


def test_invalid_repository_name_is_discarded():
    assert _candidate("local_inference", repo("https://evil.example/x")) is None
    assert _candidate("local_inference", repo("../secret")) is None


def test_discovery_verifies_primary_license_files_with_bounded_requests():
    calls = []

    def fake_opener(request, timeout):
        calls.append((request, timeout))
        parsed = urlparse(request.full_url)
        if parsed.path == "/search/repositories":
            query_no = sum(1 for req, _ in calls
                           if urlparse(req.full_url).path == "/search/repositories")
            payload = json.dumps({"items": [
                repo("owner/shared"),
                repo(f"owner/tool-{query_no}"),
            ]}).encode()
            return FakeResponse(payload)
        if parsed.path.endswith("/license"):
            return FakeResponse(license_payload())
        raise AssertionError("unexpected host/path")

    result = discover_candidates(opener=fake_opener, max_results=2)
    search_calls = [req for req, _ in calls
                    if urlparse(req.full_url).path == "/search/repositories"]
    license_calls = [req for req, _ in calls
                     if urlparse(req.full_url).path.endswith("/license")]
    assert len(search_calls) == len(CATEGORIES)
    assert len(license_calls) == result["license_files_checked"]
    assert 1 <= len(license_calls) <= MAX_LICENSE_CHECKS
    assert result["license_files_retrieved"] == len(license_calls)
    assert result["candidate_count"] == len(CATEGORIES) + 1
    assert result["activation_permitted"] is False
    assert all(timeout == 12 for _, timeout in calls)
    assert all(urlparse(req.full_url).hostname == "api.github.com" for req, _ in calls)
    assert all(item["license_id"] == "Apache-2.0" for item in result["candidates"])
    assert all(item["license_file_retrieved"] for item in result["candidates"])


def test_token_is_only_sent_as_authorization_header():
    captured = []

    def fake_opener(request, timeout):
        captured.append(request.get_header("Authorization"))
        if urlparse(request.full_url).path == "/search/repositories":
            return FakeResponse(json.dumps({"items":[repo("owner/runtime")]}).encode())
        return FakeResponse(license_payload())

    discover_candidates(opener=fake_opener, token="test-token")
    assert captured
    assert all(value == "Bearer test-token" for value in captured)


def test_oversized_search_response_is_rejected_and_reported():
    def fake_opener(request, timeout):
        if urlparse(request.full_url).path == "/search/repositories":
            return FakeResponse(b"x" * (MAX_RESPONSE_BYTES + 1))
        raise AssertionError("no license fetch expected")

    result = discover_candidates(opener=fake_opener)
    assert result["candidate_count"] == 0
    assert len(result["failures"]) == len(CATEGORIES)


def test_upstream_errors_are_best_effort_not_crashes():
    def broken_opener(request, timeout):
        raise TimeoutError("private details should not leak")

    result = discover_candidates(opener=broken_opener)
    assert result["candidate_count"] == 0
    assert len(result["failures"]) == len(CATEGORIES)
    assert "private details" not in json.dumps(result)


def test_license_endpoint_failure_does_not_assume_license():
    def fake_opener(request, timeout):
        if urlparse(request.full_url).path == "/search/repositories":
            return FakeResponse(json.dumps({"items":[repo("owner/runtime")]}).encode())
        return FakeResponse(json.dumps({"encoding":"none","content":""}).encode())

    result = discover_candidates(opener=fake_opener)
    assert result["candidate_count"] == 1
    item = result["candidates"][0]
    assert item["license_id"] == "unknown"
    assert item["license_file_retrieved"] is False
    assert item["activation_permitted"] is False


def test_license_detector_404_falls_back_to_root_license_file():
    calls = []

    def fake_opener(request, timeout):
        path = urlparse(request.full_url).path
        calls.append(path)
        if path == "/search/repositories":
            return FakeResponse(json.dumps({"items":[repo("owner/runtime")]}).encode())
        if path == "/repos/owner/runtime/license":
            raise HTTPError(request.full_url, 404, "Not Found", {}, None)
        if path == "/repos/owner/runtime/contents/LICENSE":
            payload = json.loads(license_payload())
            return FakeResponse(json.dumps(payload).encode())
        raise AssertionError("unexpected path")

    result = discover_candidates(opener=fake_opener)
    item = result["candidates"][0]
    assert item["license_file_retrieved"] is True
    assert item["license_id"] == "Apache-2.0"
    assert "/repos/owner/runtime/contents/LICENSE" in calls


def test_discovery_report_has_unique_learning_cycle_identity():
    report = discover_candidates(
        opener=lambda *args, **kwargs: FakeResponse(b'{"items": []}')
    )
    assert report["cycle_id"].startswith("free-first-discovery-")
    assert report["learning"]["stored"] is False
    assert report["activation_permitted"] is False


def test_discovery_ledger_reports_not_configured_without_database_url():
    report = {"cycle_id": "free-first-discovery-test-a1"}
    result = persist_discovery_report(report, None)
    assert result == {"persistence": "not_configured", "stored": False}


def test_discovery_report_persists_to_preprovisioned_postgres_ledger():
    database_url = os.environ.get("GEOLINK_TEST_POSTGRES_URL")
    if not database_url:
        pytest.skip("PostgreSQL integration URL is not configured")
    from sqlalchemy import create_engine
    from institutional_learning_ledger import InstitutionalLearningLedger

    engine = create_engine(database_url, pool_pre_ping=True, future=True)
    cycle_id = "free-first-discovery-test-" + uuid.uuid4().hex
    report = {"cycle_id": cycle_id, "schema": "geolink.capability-discovery.v1",
              "activation_permitted": False}
    try:
        ledger = InstitutionalLearningLedger(engine, initialize_schema=True)
        result = persist_discovery_report(report, database_url)
        assert result["stored"] is True
        stored = ledger.get_cycle(cycle_id)
        assert stored is not None
        assert stored["report"] == report
        assert stored["content_hash"] == result["content_hash"]
    finally:
        engine.dispose()


def test_max_results_is_bounded():
    try:
        discover_candidates(opener=lambda *args, **kwargs: FakeResponse(b'{"items": []}'),
                             max_results=1000)
    except ValueError as exc:
        assert "between 1 and 10" in str(exc)
    else:
        raise AssertionError("expected max_results validation")
