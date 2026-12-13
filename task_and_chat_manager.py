import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4


class WorkspaceStore:
    """
    يدير المحادثات والمهام طويلة الأمد عبر ملفات JSON خفيفة دون قاعدة بيانات داخلية.
    """

    def __init__(self, base_dir: str = "workspace_data"):
        self.base_path = Path(base_dir)
        self.chats_dir = self.base_path / "chats"
        self.jobs_dir = self.base_path / "jobs"
        self.chats_dir.mkdir(parents=True, exist_ok=True)
        self.jobs_dir.mkdir(parents=True, exist_ok=True)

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
        path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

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

    def delete_chat(self, chat_id: str) -> bool:
        if not chat_id:
            return False
        path = self.chats_dir / f"{chat_id}.json"
        if path.exists():
            path.unlink()
            return True
        return False

    # --- إدارة المهام طويلة الأمد ---

    def create_long_job(self, goal: str, steps: List[str]) -> Dict[str, Any]:
        job_id = uuid4().hex[:10]
        now = self._now_iso()
        clean_steps = [s.strip() for s in steps if isinstance(s, str) and s.strip()]
        job_obj: Dict[str, Any] = {
            "id": job_id,
            "goal": goal.strip(),
            "status": "running",
            "current_step_index": 0,
            "created_at": now,
            "updated_at": now,
            "steps": [
                {
                    "index": idx,
                    "title": title,
                    "done": False,
                    "output": None,
                    "completed_at": None,
                }
                for idx, title in enumerate(clean_steps)
            ],
        }
        self._write_json(self.jobs_dir / f"{job_id}.json", job_obj)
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

    def mark_step_result(self, job_id: str, step_index: int, output: Any) -> Optional[Dict[str, Any]]:
        job = self.load_job(job_id)
        if not job:
            return None

        steps = job.get("steps", [])
        if 0 <= step_index < len(steps):
            steps[step_index]["done"] = True
            steps[step_index]["output"] = output
            steps[step_index]["completed_at"] = self._now_iso()

        next_undone = next((i for i, st in enumerate(steps) if not st.get("done")), None)
        job["updated_at"] = self._now_iso()

        if next_undone is None:
            job["current_step_index"] = len(steps)
            job["status"] = "completed"
        else:
            job["current_step_index"] = next_undone
            job["status"] = "running"

        self._write_json(self.jobs_dir / f"{job_id}.json", job)
        return job
