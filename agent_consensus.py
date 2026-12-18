"""Auditable multi-agent review protocol with explicit quorum and evidence."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable


class ConsensusError(RuntimeError):
    pass


@dataclass(frozen=True)
class AgentOpinion:
    role: str
    decision: str
    rationale: str
    evidence: tuple[str, ...] = ()


class AgentConsensus:
    """Run proposer/reviewer/verifier and require agreement before adjudication."""

    ROLES = ("proposer", "reviewer", "verifier")

    def __init__(self, agents: dict[str, Callable[[dict[str, Any]], dict[str, Any]]],
                 *, adjudicator: Callable[[dict[str, Any]], dict[str, Any]] | None = None):
        if set(agents) != set(self.ROLES) or any(not callable(fn) for fn in agents.values()):
            raise ValueError("exact proposer, reviewer, and verifier agents are required")
        if adjudicator is not None and not callable(adjudicator):
            raise TypeError("adjudicator must be callable")
        self.agents = dict(agents)
        self.adjudicator = adjudicator

    @staticmethod
    def _opinion(role: str, raw: dict[str, Any]) -> AgentOpinion:
        if not isinstance(raw, dict):
            raise ConsensusError("consensus.invalid_opinion")
        decision = raw.get("decision")
        rationale = raw.get("rationale", "")
        evidence = raw.get("evidence", [])
        if decision not in {"approve", "reject", "revise"}:
            raise ConsensusError("consensus.invalid_decision")
        if not isinstance(rationale, str) or len(rationale) > 8000:
            raise ConsensusError("consensus.invalid_rationale")
        if not isinstance(evidence, list) or len(evidence) > 50 or any(
            not isinstance(item, str) or len(item) > 1000 for item in evidence
        ):
            raise ConsensusError("consensus.invalid_evidence")
        return AgentOpinion(role, decision, rationale, tuple(evidence))

    def review(self, proposal: dict[str, Any], *, context: dict[str, Any] | None = None) -> dict[str, Any]:
        if not isinstance(proposal, dict) or not isinstance(context or {}, dict):
            raise ConsensusError("consensus.invalid_input")
        packet = {"proposal": proposal, "context": context or {}}
        opinions = [self._opinion(role, self.agents[role](packet)) for role in self.ROLES]
        approvals = sum(item.decision == "approve" for item in opinions)
        rejects = sum(item.decision == "reject" for item in opinions)
        if approvals == 3:
            outcome = "approved"
        elif rejects:
            outcome = "rejected"
        elif self.adjudicator:
            decision = self._opinion("adjudicator", self.adjudicator({
                **packet, "opinions": [item.__dict__ for item in opinions]
            }))
            outcome = {"approve": "approved", "reject": "rejected", "revise": "needs_revision"}[decision.decision]
            opinions.append(decision)
        else:
            outcome = "needs_revision"
        return {
            "status": outcome,
            "approved": outcome == "approved",
            "opinions": [item.__dict__ for item in opinions],
            "evidence": sorted({ref for item in opinions for ref in item.evidence}),
        }
