from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4

from governance import GovernanceManager
from skill_registry import SkillRegistry


class EvolutionManager:
    """
    يدير حلقات التحسين الذاتي المنضبط (Controlled Self-Improvement) وتقييم المقترحات
    في بيئة معزولة مع تسجيل التدقيق وطلب الموافقة البشرية قبل الترقية.
    """

    def __init__(
        self,
        registry: SkillRegistry,
        governance: Optional[GovernanceManager] = None,
        proposals_file: str = "workspace_data/evolution_proposals.json",
    ):
        self.registry = registry
        self.governance = governance or registry.governance
        self.proposals_file = Path(proposals_file)
        self.proposals_file.parent.mkdir(parents=True, exist_ok=True)
        if not self.proposals_file.exists():
            self._save_proposals([])

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).isoformat()

    def _load_proposals(self) -> List[Dict[str, Any]]:
        try:
            raw = json.loads(self.proposals_file.read_text(encoding="utf-8"))
            return raw if isinstance(raw, list) else []
        except Exception:
            return []

    def _save_proposals(self, items: List[Dict[str, Any]]) -> None:
        tmp = self.proposals_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.proposals_file)

    def propose_and_sandbox_skill(
        self,
        skill_name: str,
        func_name: str,
        python_code: str,
        roles: Optional[List[str]] = None,
        description: str = "",
        rationale: str = "",
        test_cases: Optional[List[Dict[str, Any]]] = None,
        actor_role: str = "coder",
    ) -> Dict[str, Any]:
        """
        يختبر مقترح مهارة في بيئة العزل (Sandbox)، يقيّم جاهزيته، ويسجّل طلب موافقة بشرية
        إذا نجحت المحاكاة الأمنية والوظيفية.
        """
        stage_res = self.registry.stage_skill(
            skill_name=skill_name,
            func_name=func_name,
            python_code=python_code,
            roles=roles,
            description=description,
            source="self_evolution_proposal",
            license_name="internal-project",
            test_cases=test_cases,
            actor_role=actor_role,
        )

        staged_info = stage_res.get("staged_skill") or {}
        sim = staged_info.get("simulation") or {}
        sandbox_ok = bool(stage_res.get("ok") and staged_info.get("sandbox_passed"))

        score = 0.0
        if stage_res.get("ok"):
            score += 40.0
        if sandbox_ok:
            score += 40.0
        if (rationale or "").strip():
            score += 20.0

        approval_req: Optional[Dict[str, Any]] = None
        status = "rejected_in_sandbox"
        if sandbox_ok:
            status = "awaiting_human_approval"
            approval_req = self.governance.request_human_approval(
                action="promote_skill",
                target=staged_info.get("name", skill_name),
                requested_by_role=actor_role,
                reason=rationale.strip()
                or f"اعتماد مقترح تطوير المهارة '{staged_info.get('name', skill_name)}' بعد نجاح العزل.",
                payload={"skill_name": staged_info.get("name", skill_name), "score": score},
            )

        proposal: Dict[str, Any] = {
            "id": uuid4().hex[:10],
            "created_at": self._now_iso(),
            "updated_at": self._now_iso(),
            "skill_name": staged_info.get("name", skill_name),
            "func_name": func_name,
            "roles": roles or ["general"],
            "description": description.strip(),
            "rationale": rationale.strip(),
            "status": status,
            "evaluation_score": round(score, 2),
            "sandbox_passed": sandbox_ok,
            "simulation_summary": {
                "passed_cases": sim.get("passed_cases", 0),
                "total_cases": sim.get("total_cases", 0),
            },
            "error": stage_res.get("error"),
            "approval_id": approval_req.get("id") if approval_req else None,
        }

        items = self._load_proposals()
        items.append(proposal)
        self._save_proposals(items[-300:])

        self.governance.log_audit(
            actor_role=actor_role,
            action="propose_skill_evolution",
            status=status,
            target=proposal["skill_name"],
            details={
                "proposal_id": proposal["id"],
                "evaluation_score": proposal["evaluation_score"],
                "approval_id": proposal["approval_id"],
            },
            requires_approval=sandbox_ok,
        )

        return {"ok": True, "proposal": proposal, "stage_result": stage_res}

    def list_proposals(self, limit: int = 20) -> List[Dict[str, Any]]:
        items = self._load_proposals()
        safe_limit = max(1, min(int(limit or 20), 100))
        return list(reversed(items[-safe_limit:]))
