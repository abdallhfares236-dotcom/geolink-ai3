"""Continuously poll GeoLink's durable queue from a dedicated worker process.

Run with `python -m worker_service`. The default worker uses the mock model
provider and performs no paid provider calls. Ollama can be selected explicitly
for a worker running on the same host as its loopback Ollama service.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import argparse
import logging
import math
import os
import signal
import socket
import threading
import time
from typing import Any, Callable, Mapping
from uuid import uuid4

from external_handoff_queue_bridge import ExternalHandoffQueueBridge
from external_handoff_store import ExternalHandoffStore
from model_gateway import ModelGateway
from model_task_adapter import create_model_task_handler
from portable_skill_context import ApprovedPortableSkillContext

# Capture supported provider IDs before tests or runtime adapters replace the gateway factory.
SUPPORTED_MODEL_PROVIDERS = frozenset(ModelGateway.PROVIDER_DEFAULTS)
from budget_ledger_backend import BudgetLedgerBackend
from budgeted_model_task_adapter import create_budgeted_model_task_handler
from provider_registry import ProviderRegistry
from provider_approval import TrustedProviderApproval
from ollama_gateway import OllamaGateway
from queue_backend_factory import create_queue_from_environment
from usage_ledger import UsageLedger
from postgres_usage_ledger import PostgreSQLUsageLedger
from agent_capability_framework import SkillRegistry
from research_worker import create_research_task_handler
from model_knowledge_store import ModelKnowledgeStore
from worker_runtime import (
    WorkerDefinition,
    WorkerDispatcher,
    WorkerRegistry,
)


class WorkerService:
    """Long-lived polling loop around a registry-backed WorkerDispatcher."""

    def __init__(
        self,
        dispatcher: WorkerDispatcher,
        worker_id: str,
        *,
        idle_poll_seconds: float = 2.0,
        initial_error_backoff_seconds: float = 1.0,
        max_error_backoff_seconds: float = 30.0,
        resources_to_close: tuple[Any, ...] = (),
        presence_store: Any | None = None,
        presence_identity: Mapping[str, Any] | None = None,
        presence_interval_seconds: float = 30.0,
        presence_lease_seconds: int = 90,
        evaluation_ledger: Any | None = None,
    ) -> None:
        if not isinstance(dispatcher, WorkerDispatcher):
            raise TypeError("dispatcher must be a WorkerDispatcher")
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 120:
            raise ValueError("worker_id must be a non-empty string of at most 120 characters")
        for name, value in (
            ("idle_poll_seconds", idle_poll_seconds),
            ("initial_error_backoff_seconds", initial_error_backoff_seconds),
            ("max_error_backoff_seconds", max_error_backoff_seconds),
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
                raise ValueError(f"{name} must be a positive number")
        if initial_error_backoff_seconds > max_error_backoff_seconds:
            raise ValueError("initial error backoff cannot exceed maximum backoff")
        self.dispatcher = dispatcher
        self.worker_id = worker_id.strip()
        self.idle_poll_seconds = min(float(idle_poll_seconds), 60.0)
        self.initial_error_backoff_seconds = min(float(initial_error_backoff_seconds), 60.0)
        self.max_error_backoff_seconds = min(float(max_error_backoff_seconds), 300.0)
        if not isinstance(resources_to_close, tuple):
            raise TypeError("resources_to_close must be a tuple")
        if any(resource is None for resource in resources_to_close):
            raise ValueError("resources_to_close cannot contain None")
        self._resources_to_close = resources_to_close
        if presence_store is None:
            if presence_identity is not None:
                raise ValueError("presence_identity requires a presence_store")
        else:
            if not callable(getattr(presence_store, "heartbeat", None)) or not callable(
                getattr(presence_store, "mark_offline", None)
            ):
                raise TypeError("presence_store must implement heartbeat and mark_offline")
            if not isinstance(presence_identity, Mapping):
                raise TypeError("presence_identity must be a mapping when presence is enabled")
            required_presence_fields = {
                "worker_id", "hostname", "role", "model_provider", "task_types", "capabilities"
            }
            if not required_presence_fields.issubset(presence_identity):
                raise ValueError("presence_identity is missing required worker metadata")
            if (isinstance(presence_interval_seconds, bool)
                    or not isinstance(presence_interval_seconds, (int, float))
                    or not math.isfinite(float(presence_interval_seconds))
                    or presence_interval_seconds <= 0):
                raise ValueError("presence_interval_seconds must be positive")
            if (isinstance(presence_lease_seconds, bool)
                    or not isinstance(presence_lease_seconds, int)
                    or not 15 <= presence_lease_seconds <= 300):
                raise ValueError("presence_lease_seconds must be between 15 and 300")
            if float(presence_interval_seconds) >= presence_lease_seconds / 2:
                raise ValueError("presence interval must be less than half the lease duration")
        if evaluation_ledger is not None and not callable(getattr(evaluation_ledger, "record", None)):
            raise TypeError("evaluation_ledger must expose record")
        self.evaluation_ledger = evaluation_ledger
        queue = getattr(self.dispatcher, "queue", None)
        self._evaluation_outbox_enabled = (
            evaluation_ledger is not None
            and queue is not None
            and callable(getattr(queue, "claim_evaluation_outbox", None))
            and callable(getattr(queue, "mark_evaluation_outbox_delivered", None))
            and callable(getattr(queue, "mark_evaluation_outbox_failed", None))
        )
        if hasattr(self.dispatcher, "outcome_tracking_enabled"):
            self.dispatcher.outcome_tracking_enabled = self._evaluation_outbox_enabled
        self._presence_store = presence_store
        self._presence_identity = dict(presence_identity or {})
        self._presence_interval_seconds = float(presence_interval_seconds)
        self._presence_lease_seconds = presence_lease_seconds
        self._presence_instance_id = str(uuid4())
        self._presence_stop_event = threading.Event()
        self._presence_thread: threading.Thread | None = None
        self._presence_started = False
        self._presence_error_type: str | None = None
        self._stop_event = threading.Event()

    def request_stop(self) -> None:
        """Ask the service to stop after its current dispatch attempt."""
        self._stop_event.set()

    def _heartbeat_presence(self) -> None:
        if self._presence_store is None:
            return
        self._presence_store.heartbeat(
            instance_id=self._presence_instance_id,
            lease_seconds=self._presence_lease_seconds,
            **self._presence_identity,
        )

    def _presence_loop(self) -> None:
        while not self._presence_stop_event.wait(self._presence_interval_seconds):
            try:
                self._heartbeat_presence()
            except Exception as exc:
                self._presence_error_type = type(exc).__name__
                self._stop_event.set()
                return

    def _start_presence(self) -> None:
        if self._presence_store is None or self._presence_started:
            return
        self._presence_stop_event.clear()
        # The first heartbeat is synchronous: an absent migration or unavailable
        # database prevents this worker from claiming tasks when presence is enabled.
        self._heartbeat_presence()
        self._presence_started = True
        self._presence_thread = threading.Thread(
            target=self._presence_loop,
            name=f"geolink-presence-{self.worker_id}",
            daemon=True,
        )
        self._presence_thread.start()

    def _stop_presence(self) -> None:
        if self._presence_store is None or not self._presence_started:
            return
        self._presence_stop_event.set()
        if self._presence_thread is not None:
            self._presence_thread.join()
        try:
            self._presence_store.mark_offline(self._presence_instance_id)
        except Exception as exc:
            self._presence_error_type = type(exc).__name__
        self._presence_started = False

    def close(self) -> None:
        """Release backend resources after the polling loop has stopped."""
        self._stop_presence()
        resources = (self.dispatcher.queue, *self._resources_to_close)
        seen: set[int] = set()
        for resource in resources:
            if id(resource) in seen:
                continue
            seen.add(id(resource))
            close = getattr(resource, "close", None)
            if callable(close):
                close()

    def create_external_handoff_bridge(
        self,
        handoff_store: ExternalHandoffStore,
        *,
        authenticate: Callable[[str], bool],
        authorize: Callable[[str, Any], bool],
        task_type_routes: Mapping[str, str] | None = None,
        max_attempts: int = 3,
    ) -> ExternalHandoffQueueBridge:
        """Bind authenticated external handoffs to this service's exact queue and worker registry.

        When task_type_routes is omitted, an external task type must already be
        registered verbatim. When supplied, every external type must have an
        explicit mapping to a registered queue task type; unknown routes fail closed.
        """
        if not isinstance(handoff_store, ExternalHandoffStore):
            raise TypeError("handoff_store must be an ExternalHandoffStore")
        if not callable(authenticate) or not callable(authorize):
            raise TypeError("authenticate and authorize must be callable")
        if task_type_routes is not None:
            if not isinstance(task_type_routes, Mapping):
                raise TypeError("task_type_routes must be a mapping")
            routes = dict(task_type_routes)
            if any(
                not isinstance(source, str) or not source.strip()
                or not isinstance(target, str) or not target.strip()
                for source, target in routes.items()
            ):
                raise ValueError("task type routes must map non-empty strings")
        else:
            routes = None

        def resolve_registered_route(external_task_type: str) -> str:
            if routes is None:
                queue_task_type = external_task_type
            else:
                if external_task_type not in routes:
                    raise ValueError("external task type has no explicitly configured route")
                queue_task_type = routes[external_task_type]
            if self.dispatcher.registry.for_task_type(queue_task_type) is None:
                raise ValueError("external task type does not resolve to a registered worker")
            return queue_task_type

        return ExternalHandoffQueueBridge(
            handoff_store,
            self.dispatcher.queue,
            authenticate=authenticate,
            authorize=authorize,
            route_task_type=resolve_registered_route,
            max_attempts=max_attempts,
        )

    def _flush_evaluation_outbox(self) -> dict[str, Any]:
        """Replay durable outcomes idempotently; leave failures pending for later recovery."""
        queue = self.dispatcher.queue
        summary: dict[str, Any] = {
            "delivered": 0,
            "failed": 0,
            "delivered_event_ids": [],
            "failed_event_ids": [],
            "last_error_type": None,
        }
        try:
            events = queue.claim_evaluation_outbox(self.worker_id, limit=25, lease_seconds=60)
        except Exception as exc:
            summary["failed"] = 1
            summary["last_error_type"] = type(exc).__name__
            return summary
        for event in events:
            event_id = event.get("event_id")
            claim_token = event.get("claim_token")
            try:
                if not isinstance(event_id, str) or not isinstance(claim_token, str):
                    raise ValueError("outbox event identity is invalid")
                self.evaluation_ledger.record(
                    agent_id=event["agent_id"],
                    source=event["source"],
                    passed=bool(event["passed"]),
                    verified=False,
                    evidence_ref=event["evidence_ref"],
                    record_id=event_id,
                )
                if not queue.mark_evaluation_outbox_delivered(event_id, claim_token):
                    raise RuntimeError("outbox delivery claim was lost")
            except Exception as exc:
                summary["failed"] += 1
                summary["last_error_type"] = type(exc).__name__
                if isinstance(event_id, str) and isinstance(claim_token, str):
                    try:
                        queue.mark_evaluation_outbox_failed(
                            event_id, claim_token, type(exc).__name__
                        )
                    except Exception:
                        # The claim expires and another worker can safely replay the event.
                        pass
                if isinstance(event_id, str):
                    summary["failed_event_ids"].append(event_id)
            else:
                summary["delivered"] += 1
                summary["delivered_event_ids"].append(event_id)
        return summary

    def run_once(self) -> dict[str, Any]:
        """Process one job and recover durable, non-promotional outcome telemetry."""
        if self._evaluation_outbox_enabled:
            result = self.dispatcher.dispatch_once(self.worker_id)
            delivery = self._flush_evaluation_outbox()
            delivered_ids = delivery["delivered_event_ids"]
            failed_ids = delivery["failed_event_ids"]
            event_id = result.get("evaluation_outbox_event_id") if isinstance(result, dict) else None
            observation = None
            if isinstance(event_id, str) and event_id in delivered_ids:
                observation = "recorded_unverified"
            elif isinstance(event_id, str) and event_id in failed_ids:
                observation = "record_failed"
            elif isinstance(event_id, str):
                observation = "pending_outbox"
            elif delivered_ids:
                observation = "recorded_unverified"
            elif failed_ids or delivery["last_error_type"]:
                observation = "record_failed"
            if not isinstance(result, dict):
                result = {"status": "unknown"}
            enriched = {**result, "evaluation_outbox_delivery": delivery}
            if observation:
                enriched["evaluation_observation"] = observation
            if observation == "record_failed":
                enriched["evaluation_error_type"] = delivery["last_error_type"] or "UnknownEvaluationError"
            return enriched
        result = self.dispatcher.dispatch_once(self.worker_id)
        if self.evaluation_ledger is None or not isinstance(result, dict):
            return result
        status = result.get("status")
        job = result.get("job")
        if status not in {"completed", "failed"} or not isinstance(job, dict):
            # Retry attempts and lease-lost work are not final task outcomes.
            return result
        task_type = job.get("task_type")
        job_id = job.get("id")
        registered = self.dispatcher.registry.for_task_type(task_type) if isinstance(task_type, str) else None
        if registered is None or not isinstance(job_id, str) or not job_id:
            return {**result, "evaluation_observation": "skipped_missing_worker_identity"}
        provider = registered.definition.model_provider.strip().lower()
        source = "mock_simulation" if provider in {"mock", "local", "offline"} else "production_task"
        try:
            self.evaluation_ledger.record(
                agent_id=registered.definition.worker_id,
                source=source,
                passed=status == "completed",
                verified=False,
                evidence_ref=f"queue://jobs/{job_id}",
                record_id=f"worker-outcome:{job_id}",
            )
            return {**result, "evaluation_observation": "recorded_unverified"}
        except Exception as exc:
            # A telemetry outage must never rewrite a completed task or trigger a retry.
            return {
                **result,
                "evaluation_observation": "record_failed",
                "evaluation_error_type": type(exc).__name__,
            }

    def run_forever(
        self, *, max_tasks: int | None = None, max_runtime_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Poll until stopped; max_tasks is intended for smoke tests and one-shot jobs."""
        if max_tasks is not None and (
            not isinstance(max_tasks, int) or isinstance(max_tasks, bool) or max_tasks < 1
        ):
            raise ValueError("max_tasks must be a positive integer or None")

        if max_runtime_seconds is not None and (
            isinstance(max_runtime_seconds, bool)
            or not isinstance(max_runtime_seconds, (int, float))
            or not 1 <= float(max_runtime_seconds) <= 21600
        ):
            raise ValueError("max_runtime_seconds must be between 1 and 21600")
        self._start_presence()
        started = time.time()
        deadline = time.monotonic() + float(max_runtime_seconds) if max_runtime_seconds is not None else None
        processed = 0
        stop_reason = "requested"
        stats: dict[str, Any] = {
            "worker_id": self.worker_id,
            "status": "running",
            "jobs_completed": 0,
            "jobs_failed": 0,
            "jobs_lease_lost": 0,
            "idle_polls": 0,
            "dispatch_errors": 0,
            "last_error_type": None,
            "evaluation_observations_recorded": 0,
            "evaluation_observations_failed": 0,
            "evaluation_observations_skipped": 0,
            "evaluation_observations_pending": 0,
            "last_evaluation_error_type": None,
            "started_at": started,
        }
        backoff = self.initial_error_backoff_seconds

        while not self._stop_event.is_set():
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                stop_reason = "max_runtime"
                break
            try:
                result = self.run_once()
                backoff = self.initial_error_backoff_seconds
            except Exception as exc:
                stats["dispatch_errors"] += 1
                stats["last_error_type"] = type(exc).__name__
                wait_for = backoff if remaining is None else min(backoff, max(0.0, remaining))
                self._stop_event.wait(wait_for)
                backoff = min(backoff * 2.0, self.max_error_backoff_seconds)
                continue

            status = result.get("status") if isinstance(result, dict) else None
            evaluation_observation = result.get("evaluation_observation") if isinstance(result, dict) else None
            if evaluation_observation == "recorded_unverified":
                stats["evaluation_observations_recorded"] += 1
            elif evaluation_observation == "record_failed":
                stats["evaluation_observations_failed"] += 1
                error_type = result.get("evaluation_error_type")
                stats["last_evaluation_error_type"] = (
                    error_type if isinstance(error_type, str) else "UnknownEvaluationError"
                )
            elif evaluation_observation == "pending_outbox":
                stats["evaluation_observations_pending"] += 1
            elif isinstance(evaluation_observation, str) and evaluation_observation.startswith("skipped_"):
                stats["evaluation_observations_skipped"] += 1

            if status == "idle":
                stats["idle_polls"] += 1
                wait_for = self.idle_poll_seconds if remaining is None else min(
                    self.idle_poll_seconds, max(0.0, remaining)
                )
                self._stop_event.wait(wait_for)
                continue

            processed += 1
            if status == "completed":
                stats["jobs_completed"] += 1
            elif status == "failed":
                stats["jobs_failed"] += 1
            elif status == "lease_lost":
                stats["jobs_lease_lost"] += 1
            else:
                stats["jobs_failed"] += 1
                stats["last_error_type"] = "UnexpectedDispatchStatus"

            if max_tasks is not None and processed >= max_tasks:
                stop_reason = "max_tasks"
                break

        self._stop_presence()
        if self._presence_error_type is not None:
            stop_reason = "presence_error"
            stats["presence_error_type"] = self._presence_error_type
        elif self._stop_event.is_set():
            stop_reason = "requested"
        stats["status"] = "stopped"
        stats["stop_reason"] = stop_reason
        stats["processed_tasks"] = processed
        stats["stopped_at"] = time.time()
        stats["duration_seconds"] = round(stats["stopped_at"] - started, 3)
        return stats



class WorkerFleet:
    """Run a bounded set of uniquely identified loops over one trusted dispatcher.

    Queue and application resources remain owned by the original WorkerService and
    are closed exactly once by close(); per-worker presence identities are distinct.
    """

    def __init__(self, service: WorkerService, *, concurrency: int = 1) -> None:
        if not isinstance(service, WorkerService):
            raise TypeError("service must be a WorkerService")
        if (
            not isinstance(concurrency, int)
            or isinstance(concurrency, bool)
            or not 1 <= concurrency <= 32
        ):
            raise ValueError("concurrency must be an integer between 1 and 32")
        self.concurrency = concurrency
        self._resource_owner = service
        if concurrency == 1:
            self.services = [service]
            return
        if len(service.worker_id) > 116:
            raise ValueError("base worker_id is too long for unique fleet identities")

        self.services: list[WorkerService] = []
        for index in range(1, concurrency + 1):
            worker_id = f"{service.worker_id}-{index:02d}"
            presence_identity = (
                dict(service._presence_identity)
                if service._presence_store is not None else None
            )
            if presence_identity is not None:
                presence_identity["worker_id"] = worker_id
            self.services.append(WorkerService(
                service.dispatcher,
                worker_id,
                idle_poll_seconds=service.idle_poll_seconds,
                initial_error_backoff_seconds=service.initial_error_backoff_seconds,
                max_error_backoff_seconds=service.max_error_backoff_seconds,
                resources_to_close=(),
                presence_store=service._presence_store,
                presence_identity=presence_identity,
                presence_interval_seconds=service._presence_interval_seconds,
                presence_lease_seconds=service._presence_lease_seconds,
                evaluation_ledger=service.evaluation_ledger,
            ))

    def request_stop(self) -> None:
        """Request a graceful stop from every worker loop."""
        for service in self.services:
            service.request_stop()

    def run_forever(
        self, *, max_tasks_per_worker: int | None = None,
        max_runtime_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Run the worker loops concurrently and aggregate their bounded metrics."""
        with ThreadPoolExecutor(
            max_workers=self.concurrency,
            thread_name_prefix="geolink-worker",
        ) as executor:
            futures = [
                executor.submit(
                    service.run_forever,
                    max_tasks=max_tasks_per_worker,
                    max_runtime_seconds=max_runtime_seconds,
                )
                for service in self.services
            ]
            try:
                results = [future.result() for future in futures]
            except BaseException:
                self.request_stop()
                raise

        metric_names = (
            "jobs_completed", "jobs_failed", "jobs_lease_lost", "idle_polls",
            "dispatch_errors", "evaluation_observations_recorded",
            "evaluation_observations_failed", "evaluation_observations_skipped",
            "evaluation_observations_pending", "processed_tasks",
        )
        aggregate = {
            name: sum(int(item.get(name, 0)) for item in results)
            for name in metric_names
        }
        aggregate.update({
            "status": "stopped",
            "stop_reason": "all_workers_stopped",
            "concurrency": self.concurrency,
            "workers": results,
        })
        return aggregate

    def close(self) -> None:
        """Stop the fleet and close shared resources exactly once."""
        self.request_stop()
        self._resource_owner.close()


def create_model_worker_handler(
    definition: WorkerDefinition,
    *,
    gateway: Any | None = None,
    provider_registry: ProviderRegistry | None = None,
    trusted_approval: TrustedProviderApproval | None = None,
    trusted_approval_resolver: Callable[[Any], TrustedProviderApproval | None] | None = None,
    budget_ledger: BudgetLedgerBackend | None = None,
    quote_resolver: Any | None = None,
    settlement_resolver: Any | None = None,
    usage_ledger: Any | None = None,
) -> Callable[[dict[str, Any], Any], dict[str, Any]]:
    """Build a specialist model handler whose default model follows its worker definition.

    Paid model workers require trusted approval and all three budget dependencies.
    The budget gate resolves each task approval once and passes that trusted result
    internally to the wrapped model handler. The handler still checks the request's
    explicit provider, task-scoped approval,
    registry allowlist, and (when configured) budget reservation/settlement at runtime.
    """
    if not isinstance(definition, WorkerDefinition):
        raise TypeError("definition must be a WorkerDefinition")
    provider = definition.model_provider.strip().lower()
    if trusted_approval is not None and not isinstance(trusted_approval, TrustedProviderApproval):
        raise TypeError("trusted_approval must be a TrustedProviderApproval")
    if trusted_approval_resolver is not None and not callable(trusted_approval_resolver):
        raise TypeError("trusted_approval_resolver must be callable")
    budget_dependencies = (budget_ledger, quote_resolver, settlement_resolver)
    budget_configured = all(item is not None for item in budget_dependencies)
    if any(item is not None for item in budget_dependencies) and not budget_configured:
        raise ValueError("budget_ledger, quote_resolver, and settlement_resolver must be supplied together")
    registry = provider_registry if provider_registry is not None else ProviderRegistry()
    if not isinstance(registry, ProviderRegistry):
        raise TypeError("provider_registry must be a ProviderRegistry")
    capability = registry.get(provider)
    paid_provider = capability is not None and capability.requires_budget
    free_only_provider = capability is not None and capability.billing_mode == "free_only"
    if (paid_provider or (trusted_approval is not None and trusted_approval.allow_paid_calls)
            or (trusted_approval_resolver is not None and not free_only_provider)) and not budget_configured:
        raise ValueError("model workers with paid-provider authorization require budget enforcement")
    if paid_provider and trusted_approval is None and trusted_approval_resolver is None:
        raise ValueError("paid model workers require trusted task approval")
    if paid_provider and trusted_approval is not None and (
        not trusted_approval.allow_paid_calls or provider not in trusted_approval.allowed_providers
    ):
        raise ValueError("trusted approval must allow the worker's declared provider")
    if free_only_provider and trusted_approval is not None and (
        not trusted_approval.allow_free_calls or provider not in trusted_approval.allowed_providers
    ):
        raise ValueError("trusted approval must allow free calls for the worker's declared provider")
    if free_only_provider and trusted_approval is None and trusted_approval_resolver is None:
        raise ValueError("free-only model workers require trusted free-call approval")
    if gateway is None:
        gateway = OllamaGateway() if provider == "ollama" else ModelGateway()
    provider_gateways = {"ollama": gateway if provider == "ollama" else OllamaGateway()}
    handler = create_model_task_handler(
        gateway,
        default_provider=provider,
        allow_paid_calls=trusted_approval is not None or trusted_approval_resolver is not None,
        trusted_approval=trusted_approval,
        trusted_approval_resolver=trusted_approval_resolver,
        provider_registry=registry,
        provider_gateways=provider_gateways,
        usage_ledger=usage_ledger,
    )
    dependencies = (budget_ledger, quote_resolver, settlement_resolver)
    if any(item is not None for item in dependencies):
        if not all(item is not None for item in dependencies):
            raise ValueError("budget_ledger, quote_resolver, and settlement_resolver must be supplied together")
        handler = create_budgeted_model_task_handler(
            handler,
            ledger=budget_ledger,
            provider_registry=registry,
            trusted_approval=trusted_approval,
            trusted_approval_resolver=trusted_approval_resolver,
            quote_resolver=quote_resolver,
            settlement_resolver=settlement_resolver,
        )
    return handler


def _skill_worker_binding_fields(skill: Any, workforce_binding: Any = None) -> dict[str, Any]:
    """Return the trusted logical identity fields for one built-in skill worker."""
    return {
        "worker_id": (
            workforce_binding.worker_id if workforce_binding is not None
            else skill.worker_id
        ),
        "workforce_proposal_id": (
            workforce_binding.proposal_id if workforce_binding is not None else None
        ),
    }


def build_default_service(
    *,
    budget_ledger: BudgetLedgerBackend | None = None,
    quote_resolver: Any | None = None,
    settlement_resolver: Any | None = None,
    trusted_approval_resolver: Callable[[Any], TrustedProviderApproval | None] | None = None,
    additional_workers: list[tuple[WorkerDefinition, Callable[[dict[str, Any], Any], Any]]]
        | tuple[tuple[WorkerDefinition, Callable[[dict[str, Any], Any], Any]], ...] = (),
) -> WorkerService:
    """Build a safe worker; paid providers require explicit opt-in.

    Trusted paid approval is accepted only when all three budget dependencies are supplied.
    The ledger must already contain the relevant project/run budgets, while the
    resolver callbacks must be trusted application dependencies backed by
    verified quote and billing sources. No price is inferred from task payloads.
    """
    if not isinstance(additional_workers, (list, tuple)):
        raise TypeError("additional_workers must be a list or tuple of (WorkerDefinition, handler) pairs")
    if any(not isinstance(item, (list, tuple)) or len(item) != 2
           or not isinstance(item[0], WorkerDefinition) or not callable(item[1])
           for item in additional_workers):
        raise TypeError("each additional worker must contain a WorkerDefinition and trusted callable handler")
    database_path = os.getenv("GEOLINK_DB_PATH", "data/geolink_jobs.sqlite3").strip()
    usage_path = os.getenv("GEOLINK_USAGE_DB_PATH", "data/geolink_usage.sqlite3").strip()
    usage_backend = os.getenv("GEOLINK_USAGE_BACKEND", "sqlite").strip().lower()
    usage_database_url = (
        os.getenv("GEOLINK_USAGE_DATABASE_URL", "").strip()
        or os.getenv("GEOLINK_DATABASE_URL", "").strip()
    )
    if usage_backend not in {"sqlite", "postgresql"}:
        raise ValueError("GEOLINK_USAGE_BACKEND must be sqlite or postgresql")
    if usage_backend == "postgresql" and not usage_database_url:
        raise ValueError(
            "GEOLINK_USAGE_DATABASE_URL or GEOLINK_DATABASE_URL is required for PostgreSQL usage mode"
        )
    worker_id = os.getenv("GEOLINK_WORKER_ID", "geolink-model-worker").strip()
    if os.getenv("GEOLINK_WORKER_ID_SUFFIX_HOSTNAME", "").strip().lower() in {"1", "true", "yes"}:
        worker_id = f"{worker_id}-{socket.gethostname()}"
    if not worker_id or len(worker_id) > 120:
        raise ValueError("resolved worker identity must contain 1-120 characters")
    provider = os.getenv("GEOLINK_WORKER_PROVIDER", "mock").strip().lower()
    queue_backend = os.getenv("GEOLINK_QUEUE_BACKEND", "sqlite").strip().lower()
    portable_context_enabled = os.getenv(
        "GEOLINK_PORTABLE_SKILL_CONTEXT_ENABLED", ""
    ).strip().lower() in {"1", "true", "yes"}
    portable_database_url = os.getenv("GEOLINK_DATABASE_URL", "").strip()
    evaluation_enabled = os.getenv("GEOLINK_AGENT_EVALUATION_ENABLED", "").strip().lower() in {
        "1", "true", "yes",
    }
    if evaluation_enabled and (queue_backend != "postgresql" or not portable_database_url):
        raise ValueError(
            "agent evaluation telemetry requires GEOLINK_QUEUE_BACKEND=postgresql "
            "and GEOLINK_DATABASE_URL"
        )
    if portable_context_enabled and (
        queue_backend != "postgresql"
        or os.getenv("GEOLINK_APPROVAL_BACKEND", "sqlite").strip().lower() != "postgresql"
        or not portable_database_url
    ):
        raise ValueError(
            "portable skill context requires PostgreSQL queue, "
            "GEOLINK_APPROVAL_BACKEND=postgresql, and GEOLINK_DATABASE_URL"
        )
    presence_enabled = os.getenv("GEOLINK_WORKER_PRESENCE_ENABLED", "").strip().lower() in {
        "1", "true", "yes",
    }
    if presence_enabled and queue_backend != "postgresql":
        raise ValueError("durable worker presence requires the shared PostgreSQL queue")
    allow_mock_cloud_tasks = os.getenv("GEOLINK_ALLOW_MOCK_CLOUD_TASKS", "").strip().lower() in {
        "1", "true", "yes",
    }
    if queue_backend == "postgresql" and provider in {"mock", "local", "offline"} and not allow_mock_cloud_tasks:
        raise ValueError(
            "mock workers cannot claim a shared PostgreSQL queue unless "
            "GEOLINK_ALLOW_MOCK_CLOUD_TASKS=true is explicitly set for a dedicated mock/test queue"
        )
    approval_backend = os.getenv("GEOLINK_PROVIDER_APPROVAL_BACKEND", "none").strip().lower()
    if approval_backend not in {"none", "postgresql"}:
        raise ValueError("GEOLINK_PROVIDER_APPROVAL_BACKEND must be none or postgresql")
    approval_store = None
    if approval_backend == "postgresql":
        if trusted_approval_resolver is not None:
            raise ValueError("configure either GEOLINK_PROVIDER_APPROVAL_BACKEND or an injected resolver, not both")
        if queue_backend != "postgresql" or provider != "openrouter":
            raise ValueError(
                "PostgreSQL provider approvals currently require a PostgreSQL queue and "
                "the free-only OpenRouter worker; paid providers require the budgeted worker integration"
            )
        if (
            os.getenv("GEOLINK_ALLOW_PAID_CALLS", "").strip().lower() in {"1", "true", "yes"}
            or os.getenv("GEOLINK_ALLOW_FREE_CALLS", "").strip().lower() in {"1", "true", "yes"}
        ):
            raise ValueError(
                "database-backed provider approvals are task-scoped; leave environment approval flags false"
            )
        database_url = os.getenv("GEOLINK_DATABASE_URL", "").strip()
        if not database_url:
            raise ValueError("GEOLINK_DATABASE_URL is required for PostgreSQL provider approvals")
        if not os.getenv("OPENROUTER_API_KEY", "").strip():
            raise ValueError("OPENROUTER_API_KEY is required for the free-only OpenRouter worker")
        from postgres_provider_approval_store import PostgreSQLProviderApprovalStore
        approval_store = PostgreSQLProviderApprovalStore(database_url, initialize=False)
        trusted_approval_resolver = approval_store.resolve_for_task
    # Paid routing is authorized only by an explicit deployment-injected approval
    # record with a non-empty allowlist; a boolean environment flag is insufficient.
    allow_paid_requested = os.getenv("GEOLINK_ALLOW_PAID_CALLS", "").strip().lower() in {
        "1", "true", "yes",
    }
    allow_free_requested = os.getenv("GEOLINK_ALLOW_FREE_CALLS", "").strip().lower() in {
        "1", "true", "yes",
    }
    approved_by = os.getenv("GEOLINK_PROVIDER_APPROVED_BY", "").strip()
    approval_task_id = os.getenv("GEOLINK_PROVIDER_APPROVAL_TASK_ID", "").strip()
    approval_id = os.getenv("GEOLINK_PROVIDER_APPROVAL_ID", "").strip()
    allowed_providers = frozenset(
        item.strip().lower()
        for item in os.getenv("GEOLINK_APPROVED_PROVIDERS", "").split(",")
        if item.strip()
    )
    allowed_models = frozenset(
        item.strip()
        for item in os.getenv("GEOLINK_APPROVED_MODELS", "").split(",")
        if item.strip()
    )
    trusted_approval = None
    if trusted_approval_resolver is not None and not callable(trusted_approval_resolver):
        raise TypeError("trusted_approval_resolver must be callable")
    if trusted_approval_resolver is not None and (allow_paid_requested or allow_free_requested):
        raise ValueError("use either environment approval or trusted_approval_resolver, not both")
    if (allow_paid_requested or allow_free_requested) and approved_by and approval_id and approval_task_id and allowed_providers:
        trusted_approval = TrustedProviderApproval(
            approval_id=approval_id,
            task_id=approval_task_id,
            approved_by=approved_by,
            allowed_providers=allowed_providers,
            allow_paid_calls=allow_paid_requested,
            allowed_models=allowed_models,
            allow_free_calls=allow_free_requested,
        )

    # Validate the complete budget configuration before constructing gateways,
    # opening SQLite databases, or creating any runtime resources.
    budget_dependencies = (budget_ledger, quote_resolver, settlement_resolver)
    if any(item is not None for item in budget_dependencies) and not all(
        item is not None for item in budget_dependencies
    ):
        raise ValueError("budget_ledger, quote_resolver, and settlement_resolver must be supplied together")
    if budget_ledger is not None and trusted_approval is None and trusted_approval_resolver is None:
        raise ValueError("budgeted paid execution requires trusted provider approval or resolver")
    if (
        (trusted_approval is not None and trusted_approval.allow_paid_calls)
        or (trusted_approval_resolver is not None and allow_paid_requested)
    ) and budget_ledger is None:
        raise ValueError("trusted paid model execution requires budget_ledger, quote_resolver, and settlement_resolver")
    if budget_ledger is not None:
        required_ledger_methods = ("configure_budget", "reserve", "settle", "release", "summary")
        if any(not callable(getattr(budget_ledger, name, None)) for name in required_ledger_methods):
            raise TypeError("budget_ledger must implement the BudgetLedgerBackend contract")
        if not callable(quote_resolver) or not callable(settlement_resolver):
            raise TypeError("trusted quote and settlement resolvers must be callable")

    # Ollama is a separate, explicit local provider. Its gateway rejects non-loopback
    # endpoints and never falls back to a paid/cloud provider when unavailable.
    if provider == "ollama":
        gateway: Any = OllamaGateway()
    elif provider in {"mock", "local", "offline"} or provider in SUPPORTED_MODEL_PROVIDERS:
        gateway = ModelGateway()
    else:
        raise ValueError("GEOLINK_WORKER_PROVIDER is not a supported provider")

    # Keep Ollama available as an explicitly selected local adapter even when the
    # worker's default provider is mock or a cloud model. Never substitute a cloud
    # gateway when the local adapter is selected.
    provider_gateways = {"ollama": gateway if provider == "ollama" else OllamaGateway()}

    if queue_backend == "postgresql" and provider == "openrouter" and approval_backend != "postgresql":
        raise ValueError(
            "shared PostgreSQL OpenRouter workers require task-scoped PostgreSQL approvals"
        )
    provider_approval_active = (
        queue_backend == "postgresql" and provider == "openrouter" and approval_backend == "postgresql"
    )
    generic_task_type = "ai.task.approved.openrouter" if provider_approval_active else "ai.task"

    # Runtime persistence is initialized only after all deployment policy checks pass.
    queue = create_queue_from_environment(database_path=database_path)
    try:
        usage_ledger = (
            PostgreSQLUsageLedger(usage_database_url)
            if usage_backend == "postgresql"
            else UsageLedger(usage_path)
        )
    except Exception:
        queue.close()
        raise
    evaluation_ledger = None
    if evaluation_enabled:
        from postgres_agent_evaluation import PostgreSQLAgentEvaluationLedger
        evaluation_ledger = PostgreSQLAgentEvaluationLedger(portable_database_url)
    if approval_store is not None:
        # Expired/revoked approvals must not leave jobs on the claimable provider route.
        for expired_task_id in approval_store.list_unusable_task_ids(limit=1000):
            queue.revoke_task_for_provider_approval(expired_task_id, provider="openrouter")
    # Skill definitions are trusted application metadata; model and web outputs cannot
    # register handlers or alter provider permissions. Portable skill context is an
    # explicit PostgreSQL-only opt-in and never grants tools or executes skill code.
    portable_skill_context_resolver = None
    portable_skill_catalog = None
    portable_approval_store = None
    execution_evidence_store = None
    if portable_context_enabled:
        if not hasattr(queue, "engine"):
            raise ValueError("portable skill context requires a PostgreSQL queue engine")
        from postgres_portable_skill_catalog import (
            PostgreSQLPortableSkillCatalog,
            PostgreSQLPortableSkillLifecycle,
        )
        skill_registry = SkillRegistry()
        portable_skill_catalog = PostgreSQLPortableSkillCatalog(portable_database_url, engine=queue.engine)
        portable_skill_catalog.list(status="approved_for_context", limit=1)
        portable_skill_lifecycle = PostgreSQLPortableSkillLifecycle(
            skill_registry, portable_skill_catalog,
        )
        portable_skill_context_resolver = ApprovedPortableSkillContext(
            portable_skill_lifecycle,
        )
        from model_skill_execution_evidence import ModelSkillExecutionEvidenceStore
        execution_evidence_store = ModelSkillExecutionEvidenceStore(
            portable_database_url, engine=queue.engine,
        )
        portable_approval_store = skill_registry.approval_service.store
    else:
        skill_registry = SkillRegistry()

    proposal_bindings = {}
    if provider_approval_active and queue_backend == "postgresql":
        if not hasattr(queue, "engine"):
            raise ValueError("proposal-bound skill resolution requires the shared PostgreSQL queue")
        from workforce_worker_bindings import (
            resolve_active_proposal_bindings,
            worker_code_fingerprint,
        )
        proposal_bindings = resolve_active_proposal_bindings(
            queue.engine,
            code_fingerprint=worker_code_fingerprint(),
            registry=skill_registry,
        )

    registry = WorkerRegistry()
    provider_registry = ProviderRegistry()
    handler = create_model_task_handler(
        gateway,
        default_provider=provider,
        allow_paid_calls=trusted_approval is not None or trusted_approval_resolver is not None,
        trusted_approval=trusted_approval,
        trusted_approval_resolver=trusted_approval_resolver,
        provider_registry=provider_registry,
        provider_gateways=provider_gateways,
        usage_ledger=usage_ledger,
        system_prompt_resolver=portable_skill_context_resolver,
        execution_evidence_store=execution_evidence_store,
    )
    if budget_ledger is not None:
        handler = create_budgeted_model_task_handler(
            handler,
            ledger=budget_ledger,
            provider_registry=provider_registry,
            trusted_approval=trusted_approval,
            trusted_approval_resolver=trusted_approval_resolver,
            quote_resolver=quote_resolver,
            settlement_resolver=settlement_resolver,
        )
    main_definition = WorkerDefinition(
        worker_id=worker_id,
        name="GeoLink model task worker",
        role="general",
        task_types=(generic_task_type,),
        capabilities=("provider-neutral-model-task", "durable-queue"),
        model_provider=provider,
    )
    registry.register(main_definition, handler)
    registered_definitions = [main_definition]

    skill_roles = {
        "planner": "planner", "researcher": "researcher", "coder": "coder",
        "tester": "tester", "reviewer": "reviewer", "architect": "architect",
        "integrator": "integrator", "diagnostician": "diagnostician",
        "ui_builder": "ui_builder",
    }
    for skill_metadata in skill_registry.list_skills():
        skill = skill_registry.get(skill_metadata["skill_id"])
        if skill is None:
            continue
        specialist_task_type = (
            "ai.task.approved.openrouter" + skill.task_type[len("ai.task"):]
            if provider_approval_active else skill.task_type
        )
        workforce_binding = proposal_bindings.get(skill.skill_id)
        if workforce_binding is not None and (
            not evaluation_enabled or not presence_enabled or approval_backend != "postgresql"
        ):
            logging.getLogger(__name__).warning(
                "proposal-bound skill %s is not registered because durable evaluation, "
                "presence, and exact task approvals are not all enabled",
                skill.skill_id,
            )
            continue
        definition = WorkerDefinition(
            **_skill_worker_binding_fields(skill, workforce_binding),
            name=skill.name,
            role=skill_roles.get(skill.role, "general"),
            task_types=(specialist_task_type,),
            capabilities=("specialist-skill", skill.skill_id, "task-scoped-provider-policy"),
            model_provider=provider,
        )
        specialist_handler = create_model_task_handler(
            gateway,
            default_provider=provider,
            system_prompt=skill.system_guidance,
            allow_paid_calls=trusted_approval is not None or trusted_approval_resolver is not None,
            trusted_approval=trusted_approval,
            trusted_approval_resolver=trusted_approval_resolver,
            provider_registry=provider_registry,
            provider_gateways=provider_gateways,
            usage_ledger=usage_ledger,
            system_prompt_resolver=portable_skill_context_resolver,
            execution_evidence_store=execution_evidence_store,
        )
        if budget_ledger is not None:
            specialist_handler = create_budgeted_model_task_handler(
                specialist_handler,
                ledger=budget_ledger,
                provider_registry=provider_registry,
                trusted_approval=trusted_approval,
                trusted_approval_resolver=trusted_approval_resolver,
                quote_resolver=quote_resolver,
                settlement_resolver=settlement_resolver,
            )
        if skill.skill_id in {"research", "model_intelligence"}:
            knowledge_store = (
                ModelKnowledgeStore(queue.engine)
                if skill.skill_id == "model_intelligence" and hasattr(queue, "engine")
                else None
            )
            specialist_handler = create_research_task_handler(
                specialist_handler, knowledge_store=knowledge_store,
            )
        registry.register(definition, specialist_handler)
        registered_definitions.append(definition)

    for definition, trusted_handler in additional_workers:
        registry.register(definition, trusted_handler)
        registered_definitions.append(definition)

    presence_store = None
    presence_identity = None
    presence_interval_seconds = 30.0
    presence_lease_seconds = 90
    if presence_enabled:
        presence_interval_seconds = float(os.getenv("GEOLINK_WORKER_HEARTBEAT_INTERVAL_SECONDS", "30"))
        presence_lease_seconds = int(os.getenv("GEOLINK_WORKER_PRESENCE_LEASE_SECONDS", "90"))
        database_url = os.getenv("GEOLINK_DATABASE_URL", "").strip()
        if not database_url:
            raise ValueError("GEOLINK_DATABASE_URL is required for durable worker presence")
        from postgres_worker_presence import PostgreSQLWorkerPresenceStore
        presence_store = PostgreSQLWorkerPresenceStore(database_url)
        definitions = registered_definitions
        presence_identity = {
            "worker_id": worker_id,
            "hostname": socket.gethostname(),
            "role": main_definition.role,
            "model_provider": provider,
            "task_types": tuple(sorted({task for item in definitions for task in item.task_types})),
            "capabilities": tuple(sorted({cap for item in definitions for cap in item.capabilities})),
        }

    closable_resources = tuple(
        resource for resource in (
            usage_ledger, budget_ledger, approval_store, presence_store, portable_approval_store,
            evaluation_ledger,
        ) if resource is not None
    )
    readiness_gate = None
    proposal_bound_definitions = [
        item for item in registered_definitions
        if item.workforce_proposal_id is not None
    ]
    if proposal_bound_definitions:
        if queue_backend != "postgresql" or not hasattr(queue, "engine"):
            raise ValueError("proposal-bound workforce workers require the shared PostgreSQL queue")
        if not presence_enabled:
            raise ValueError("proposal-bound workforce workers require durable worker presence")
        if not evaluation_enabled:
            raise ValueError("proposal-bound workforce workers require verified evaluation telemetry")
        if approval_backend != "postgresql":
            raise ValueError("proposal-bound workforce workers require exact PostgreSQL task approvals")
        if any(item.model_provider.strip().lower() != "openrouter" for item in proposal_bound_definitions):
            raise ValueError("proposal-bound workforce workers currently require the free-only OpenRouter route")
        from postgres_workforce_readiness import PostgreSQLWorkforceReadinessAdapters
        from workforce_lifecycle import WorkforceLifecycleStore
        lifecycle_store = WorkforceLifecycleStore(queue.engine)
        readiness_adapters = PostgreSQLWorkforceReadinessAdapters(queue.engine, lifecycle_store)
        readiness_gate = readiness_adapters.create_gate(registry)

    return WorkerService(
        WorkerDispatcher(queue, registry, readiness_gate=readiness_gate), worker_id,
        resources_to_close=closable_resources,
        evaluation_ledger=evaluation_ledger,
        presence_store=presence_store,
        presence_identity=presence_identity,
        presence_interval_seconds=presence_interval_seconds,
        presence_lease_seconds=presence_lease_seconds,
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run a durable GeoLink background worker.")
    parser.add_argument("--max-tasks", type=int, default=None,
                        help="Stop after processing this many tasks (default: run continuously).")
    parser.add_argument("--max-runtime-seconds", type=float, default=None,
                        help="Stop after this bounded runtime (1-21600 seconds).")
    parser.add_argument("--concurrency", type=int, default=None,
                        help="Number of bounded worker loops (1-32; defaults to GEOLINK_WORKER_CONCURRENCY).")
    args = parser.parse_args(argv)
    service = build_default_service()
    try:
        concurrency = (
            args.concurrency if args.concurrency is not None
            else int(os.getenv("GEOLINK_WORKER_CONCURRENCY", "1"))
        )
    except ValueError as exc:
        raise ValueError("GEOLINK_WORKER_CONCURRENCY must be an integer from 1 to 32") from exc
    fleet = WorkerFleet(service, concurrency=concurrency)

    def stop_service(_signum: int, _frame: Any) -> None:
        fleet.request_stop()

    signal.signal(signal.SIGTERM, stop_service)
    signal.signal(signal.SIGINT, stop_service)
    try:
        stats = fleet.run_forever(
            max_tasks_per_worker=args.max_tasks,
            max_runtime_seconds=args.max_runtime_seconds,
        )
    finally:
        fleet.close()
    print(
        "GeoLink worker stopped: "
        f"reason={stats['stop_reason']} "
        f"completed={stats['jobs_completed']} "
        f"failed={stats['jobs_failed']} "
        f"lease_lost={stats['jobs_lease_lost']} "
        f"dispatch_errors={stats['dispatch_errors']} "
        f"concurrency={stats['concurrency']}"
    )


if __name__ == "__main__":
    main()
