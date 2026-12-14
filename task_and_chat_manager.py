from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4

from governance import GovernanceManager


class WorkspaceStore:
    """
    يدير المحادثات والمهام طويلة الأمد عبر ملفات JSON خفيفة دون قاعدة بيانات داخلية،
    مع دعم التنفيذ الموثوق المستمر (Durable Execution) وسجل التدقيق.
    """

    def __init__(
        self,
        base_dir: str = "workspace_data",
        governance: Optional[GovernanceManager] = None,
    ):
        self.base_path = Path(base_dir)
        self.chats_dir = self.base_path / "chats"
        self.jobs_dir = self.base_path / "jobs"
        self.chats_dir.mkdir(parents=True, exist_ok=True)
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.governance = governance or GovernanceManager(base_dir=str(self.base_path))

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _read_json(path: Path) -> Optional[Dict[str, Any]]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    @staticmethod
    def _write_json(path: Path, data: Dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_suffix(f"{path.suffix}.tmp")
        tmp_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp_path.replace(path)

    # --- إدارة المحادثات ---

    def create_chat(self, title: str = "محادثة جديدة", mode: str = "متكيف") -> Dict[str, Any]:
        chat_id = uuid4().hex[:10]
        now = self._now_iso()
        chat_obj: Dict[str, Any] = {
            "id": chat_id,
            "title": title.strip() or "محادثة جديدة",
            "mode": mode,
            "role": "general",
            "created_at": now,
            "updated_at": now,
            "messages": [],
        }
        self.save_chat(chat_obj)
        self.governance.log_audit(
            actor_role=chat_obj["role"],
            action="create_chat",
            status="ok",
            target=chat_id,
            details={"title": chat_obj["title"], "mode": mode},
        )
        return chat_obj

    def load_chat(self, chat_id: str) -> Optional[Dict[str, Any]]:
        if not chat_id:
            return None
        path = self.chats_dir / f"{chat_id}.json"
        if not path.exists():
            return None
        return self._read_json(path)

    def save_chat(self, chat_obj: Dict[str, Any]) -> None:
        chat_id = str(chat_obj.get("id") or uuid4().hex[:10])
        chat_obj["id"] = chat_id
        chat_obj["updated_at"] = self._now_iso()
        path = self.chats_dir / f"{chat_id}.json"
        self._write_json(path, chat_obj)

    def list_chats(self) -> List[Dict[str, Any]]:
        chats: List[Dict[str, Any]] = []
        for p in self.chats_dir.glob("*.json"):
            obj = self._read_json(p)
            if obj:
                chats.append(
                    {
                        "id": obj.get("id", p.stem),
                        "title": obj.get("title", "محادثة"),
                        "mode": obj.get("mode", "متكيف"),
                        "role": obj.get("role", "general"),
                        "updated_at": obj.get("updated_at", ""),
                    }
                )
        chats.sort(key=lambda x: x.get("updated_at", ""), reverse=True)
        return chats

    def delete_chat(self, chat_id: str, actor_role: str = "general") -> bool:
        if not chat_id:
            return False
        path = self.chats_dir / f"{chat_id}.json"
        if path.exists():
            path.unlink()
            self.governance.log_audit(
                actor_role=actor_role,
                action="delete_chat",
                status="ok",
                target=chat_id,
            )
            return True
        return False

    # --- إدارة المهام طويلة الأمد (Durable Execution) ---

    def create_long_job(
        self,
        goal: str,
        steps: List[str],
        actor_role: str = "general",
    ) -> Dict[str, Any]:
        job_id = uuid4().hex[:10]
        now = self._now_iso()
        clean_steps = [s.strip() for s in steps if isinstance(s, str) and s.strip()]
        job_obj: Dict[str, Any] = {
            "id": job_id,
            "goal": goal.strip(),
            "status": "running",
            "current_step_index": 0,
            "checkpoint_index": -1,
            "created_at": now,
            "updated_at": now,
            "last_resumed_at": None,
            "steps": [
                {
                    "index": idx,
                    "title": title,
                    "idempotency_key": f"{job_id}:step:{idx}",
                    "done": False,
                    "attempts": 0,
                    "output": None,
                    "last_error": None,
                    "completed_at": None,
                }
                for idx, title in enumerate(clean_steps)
            ],
        }
        self._write_json(self.jobs_dir / f"{job_id}.json", job_obj)
        self.governance.log_audit(
            actor_role=actor_role,
            action="create_long_job",
            status="ok",
            target=job_id,
            details={"goal": job_obj["goal"], "step_count": len(clean_steps)},
        )
        return job_obj

    def load_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        if not job_id:
            return None
        path = self.jobs_dir / f"{job_id}.json"
        if not path.exists():
            return None
        return self._read_json(path)

    def list_jobs(self) -> List[Dict[str, Any]]:
        jobs: List[Dict[str, Any]] = []
        for p in self.jobs_dir.glob("*.json"):
            obj = self._read_json(p)
            if obj:
                jobs.append(obj)
        jobs.sort(key=lambda x: x.get("updated_at", ""), reverse=True)
        return jobs

    def resume_job(self, job_id: str, actor_role: str = "general") -> Optional[Dict[str, Any]]:
        """يستأنف مهمة متوقفة أو منقطعة من أول خطوة غير مكتملة دون تكرار الخطوات المنجزة."""
        job = self.load_job(job_id)
        if not job:
            return None

        steps = job.get("steps", [])
        next_undone = next((i for i, st in enumerate(steps) if not st.get("done")), None)
        now = self._now_iso()
        job["updated_at"] = now
        job["last_resumed_at"] = now

        if next_undone is None:
            job["current_step_index"] = len(steps)
            job["status"] = "completed"
        else:
            job["current_step_index"] = next_undone
            job["status"] = "running"

        self._write_json(self.jobs_dir / f"{job_id}.json", job)
        self.governance.log_audit(
            actor_role=actor_role,
            action="resume_job",
            status="ok",
            target=job_id,
            details={
                "status": job["status"],
                "current_step_index": job["current_step_index"],
            },
        )
        return job

    def mark_step_result(
        self,
        job_id: str,
        step_index: int,
        output: Any,
        actor_role: str = "general",
        force_rerun: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """يسجّل نتيجة خطوة بشكل آمن ضد التكرار (Idempotent) ويحدّث نقطة التقدم."""
        job = self.load_job(job_id)
        if not job:
            return None

        steps = job.get("steps", [])
        if not (0 <= step_index < len(steps)):
            return job

        step = steps[step_index]
        if step.get("done") and not force_rerun:
            self.governance.log_audit(
                actor_role=actor_role,
                action="skip_completed_step",
                status="skipped_idempotent",
                target=job_id,
                details={
                    "step_index": step_index,
                    "idempotency_key": step.get("idempotency_key"),
                },
            )
            return job

        step["attempts"] = int(step.get("attempts") or 0) + 1
        step["done"] = True
        step["output"] = output
        step["last_error"] = None
        step["completed_at"] = self._now_iso()
        job["checkpoint_index"] = step_index

        next_undone = next((i for i, st in enumerate(steps) if not st.get("done")), None)
        job["updated_at"] = self._now_iso()

        if next_undone is None:
            job["current_step_index"] = len(steps)
            job["status"] = "completed"
        else:
            job["current_step_index"] = next_undone
            job["status"] = "running"

        self._write_json(self.jobs_dir / f"{job_id}.json", job)
        self.governance.log_audit(
            actor_role=actor_role,
            action="complete_job_step",
            status="ok",
            target=job_id,
            details={
                "step_index": step_index,
                "attempts": step["attempts"],
                "job_status": job["status"],
            },
        )
        return job
