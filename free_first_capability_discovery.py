"""Discover candidate capability repositories from GitHub's public catalog.

Search results are proposals only. This module does not install, execute, clone,
activate, or change routing. Every candidate still requires primary-source
license, terms, security, and benchmark review.
"""
from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import json
from hashlib import sha256
import os
import re
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


SEARCH_ENDPOINT = "https://api.github.com/search/repositories"
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_LICENSE_BYTES = 256 * 1024
MAX_LICENSE_CHECKS = 8
MAX_RESULTS_PER_QUERY = 5
REQUEST_TIMEOUT_SECONDS = 12
CATEGORIES = {
    "local_inference": '"local LLM inference" OR llama.cpp OR ollama OR vllm',
    "retrieval_memory": '"vector database" OR qdrant OR lancedb OR weaviate',
    "workflow_orchestration": '"durable execution" OR temporal OR "workflow orchestration"',
    "observability_evaluation": '"LLM observability" OR langfuse OR mlflow OR openlit',
}


def _safe_repository_name(value: Any) -> str | None:
    if not isinstance(value, str) or not re.fullmatch(
        r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", value
    ):
        return None
    owner, repository = value.split("/", 1)
    if owner in {".", ".."} or repository in {".", ".."}:
        return None
    return value


def _license_id(item: dict[str, Any]) -> str:
    license_data = item.get("license")
    if not isinstance(license_data, dict):
        return "unknown"
    value = license_data.get("spdx_id")
    if not isinstance(value, str) or value.strip().casefold() in {
        "", "noassertion", "other"
    }:
        return "unknown"
    return value.strip()[:80]


def _candidate(category: str, item: dict[str, Any]) -> dict[str, Any] | None:
    full_name = _safe_repository_name(item.get("full_name"))
    if not full_name:
        return None
    license_id = _license_id(item)
    pushed_at = item.get("pushed_at")
    if not isinstance(pushed_at, str):
        pushed_at = None
    description = item.get("description")
    if not isinstance(description, str):
        description = ""
    return {
        "candidate_id": f"github:{full_name.lower()}",
        "capability_area": category,
        "name": full_name,
        "source_url": f"https://github.com/{full_name}",
        "description": description[:500],
        "license_id": "unknown",
        "github_metadata_license_id": license_id,
        "license_evidence": "not_yet_verified",
        "license_file_retrieved": False,
        "stars": max(0, int(item.get("stargazers_count") or 0)),
        "last_pushed_at": pushed_at,
        "archived": bool(item.get("archived")),
        "fork": bool(item.get("fork")),
        "default_branch": str(item.get("default_branch") or "")[:120],
        "assessment": "proposal_requires_primary_license_and_security_review",
        "activation_permitted": False,
    }


def _verify_license_file(
    candidate: dict[str, Any],
    *,
    opener: Callable[..., Any],
    token: str | None,
) -> dict[str, Any]:
    """Fetch only GitHub's canonical license endpoint; never follow candidate URLs."""
    full_name = candidate["name"]
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "GeoLinkAI3-FreeFirstCapabilityDiscovery/1.0",
        **({"Authorization": f"Bearer {token}"} if token else {}),
    }
    request = Request(
        f"https://api.github.com/repos/{full_name}/license",
        headers=headers,
        method="GET",
    )
    try:
        try:
            with opener(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                payload = response.read(MAX_RESPONSE_BYTES + 1)
        except HTTPError as exc:
            if exc.code != 404:
                raise
            # Some repositories use a LICENSE file that GitHub's license detector
            # does not classify. Read only the conventional root LICENSE path.
            ref = str(candidate.get("default_branch") or "HEAD")
            fallback_url = (
                f"https://api.github.com/repos/{full_name}/contents/LICENSE?"
                + urlencode({"ref": ref})
            )
            fallback = Request(fallback_url, headers=headers, method="GET")
            with opener(fallback, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                payload = response.read(MAX_RESPONSE_BYTES + 1)
        if len(payload) > MAX_RESPONSE_BYTES:
            raise ValueError("license response exceeded safety limit")
        data = json.loads(payload.decode("utf-8"))
        encoded = data.get("content")
        if data.get("encoding") != "base64" or not isinstance(encoded, str):
            raise ValueError("license endpoint did not return base64 file content")
        raw = base64.b64decode("".join(encoded.split()), validate=True)
        if not raw or len(raw) > MAX_LICENSE_BYTES:
            raise ValueError("license file is empty or exceeds 256 KiB")
        raw.decode("utf-8")
        license_data = data.get("license")
        spdx = license_data.get("spdx_id") if isinstance(license_data, dict) else None
        if not isinstance(spdx, str) or spdx.strip().casefold() in {"", "noassertion", "other"}:
            spdx = "unknown"
        path = data.get("path")
        if not isinstance(path, str) or not path or len(path) > 300:
            path = "unknown"
        candidate.update({
            "license_id": spdx,
            "license_file_path": path,
            "license_file_sha256": sha256(raw).hexdigest(),
            "license_file_retrieved": True,
            "license_evidence": "github_repository_license_endpoint_content_verified",
        })
    except HTTPError as exc:
        candidate.update({
            "license_id": "unknown",
            "license_file_retrieved": False,
            "license_evidence": f"unverified_http_{int(exc.code)}",
            "license_http_status": int(exc.code),
        })
    except (URLError, TimeoutError, OSError, ValueError,
            UnicodeDecodeError, json.JSONDecodeError) as exc:
        candidate.update({
            "license_id": "unknown",
            "license_file_retrieved": False,
            "license_evidence": f"unverified_{type(exc).__name__}",
        })
    return candidate


def discover_candidates(
    *,
    opener: Callable[..., Any] = urlopen,
    token: str | None = None,
    max_results: int = MAX_RESULTS_PER_QUERY,
) -> dict[str, Any]:
    """Search a fixed set of capability areas; injectable opener keeps tests offline."""
    if isinstance(max_results, bool) or not isinstance(max_results, int) or not 1 <= max_results <= 10:
        raise ValueError("max_results must be between 1 and 10")
    results: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []
    seen: set[str] = set()

    for category, query in CATEGORIES.items():
        params = urlencode({
            "q": f"{query} archived:false fork:false",
            "sort": "stars",
            "order": "desc",
            "per_page": max_results,
        })
        request = Request(
            f"{SEARCH_ENDPOINT}?{params}",
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "GeoLinkAI3-FreeFirstCapabilityDiscovery/1.0",
                **({"Authorization": f"Bearer {token}"} if token else {}),
            },
            method="GET",
        )
        try:
            with opener(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                payload = response.read(MAX_RESPONSE_BYTES + 1)
            if len(payload) > MAX_RESPONSE_BYTES:
                raise ValueError("GitHub search response exceeded the 2 MiB safety limit")
            data = json.loads(payload.decode("utf-8"))
            items = data.get("items", [])
            if not isinstance(items, list):
                raise ValueError("GitHub search response has no valid items array")
            for item in items[:max_results]:
                if not isinstance(item, dict):
                    continue
                candidate = _candidate(category, item)
                if candidate and candidate["candidate_id"] not in seen:
                    seen.add(candidate["candidate_id"])
                    results.append(candidate)
        except (HTTPError, URLError, TimeoutError, OSError, ValueError,
                UnicodeDecodeError, json.JSONDecodeError) as exc:
            # Do not include request headers, URLs with query data, or credentials.
            failures.append({"category": category, "error": type(exc).__name__})

    # Verify a bounded subset from each area against the canonical repository license endpoint.
    verified = 0
    per_category: dict[str, int] = {}
    for candidate in results:
        category = candidate["capability_area"]
        if verified >= MAX_LICENSE_CHECKS:
            break
        if per_category.get(category, 0) >= 2:
            continue
        _verify_license_file(candidate, opener=opener, token=token)
        per_category[category] = per_category.get(category, 0) + 1
        verified += 1

    run_id = os.environ.get("GITHUB_RUN_ID") or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "1")
    return {
        "schema": "geolink.capability-discovery.v1",
        "cycle_id": f"free-first-discovery-{run_id}-a{attempt}",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source": "GitHub public repository search API",
        "source_url": "https://docs.github.com/en/rest/search/search#search-repositories",
        "query_count": len(CATEGORIES),
        "candidate_count": len(results),
        "license_files_checked": verified,
        "license_files_retrieved": sum(1 for item in results if item["license_file_retrieved"]),
        "candidates": results,
        "failures": failures,
        "limitations": [
            "Search ranking and repository metadata are discovery signals, not quality or security endorsements.",
            "GitHub's SPDX metadata is not a substitute for reading the repository's actual LICENSE and notices.",
            "No hosted terms, quotas, data retention, grant eligibility, or operating costs are inferred.",
            "No repository is cloned, executed, installed, promoted, or activated.",
        ],
        "activation_permitted": False,
        "learning": {"persistence": "not_attempted", "stored": False},
    }


def persist_discovery_report(report: dict[str, Any], database_url: str | None) -> dict[str, Any]:
    """Reuse the existing append-only ledger writer; never run production DDL."""
    if not database_url:
        return {"persistence": "not_configured", "stored": False}
    from free_first_capability_cycle import persist_learning_report
    return persist_learning_report(report, database_url)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="free-first-discovery-report.json")
    parser.add_argument("--max-results", type=int, default=MAX_RESULTS_PER_QUERY)
    parser.add_argument("--no-persist", action="store_true")
    args = parser.parse_args()
    report = discover_candidates(token=os.environ.get("GITHUB_TOKEN"),
                                 max_results=args.max_results)
    if not args.no_persist:
        report["learning"] = persist_discovery_report(
            report, os.environ.get("GEOLINK_DATABASE_URL")
        )
    with open(args.output, "w", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, sort_keys=True, indent=2)
        handle.write("\n")
    print(json.dumps({
        "candidate_count": report["candidate_count"],
        "query_count": report["query_count"],
        "failed_categories": [item["category"] for item in report["failures"]],
        "activation_permitted": False,
    }, sort_keys=True))
    # Discovery is best-effort; a temporary upstream outage must not block CI.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
