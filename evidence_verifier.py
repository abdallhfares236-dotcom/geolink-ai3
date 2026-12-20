"""Evidence validation for externally reported GitHub Actions runs.

This module validates supplied metadata only. It does not fetch URLs, authenticate
to GitHub, or treat arbitrary text as proof. Callers must obtain run data from a
trusted GitHub API connector before invoking the verifier.
"""
from __future__ import annotations

from urllib.parse import urlparse
from typing import Any
import re


_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def verify_github_actions_run(
    run: dict[str, Any],
    *,
    expected_repository: str,
    expected_commit_sha: str,
) -> dict[str, Any]:
    """Validate that a GitHub Actions run is a completed success for the exact commit.

    The function deliberately returns a non-verified result for missing, malformed,
    failed, cancelled, or mismatched run metadata.
    """
    if not isinstance(run, dict):
        raise ValueError("run must be a GitHub Actions run object")
    if not isinstance(expected_repository, str) or not _REPOSITORY_RE.fullmatch(expected_repository):
        raise ValueError("expected_repository must use owner/name form")
    if not isinstance(expected_commit_sha, str) or not _SHA_RE.fullmatch(expected_commit_sha):
        raise ValueError("expected_commit_sha must be a 40-character hexadecimal SHA")

    run_id = run.get("id")
    run_sha = run.get("head_sha")
    status = run.get("status")
    conclusion = run.get("conclusion")
    html_url = run.get("html_url")
    repository = (run.get("repository") or {}).get("full_name") if isinstance(run.get("repository"), dict) else None

    reason = None
    if not isinstance(run_id, int) or isinstance(run_id, bool) or run_id <= 0:
        reason = "invalid_run_id"
    elif repository != expected_repository:
        reason = "repository_mismatch"
    elif run_sha != expected_commit_sha:
        reason = "commit_mismatch"
    elif status != "completed" or conclusion != "success":
        reason = "run_not_successful"
    else:
        parsed = urlparse(html_url if isinstance(html_url, str) else "")
        expected_path = f"/{expected_repository}/actions/runs/{run_id}"
        if parsed.scheme != "https" or parsed.netloc != "github.com" or parsed.path.rstrip("/") != expected_path:
            reason = "invalid_evidence_url"

    return {
        "verified": reason is None,
        "reason": reason or "verified",
        "run_id": run_id if isinstance(run_id, int) and not isinstance(run_id, bool) else None,
        "repository": repository if isinstance(repository, str) else None,
        "commit_sha": run_sha if isinstance(run_sha, str) else None,
        "evidence_url": html_url if reason is None else None,
    }

def verify_github_actions_run_identity(
    run: dict[str, Any],
    *,
    expected_repository: str,
    expected_commit_sha: str,
) -> dict[str, Any]:
    """Verify run identity and outcome independently, including completed failures.

    Failed CI is valid evidence of a failed test run, not a successful capability
    result. Pending/cancelled runs are not terminal evidence.
    """
    if not isinstance(run, dict):
        raise ValueError("run must be a GitHub Actions run object")
    if not isinstance(expected_repository, str) or not _REPOSITORY_RE.fullmatch(expected_repository):
        raise ValueError("expected_repository must use owner/name form")
    if not isinstance(expected_commit_sha, str) or not _SHA_RE.fullmatch(expected_commit_sha):
        raise ValueError("expected_commit_sha must be a 40-character hexadecimal SHA")

    run_id = run.get("id")
    run_sha = run.get("head_sha")
    repository = (run.get("repository") or {}).get("full_name") if isinstance(run.get("repository"), dict) else None
    html_url = run.get("html_url")
    if not isinstance(run_id, int) or isinstance(run_id, bool) or run_id <= 0:
        return {"identity_verified": False, "passed": False, "reason": "invalid_run_id"}
    if repository != expected_repository:
        return {"identity_verified": False, "passed": False, "reason": "repository_mismatch"}
    if run_sha != expected_commit_sha:
        return {"identity_verified": False, "passed": False, "reason": "commit_mismatch"}
    parsed = urlparse(html_url if isinstance(html_url, str) else "")
    expected_path = f"/{expected_repository}/actions/runs/{run_id}"
    if parsed.scheme != "https" or parsed.netloc != "github.com" or parsed.path.rstrip("/") != expected_path:
        return {"identity_verified": False, "passed": False, "reason": "invalid_evidence_url"}
    if run.get("status") != "completed":
        return {"identity_verified": False, "passed": False, "reason": "run_not_completed"}
    conclusion = run.get("conclusion")
    if conclusion not in {"success", "failure"}:
        return {"identity_verified": False, "passed": False, "reason": "run_not_conclusive"}
    return {
        "identity_verified": True,
        "passed": conclusion == "success",
        "reason": "verified_success" if conclusion == "success" else "verified_failure",
        "run_id": run_id,
        "repository": repository,
        "commit_sha": run_sha,
        "evidence_url": html_url,
    }
