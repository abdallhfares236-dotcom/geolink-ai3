"""Queue-backed proposer/reviewer/verifier consultation.

Trusted agent callbacks execute only inside registered WorkerDispatcher handlers.
Each opinion is a durable idempotent queue job and can be collected after process
restart by run_id. This module does not create remote agents or bypass worker policy.
"""
from __future__ import annotations

from typing import Any, Callable

from agent_consensus import AgentConsensus, ConsensusError
from agent_team_manager import AgentTeamManager, TeamDefinition, TeamPlanStep
from queue_backend import QueueBackend
from worker_runtime import WorkerDefinition, WorkerRegistry


class DurableConsensusError(RuntimeError):
    pass


class DurableConsensusCoordinator:
    ROLES = ("proposer", "reviewer", "verifier")

    def __init__(self, workers: WorkerRegistry, queue: QueueBackend,
                 agents: dict[str, Callable[[dict[str, Any]], dict[str, Any]]],
                 *, team_id: str = "consensus_team"):
        if not isinstance(workers, WorkerRegistry):
            raise TypeError("workers must be a WorkerRegistry")
        if set(agents) != set(self.ROLES) or any(not callable(fn) for fn in agents.values()):
            raise ValueError("exact proposer/reviewer/verifier trusted callbacks are required")
        self.workers = workers
        self.queue = queue
        self.agents = dict(agents)
        self.team_id = team_id
        worker_ids = []
        for role in self.ROLES:
            worker_id = "consensus-" + role
            task_type = "consensus." + role
            self.workers.register(
                WorkerDefinition(
                    worker_id, role.title() + " consensus worker",
                    {"proposer": "general", "reviewer": "reviewer", "verifier": "tester"}[role],
                    (task_type,), ("structured_review",), "mock",
                ),
                self._handler(role),
            )
            worker_ids.append(worker_id)
        self.team_manager = AgentTeamManager(self.workers, self.queue)
        self.team_manager.register_team(
            TeamDefinition(self.team_id, "Durable consensus team", tuple(worker_ids))
        )

    def _handler(self, role: str):
        def run(payload: dict[str, Any], context: Any) -> dict[str, Any]:
            context.ensure_lease()
            packet = {"proposal": payload["proposal"], "context": payload.get("context", {})}
            opinion = self.agents[role](packet)
            context.ensure_lease()
            # Validate at the worker boundary; invalid output is a failed job.
            parsed = AgentConsensus._opinion(role, opinion)
            return {"role": parsed.role, "decision": parsed.decision,
                    "rationale": parsed.rationale, "evidence": list(parsed.evidence)}
        return run

    def submit(self, run_id: str, proposal: dict[str, Any],
               *, context: dict[str, Any] | None = None) -> dict[str, Any]:
        if not isinstance(proposal, dict) or not isinstance(context or {}, dict):
            raise DurableConsensusError("consensus.invalid_input")
        steps = tuple(
            TeamPlanStep(role, "consensus-" + role, "consensus." + role,
                         {"proposal": proposal, "context": context or {}})
            for role in self.ROLES
        )
        try:
            plan = self.team_manager.create_plan(self.team_id, run_id, steps)
            queued = self.team_manager.enqueue_ready_steps(plan)
        except (TypeError, ValueError) as exc:
            raise DurableConsensusError("consensus.enqueue_failed") from exc
        return {"run_id": run_id, "team_id": self.team_id,
                "jobs": {item["step_id"]: item["job"]["id"] for item in queued},
                "created": {item["step_id"]: item["created"] for item in queued}}

    def collect(self, run_id: str) -> dict[str, Any]:
        opinions = {}
        jobs = {}
        for role in self.ROLES:
            key = f"team:{self.team_id}:{run_id}:{role}"
            job = self.queue.get_by_idempotency_key(key)
            if job is None:
                raise DurableConsensusError("consensus.run_not_found")
            jobs[role] = {"job_id": job["id"], "status": job["status"]}
            if job["status"] != "completed":
                return {"status": "pending", "run_id": run_id, "jobs": jobs}
            result = job.get("result")
            if not isinstance(result, dict):
                raise DurableConsensusError("consensus.invalid_persisted_opinion")
            opinions[role] = result

        protocol = AgentConsensus({role: (lambda packet, item=opinions[role]: item)
                                   for role in self.ROLES})
        outcome = protocol.review({"run_id": run_id, "persisted": True})
        return {"status": outcome["status"], "approved": outcome["approved"],
                "run_id": run_id, "jobs": jobs, "opinions": outcome["opinions"],
                "evidence": outcome["evidence"]}
