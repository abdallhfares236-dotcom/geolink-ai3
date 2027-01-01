"""Independent verifier for protected GitHub Actions workforce staging evidence.

Evidence rows are append-only and proposal-scoped. Before a human staging
approval can be recorded, this verifier checks all four evidence classes, their
canonical hashes, and the completed successful main-branch staging workflow
through GitHub's Actions API. It never activates a worker.
"""
from __future__ import annotations

from collections import defaultdict
import hashlib
import json
import re
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from sqlalchemy import text
from sqlalchemy.engine import Engine


WORKFLOW_PATH = ".github/workflows/workforce-staging-evidence.yml"
EVIDENCE_TYPES = ("evaluation", "security", "license", "sandbox")
_SHA = re.compile(r"^[0-9a-f]{40}$")
_HASH = re.compile(r"^[0-9a-f]{64}$")
_REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class PostgreSQLWorkforceStagingEvidenceVerifier:
    """Read-only evidence verifier; GitHub run metadata is independently checked."""

    def __init__(
        self,
        engine: Engine,
        *,
        repository: str,
        token: str,
        opener: Callable[..., Any] = urlopen,
    ) -> None:
        if not isinstance(engine, Engine) or engine.dialect.name != "postgresql":
            raise ValueError("staging evidence verifier requires a PostgreSQL engine")
        if not isinstance(repository, str) or not _REPOSITORY.fullmatch(repository):
            raise ValueError("repository must be owner/name")
        if not isinstance(token, str) or not token.strip():
            raise ValueError("an Actions read token is required")
        if not callable(opener):
            raise TypeError("opener must be callable")
        self.engine = engine
        self.repository = repository
        self.token = token.strip()
        self.opener = opener

    @staticmethod
    def _canonical(value: dict[str, Any]) -> str:
        return json.dumps(value, ensure_ascii=False, allow_nan=False,
                          sort_keys=True, separators=(",", ":"))

    def _records(self, proposal_id: str) -> list[dict[str, Any]]:
        with self.engine.connect() as connection:
            rows = connection.execute(text("""
                SELECT proposal_id,evidence_type,run_id,head_sha,workflow_path,
                       passed,verified,evidence_sha256,evidence_json,created_at
                FROM geolink_workforce_staging_evidence
                WHERE proposal_id=:proposal_id
                ORDER BY created_at DESC,evidence_type ASC
            """), {"proposal_id": proposal_id}).mappings().all()
        return [dict(row) for row in rows]

    def _verified_group(
        self, records: list[dict[str, Any]], run_id: str | None = None,
    ) -> tuple[dict[str, dict[str, Any]], str] | None:
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in records:
            if run_id is None or row.get("run_id") == run_id:
                groups[str(row.get("run_id"))].append(row)
        for candidate_run, rows in groups.items():
            by_type = {row.get("evidence_type"): row for row in rows}
            if set(by_type) != set(EVIDENCE_TYPES) or len(rows) != len(EVIDENCE_TYPES):
                continue
            head_shas = {row.get("head_sha") for row in rows}
            if len(head_shas) != 1:
                continue
            head_sha = next(iter(head_shas))
            if not isinstance(head_sha, str) or not _SHA.fullmatch(head_sha):
                continue
            valid = True
            for evidence_type, row in by_type.items():
                if (row.get("passed") is not True or row.get("verified") is not True
                        or row.get("workflow_path") != WORKFLOW_PATH
                        or not isinstance(row.get("evidence_sha256"), str)
                        or not _HASH.fullmatch(row["evidence_sha256"])):
                    valid = False
                    break
                try:
                    payload = json.loads(row["evidence_json"])
                except (TypeError, ValueError):
                    valid = False
                    break
                if not isinstance(payload, dict):
                    valid = False
                    break
                expected = {
                    "proposal_id": row["proposal_id"],
                    "evidence_type": evidence_type,
                    "run_id": candidate_run,
                    "head_sha": head_sha,
                    "workflow_path": WORKFLOW_PATH,
                    "passed": True,
                    "verified": True,
                    "report_sha256": payload.get("report_sha256"),
                }
                if payload != expected or not isinstance(expected["report_sha256"], str) or not _HASH.fullmatch(expected["report_sha256"]):
                    valid = False
                    break
                digest = hashlib.sha256(self._canonical(payload).encode("utf-8")).hexdigest()
                if digest != row["evidence_sha256"]:
                    valid = False
                    break
            if valid:
                return by_type, head_sha
        return None

    def _github_run_is_successful(self, run_id: str, head_sha: str) -> bool:
        request = Request(
            f"https://api.github.com/repos/{self.repository}/actions/runs/{run_id}",
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self.token}",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        try:
            with self.opener(request, timeout=15) as response:
                run = json.loads(response.read().decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, TypeError):
            return False
        repository = run.get("repository")
        repository_name = repository.get("full_name") if isinstance(repository, dict) else None
        return (
            str(run.get("id")) == run_id
            and run.get("status") == "completed"
            and run.get("conclusion") == "success"
            and run.get("event") == "workflow_dispatch"
            and run.get("head_branch") == "main"
            and run.get("head_sha") == head_sha
            and run.get("run_attempt") == 1
            and str(run.get("path", "")).split("@", 1)[0] == WORKFLOW_PATH
            and (repository_name is None or repository_name == self.repository)
        )

    def approval_details(self, proposal_id: str) -> dict[str, Any]:
        if not isinstance(proposal_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", proposal_id):
            raise ValueError("proposal_id is invalid")
        records = self._records(proposal_id)
        candidates: list[tuple[dict[str, dict[str, Any]], str, str]] = []
        seen: set[str] = set()
        for row in records:
            run_id = row.get("run_id")
            if not isinstance(run_id, str) or not run_id.isdigit() or run_id in seen:
                continue
            seen.add(run_id)
            group = self._verified_group(records, run_id)
            if group is not None:
                candidates.append((group[0], group[1], run_id))
        for by_type, head_sha, run_id in candidates:
            if self._github_run_is_successful(run_id, head_sha):
                hashes = {kind: by_type[kind]["evidence_sha256"] for kind in EVIDENCE_TYPES}
                return {
                    "evaluation_passed": True,
                    "security_review_passed": True,
                    "license_verified": True,
                    "sandbox_tests_passed": True,
                    "evidence_bundle": {
                        "run_id": run_id,
                        "head_sha": head_sha,
                        "workflow_path": WORKFLOW_PATH,
                        "proposal_id": proposal_id,
                        "evidence_hashes": hashes,
                    },
                }
        raise ValueError("no complete, independently verified successful staging evidence exists for this proposal")

    def __call__(self, details: dict[str, Any]) -> bool:
        if not isinstance(details, dict):
            return False
        bundle = details.get("evidence_bundle")
        if not isinstance(bundle, dict):
            return False
        run_id, head_sha = bundle.get("run_id"), bundle.get("head_sha")
        hashes = bundle.get("evidence_hashes")
        if (not isinstance(run_id, str) or not run_id.isdigit()
                or not isinstance(head_sha, str) or not _SHA.fullmatch(head_sha)
                or bundle.get("workflow_path") != WORKFLOW_PATH
                or not isinstance(hashes, dict) or set(hashes) != set(EVIDENCE_TYPES)):
            return False
        if any(not isinstance(value, str) or not _HASH.fullmatch(value) for value in hashes.values()):
            return False
        proposal_id = details.get("proposal_id")
        if not isinstance(proposal_id, str) or not proposal_id:
            # Lifecycle details are proposal-scoped by the caller; use the evidence
            # bundle's explicit proposal binding when supplied.
            proposal_id = bundle.get("proposal_id")
        if not isinstance(proposal_id, str) or not proposal_id:
            return False
        group = self._verified_group(self._records(proposal_id), run_id)
        if group is None:
            return False
        by_type, observed_sha = group
        if observed_sha != head_sha or any(by_type[k]["evidence_sha256"] != hashes[k] for k in EVIDENCE_TYPES):
            return False
        return self._github_run_is_successful(run_id, head_sha)
