"""Run a bounded, real free-capability substitution trial.

The demonstration scope is exact keyword retrieval only. It deliberately does not
claim semantic-search equivalence. It compares SQLite FTS5 with a Python baseline
on the same 30 deterministic queries and optionally records the report in the
already-provisioned institutional learning ledger (read-only schema preflight).
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import statistics
import time
from typing import Any

from free_first_capability_acquisition import (
    AccessModel, BenchmarkResult, CapabilityCandidate, evaluate_substitution,
)


CAPABILITY = "exact_keyword_document_retrieval"
CANDIDATE_ID = "sqlite-fts5-local-v1"
SAMPLE_COUNT = 30
DOCUMENT_COUNT = 5000


def _fixture() -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    documents = [
        {"id": f"doc-{i:05d}", "body": f"geolink capability record token{i:05d} durable retrieval evidence"}
        for i in range(DOCUMENT_COUNT)
    ]
    # Query a deterministic spread through the full corpus, not only its first rows.
    indexes = [round(i * (DOCUMENT_COUNT - 1) / (SAMPLE_COUNT - 1)) for i in range(SAMPLE_COUNT)]
    queries = [
        {"id": f"query-{i:02d}", "term": f"token{index:05d}", "expected_document": f"doc-{index:05d}"}
        for i, index in enumerate(indexes)
    ]
    return documents, queries


def run_sqlite_fts5_trial() -> dict[str, Any]:
    """Execute both retrieval implementations against the same real SQLite fixture."""
    documents, queries = _fixture()
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    try:
        db.execute("CREATE VIRTUAL TABLE documents_fts USING fts5(document_id UNINDEXED, body)")
        index_started = time.perf_counter_ns()
        db.executemany(
            "INSERT INTO documents_fts(document_id, body) VALUES (?, ?)",
            [(doc["id"], doc["body"]) for doc in documents],
        )
        db.commit()
        index_build_ms = (time.perf_counter_ns() - index_started) / 1_000_000

        baseline_latencies: list[float] = []
        candidate_latencies: list[float] = []
        baseline_hits = 0
        candidate_hits = 0
        for query in queries:
            term = query["term"]
            started = time.perf_counter_ns()
            baseline_match = next(
                (doc["id"] for doc in documents if term in doc["body"]), None
            )
            baseline_latencies.append((time.perf_counter_ns() - started) / 1_000_000)

            # FTS query terms are allowlisted fixture tokens and still bound as SQL parameters.
            if not re.fullmatch(r"[a-zA-Z0-9_]{1,40}", term):
                raise ValueError("benchmark query term failed the safe token policy")
            started = time.perf_counter_ns()
            row = db.execute(
                "SELECT document_id FROM documents_fts WHERE documents_fts MATCH ? LIMIT 1",
                (term,),
            ).fetchone()
            candidate_match = row["document_id"] if row else None
            candidate_latencies.append((time.perf_counter_ns() - started) / 1_000_000)

            baseline_hits += baseline_match == query["expected_document"]
            candidate_hits += candidate_match == query["expected_document"]

        baseline_quality = baseline_hits / len(queries)
        candidate_quality = candidate_hits / len(queries)
        baseline_mean_ms = statistics.mean(baseline_latencies)
        candidate_mean_ms = statistics.mean(candidate_latencies)
        candidate = CapabilityCandidate(
            candidate_id=CANDIDATE_ID,
            capability=CAPABILITY,
            name="SQLite FTS5 (local exact-keyword index)",
            access_model=AccessModel.OPEN_SOURCE,
            source_url="https://www.sqlite.org/fts5.html",
            license_id="blessing",
            license_url="https://www.sqlite.org/copyright.html",
            self_hostable=True,
            security_review_passed=True,
            notes="Built-in SQLite FTS5; in-memory benchmark, parameterized SQL, no network or third-party package.",
        )
        benchmark = BenchmarkResult(
            candidate_id=CANDIDATE_ID,
            protocol_id="geolink-exact-keyword-retrieval-v1",
            dataset_version="synthetic-5000-documents-30-queries-v2",
            quality_score=candidate_quality,
            baseline_quality_score=baseline_quality,
            latency_ms=candidate_mean_ms,
            baseline_latency_ms=baseline_mean_ms,
            reproducible=True,
            security_passed=True,
            tests_passed=candidate_hits == len(queries),
            sample_count=len(queries),
        )
        decision = evaluate_substitution(candidate, benchmark, quality_tolerance=0.0)
        return {
            "schema": "geolink.free-first-live-cycle.v1",
            "cycle_id": f"free-first-sqlite-fts5-{os.environ.get('GITHUB_RUN_ID') or datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}-a{os.environ.get('GITHUB_RUN_ATTEMPT', '1')}",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "capability": CAPABILITY,
            "task": "Index 5000 known documents and retrieve 30 distributed exact-keyword queries.",
            "scope_limit": "Exact keyword retrieval only; this is not semantic/vector search and does not replace embeddings.",
            "candidate": {
                "candidate_id": CANDIDATE_ID,
                "name": candidate.name,
                "source_url": candidate.source_url,
                "license_id": candidate.license_id,
                "license_url": candidate.license_url,
                "access_model": candidate.access_model.value,
                "self_hostable": True,
                "network_used": False,
                "third_party_packages_used": False,
            },
            "measurements": {
                "samples": len(queries),
                "documents_indexed": len(documents),
                "index_build_ms": round(index_build_ms, 6),
                "baseline_hits": baseline_hits,
                "candidate_hits": candidate_hits,
                "baseline_quality": round(baseline_quality, 6),
                "candidate_quality": round(candidate_quality, 6),
                "baseline_mean_latency_ms": round(baseline_mean_ms, 6),
                "candidate_mean_latency_ms": round(candidate_mean_ms, 6),
                "latency_ratio": round(candidate_mean_ms / baseline_mean_ms, 6) if baseline_mean_ms else None,
            },
            "decision": decision,
            "activation_permitted": False,
            "learning": {"persistence": "not_attempted"},
        }
    finally:
        db.close()


def persist_learning_report(report: dict[str, Any], database_url: str | None) -> dict[str, Any]:
    """Persist only when the operator-applied ledger table already exists; never run DDL."""
    if not database_url:
        return {"persistence": "not_configured", "stored": False}
    if not database_url.startswith(("postgresql://", "postgresql+psycopg://", "postgres://")):
        return {"persistence": "rejected_non_postgresql_url", "stored": False}
    from sqlalchemy import create_engine, text
    from institutional_learning_ledger import InstitutionalLearningLedger

    normalized = database_url.replace("postgres://", "postgresql+psycopg://", 1).replace(
        "postgresql://", "postgresql+psycopg://", 1
    )
    engine = create_engine(normalized, pool_pre_ping=True, future=True)
    try:
        with engine.connect() as connection:
            present = connection.execute(text(
                "SELECT to_regclass('geolink_institutional_learning_cycles') IS NOT NULL"
            )).scalar_one()
        if not present:
            return {"persistence": "schema_missing_migration_not_applied", "stored": False}
        stored = InstitutionalLearningLedger(engine).record_cycle(report["cycle_id"], report)
        return {"persistence": "postgresql_learning_ledger", "stored": True, **stored}
    finally:
        engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="free-first-live-cycle-report.json")
    parser.add_argument("--no-persist", action="store_true")
    args = parser.parse_args()
    report = run_sqlite_fts5_trial()
    if not args.no_persist:
        report["learning"] = persist_learning_report(
            report, os.environ.get("GEOLINK_DATABASE_URL")
        )
    encoded = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2)
    Path(args.output).write_text(encoded + "\n", encoding="utf-8")
    print(encoded)
    return 0 if report["decision"]["status"] in {"needs_human_review", "eligible_for_governed_promotion"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
