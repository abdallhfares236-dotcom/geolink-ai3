from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4


ROLE_PERMISSIONS: Dict[str, set[str]] = {
    "general": {"read", "plan", "execute_safe", "propose_change"},
    "researcher": {"read", "plan", "execute_safe"},
    "coder": {"read", "plan", "execute_safe", "propose_change", "run_sandbox"},
    "ui_builder": {"read", "plan", "execute_safe", "propose_change"},
    "tester": {"read", "plan", "execute_safe", "verify", "run_sandbox"},
    "admin": {"read", "plan", "execute_safe", "verify", "run_sandbox", "propose_change", "approve_sensitive"},
}

SENSITIVE_ACTIONS: set[str] = {
    "delete_chat",
    "modify_skill",
    "promote_skill",
    "change_system_policy",
    "external_write",
    "destructive_command",
}


class GovernanceManager:
    """
    يدير الصلاحيات (RBAC)، وسجل التدقيق (Audit Log)، والموافقات البشرية (Human-in-the-Loop)
    عبر ملفات JSON خفيفة ضمن workspace_data.
    """

    def __init__(self, base_dir: str = "workspace_data"):
        self.base_path = Path(base_dir)
        self.base_path.mkdir(parents=True, exist_ok=True)
        self.audit_file = self.base_path / "audit_log.json"
        self.approvals_file = self.base_path / "approvals.json"
        self._ensure_files()

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).isoformat()

    def _ensure_files(self) -> None:
        if not self.audit_file.exists():
            self._write_json(self.audit_file, {"events": []})
        if not self.approvals_file.exists():
            self._write_json(self.approvals_file, {"requests": []})

    @staticmethod
    def _read_json(path: Path, fallback: Dict[str, Any]) -> Dict[str, Any]:
        try:
            if not path.exists():
                return dict(fallback)
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else dict(fallback)
        except Exception:
            return dict(fallback)

    @staticmethod
    def _write_json(path: Path, data: Dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_suffix(f"{path.suffix}.tmp")
        tmp_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp_path.replace(path)

    def has_permission(self, role: str, permission: str) -> bool:
        clean_role = (role or "general").strip()
        allowed = ROLE_PERMISSIONS.get(clean_role, ROLE_PERMISSIONS["general"])
        return permission in allowed

    def is_sensitive_action(self, action: str) -> bool:
        return (action or "").strip() in SENSITIVE_ACTIONS

    def log_audit(
        self,
        actor_role: str,
        action: str,
        status: str,
        target: str = "",
        details: Optional[Dict[str, Any]] = None,
        requires_approval: bool = False,
    ) -> Dict[str, Any]:
        store = self._read_json(self.audit_file, {"events": []})
        events: List[Dict[str, Any]] = store.get("events") if isinstance(store.get("events"), list) else []

        entry: Dict[str, Any] = {
            "id": uuid4().hex[:12],
            "timestamp": self._now_iso(),
            "actor_role": (actor_role or "general").strip(),
            "action": (action or "").strip(),
            "status": (status or "info").strip(),
            "target": str(target or ""),
            "requires_approval": bool(requires_approval),
            "details": details if isinstance(details, dict) else {},
        }
        events.append(entry)
        store["events"] = events[-2000:]
        self._write_json(self.audit_file, store)
        return entry

    def list_audit_events(self, limit: int = 50) -> List[Dict[str, Any]]:
        store = self._read_json(self.audit_file, {"events": []})
        events = store.get("events") if isinstance(store.get("events"), list) else []
        safe_limit = max(1, min(int(limit or 50), 500))
        return list(reversed(events[-safe_limit:]))

    def request_human_approval(
        self,
        action: str,
        target: str,
        requested_by_role: str,
        reason: str,
        payload: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        store = self._read_json(self.approvals_file, {"requests": []})
        requests: List[Dict[str, Any]] = (
            store.get("requests") if isinstance(store.get("requests"), list) else []
        )

        req_obj: Dict[str, Any] = {
            "id": uuid4().hex[:10],
            "created_at": self._now_iso(),
            "updated_at": self._now_iso(),
            "status": "pending",
            "action": (action or "").strip(),
            "target": str(target or ""),
            "requested_by_role": (requested_by_role or "general").strip(),
            "reason": str(reason or "").strip(),
            "payload": payload if isinstance(payload, dict) else {},
            "decided_by": None,
            "decision_note": "",
        }
        requests.append(req_obj)
        store["requests"] = requests[-500:]
        self._write_json(self.approvals_file, store)

        self.log_audit(
            actor_role=requested_by_role,
            action=action,
            status="pending_approval",
            target=target,
            details={"approval_id": req_obj["id"], "reason": req_obj["reason"]},
            requires_approval=True,
        )
        return req_obj

    def resolve_approval(
        self,
        approval_id: str,
        approved: bool,
        decided_by: str = "human_operator",
        note: str = "",
    ) -> Optional[Dict[str, Any]]:
        store = self._read_json(self.approvals_file, {"requests": []})
        requests = store.get("requests") if isinstance(store.get("requests"), list) else []

        for req in requests:
            if req.get("id") == approval_id:
                req["status"] = "approved" if approved else "rejected"
                req["updated_at"] = self._now_iso()
                req["decided_by"] = decided_by
                req["decision_note"] = note
                self._write_json(self.approvals_file, store)

                self.log_audit(
                    actor_role="admin",
                    action=req.get("action", ""),
                    status=req["status"],
                    target=req.get("target", ""),
                    details={"approval_id": approval_id, "decided_by": decided_by, "note": note},
                    requires_approval=True,
                )
                return req
        return None

    def list_approvals(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        store = self._read_json(self.approvals_file, {"requests": []})
        requests = store.get("requests") if isinstance(store.get("requests"), list) else []
        if status:
            requests = [r for r in requests if r.get("status") == status]
        return list(reversed(requests))
