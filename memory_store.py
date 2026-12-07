from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any

from github_self_evolver import GitHubSelfEvolver


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_str(value: Any, max_len: int = 300) -> str:
    if value is None:
        return ""
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", str(value))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:max_len]


class GeoLinkMemoryStore:
    """طبقة الذاكرة والتخزين المنظّم لإدارة المشاريع والخطط وسجل دورات التنفيذ والوكلاء."""

    def __init__(
        self,
        evolver: GitHubSelfEvolver | None = None,
        local_path: str = "state/platform_memory.json",
        repo_path: str = "state/platform_memory.json",
    ) -> None:
        self.evolver = evolver or GitHubSelfEvolver()
        self.local_path = Path(local_path)
        self.repo_path = repo_path

    def _default_state(self) -> dict[str, Any]:
        return {
            "schema_version": "1.1",
            "updated_at": _utc_now_iso(),
            "projects": [],
            "run_history": [],
            "skills_catalog": [],
            "sub_agents": [],
            "episodic_notes": [],
            "metrics": {
                "total_runs": 0,
                "successful_runs": 0,
                "failed_runs": 0,
                "total_skills": 0,
            },
        }

    def _normalize_state(self, raw: Any) -> dict[str, Any]:
        base = self._default_state()
        if not isinstance(raw, dict):
            return base

        base["updated_at"] = _clean_str(raw.get("updated_at") or base["updated_at"], 40)
        if isinstance(raw.get("projects"), list):
            base["projects"] = raw["projects"][-50:]
        if isinstance(raw.get("run_history"), list):
            base["run_history"] = raw["run_history"][-100:]
        if isinstance(raw.get("skills_catalog"), list):
            base["skills_catalog"] = raw["skills_catalog"][-200:]
        if isinstance(raw.get("sub_agents"), list):
            base["sub_agents"] = raw["sub_agents"][-50:]
        if isinstance(raw.get("episodic_notes"), list):
            base["episodic_notes"] = raw["episodic_notes"][-150:]

        metrics = raw.get("metrics") if isinstance(raw.get("metrics"), dict) else {}
        base["metrics"] = {
            "total_runs": int(metrics.get("total_runs", len(base["run_history"]))),
            "successful_runs": int(metrics.get("successful_runs", 0)),
            "failed_runs": int(metrics.get("failed_runs", 0)),
            "total_skills": int(metrics.get("total_skills", len(base["skills_catalog"]))),
        }
        return base

    def load(self, prefer_remote: bool = True) -> dict[str, Any]:
        """تحميل حالة الذاكرة من GitHub (إن وجدت) مع الرجوع للتخزين المحلي عند الحاجة."""
        if prefer_remote and getattr(self.evolver, "is_configured", False):
            try:
                content, _ = self.evolver.read_file(self.repo_path)
                if content.strip():
                    state = self._normalize_state(json.loads(content))
                    self._save_local(state)
                    return state
            except Exception:
                pass

        if self.local_path.exists():
            try:
                raw = json.loads(self.local_path.read_text(encoding="utf-8"))
                return self._normalize_state(raw)
            except Exception:
                pass

        return self._default_state()

    def _save_local(self, state: dict[str, Any]) -> None:
        self.local_path.parent.mkdir(parents=True, exist_ok=True)
        self.local_path.write_text(
            json.dumps(state, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def save(self, state: dict[str, Any], sync_github: bool = True) -> dict[str, Any]:
        """حفظ الذاكرة محلياً ومزامنتها مع GitHub بأمان."""
        normalized = self._normalize_state(state)
        normalized["updated_at"] = _utc_now_iso()
        self._save_local(normalized)

        if not sync_github or not getattr(self.evolver, "is_configured", False):
            return {"ok": True, "synced": False}

        serialized = json.dumps(normalized, ensure_ascii=False, indent=2) + "\n"
        res = self.evolver.update_or_create_file(
            file_path=self.repo_path,
            new_content=serialized,
            commit_message="chore(memory): sync platform projects and run history",
        )
        return {
            "ok": bool(res.get("ok")),
            "synced": bool(res.get("ok")),
            "commit_sha": res.get("commit_sha", ""),
            "error": res.get("error", ""),
        }

    def store_memory(
        self,
        category: str,
        content: str,
        sync_github: bool = False,
    ) -> dict[str, Any]:
        """تخزين ملاحظة أو ملخص دورة في الذاكرة لتوافق المنسّق والوكلاء."""
        state = self.load(prefer_remote=False)
        entry = {
            "timestamp_utc": _utc_now_iso(),
            "category": _clean_str(category, 60) or "general",
            "content": _clean_str(content, 1200),
        }
        state.setdefault("episodic_notes", []).append(entry)
        state["episodic_notes"] = state["episodic_notes"][-150:]
        self._save_local(state)
        if sync_github and getattr(self.evolver, "is_configured", False):
            return self.save(state, sync_github=True)
        return {"ok": True, "entry": entry}

    def register_sub_agent(self, agent_spec: dict[str, Any], sync_github: bool = False) -> dict[str, Any]:
        """تسجيل وكيل فرعي متخصص جديد في ذاكرة المنظومة."""
        if not isinstance(agent_spec, dict):
            return {"ok": False, "error": "مواصفات الوكيل يجب أن تكون قاموساً."}
        state = self.load(prefer_remote=False)
        name = _clean_str(agent_spec.get("name"), 80) or "specialized_agent"
        record = {
            "name": name,
            "role": _clean_str(agent_spec.get("role"), 160),
            "domain": _clean_str(agent_spec.get("domain"), 100),
            "skills": [_clean_str(s, 60) for s in (agent_spec.get("skills") or []) if _clean_str(s, 60)][:15],
            "created_at": _utc_now_iso(),
        }
        agents = [a for a in state.get("sub_agents", []) if a.get("name") != name]
        agents.append(record)
        state["sub_agents"] = agents[-50:]
        self.save(state, sync_github=sync_github)
        return {"ok": True, "agent": record}

    def upsert_project(
        self,
        title: str,
        goal: str,
        target_file: str = "geolink_evolved_skills.py",
        status: str = "active",
        plan_steps: list[str] | None = None,
        sync_github: bool = False,
    ) -> dict[str, Any]:
        """إنشاء أو تحديث مشروع وخطة عمله في الذاكرة."""
        state = self.load(prefer_remote=False)
        clean_title = _clean_str(title, 120) or "مشروع تطوير ذاتي"
        clean_goal = _clean_str(goal, 300)
        clean_file = _clean_str(target_file, 120) or "geolink_evolved_skills.py"
        now = _utc_now_iso()

        existing = next(
            (p for p in state["projects"] if p.get("title") == clean_title),
            None,
        )
        formatted_steps = [
            {"step": _clean_str(s, 180), "done": False}
            for s in (plan_steps or [])
            if _clean_str(s, 180)
        ]

        if existing:
            existing["goal"] = clean_goal or existing.get("goal", "")
            existing["target_file"] = clean_file
            existing["status"] = _clean_str(status, 30) or "active"
            existing["updated_at"] = now
            if formatted_steps:
                existing["plan"] = formatted_steps
            project_obj = existing
        else:
            project_id = f"proj_{len(state['projects']) + 1:03d}"
            project_obj = {
                "id": project_id,
                "title": clean_title,
                "goal": clean_goal,
                "target_file": clean_file,
                "status": _clean_str(status, 30) or "active",
                "created_at": now,
                "updated_at": now,
                "plan": formatted_steps,
                "runs_count": 0,
            }
            state["projects"].append(project_obj)

        self.save(state, sync_github=sync_github)
        return project_obj

    def record_orchestration_run(
        self,
        goal: str,
        target_file: str,
        ok: bool,
        provider: str = "gemini",
        commit_sha: str = "",
        functions: list[str] | None = None,
        research_brief: str = "",
        error: str = "",
        sync_github: bool = True,
    ) -> dict[str, Any]:
        """تسجيل نتيجة دورة كاملة للمنسّق وتحديث إحصاءات المشاريع والمهارات."""
        state = self.load(prefer_remote=True)
        now = _utc_now_iso()
        clean_goal = _clean_str(goal, 250)
        clean_file = _clean_str(target_file, 120) or "geolink_evolved_skills.py"
        clean_funcs = [_clean_str(fn, 80) for fn in (functions or []) if _clean_str(fn, 80)]

        run_entry = {
            "run_id": f"run_{len(state['run_history']) + 1:04d}",
            "timestamp_utc": now,
            "goal": clean_goal,
            "target_file": clean_file,
            "ok": bool(ok),
            "provider": _clean_str(provider, 40),
            "commit_sha": _clean_str(commit_sha, 20),
            "functions": clean_funcs,
            "research_brief": _clean_str(research_brief, 240),
            "error": _clean_str(error, 200),
        }
        state["run_history"].append(run_entry)

        metrics = state["metrics"]
        metrics["total_runs"] = int(metrics.get("total_runs", 0)) + 1
        if ok:
            metrics["successful_runs"] = int(metrics.get("successful_runs", 0)) + 1
        else:
            metrics["failed_runs"] = int(metrics.get("failed_runs", 0)) + 1

        if ok and clean_funcs:
            existing_names = {item.get("name") for item in state["skills_catalog"]}
            for fn in clean_funcs:
                if fn not in existing_names:
                    state["skills_catalog"].append(
                        {
                            "name": fn,
                            "file": clean_file,
                            "goal": clean_goal,
                            "commit_sha": _clean_str(commit_sha, 20),
                            "added_at": now,
                        }
                    )
                    existing_names.add(fn)
            metrics["total_skills"] = len(state["skills_catalog"])

        matched_proj = next(
            (p for p in reversed(state["projects"]) if p.get("target_file") == clean_file),
            None,
        )
        if not matched_proj:
            matched_proj = {
                "id": f"proj_{len(state['projects']) + 1:03d}",
                "title": f"تطوير {clean_file}",
                "goal": clean_goal,
                "target_file": clean_file,
                "status": "completed" if ok else "active",
                "created_at": now,
                "updated_at": now,
                "plan": [],
                "runs_count": 0,
            }
            state["projects"].append(matched_proj)

        matched_proj["runs_count"] = int(matched_proj.get("runs_count", 0)) + 1
        matched_proj["updated_at"] = now
        matched_proj["last_goal"] = clean_goal
        if ok:
            matched_proj["status"] = "completed"

        sync_res = self.save(state, sync_github=sync_github)
        return {
            "run": run_entry,
            "metrics": state["metrics"],
            "sync": sync_res,
        }

    def get_context_snapshot(self, max_items: int = 5) -> str:
        """إرجاع ملخّص سياقي مضغوط لتغذية فرق الباحث والمبرمج قبل بدء أي مهمة."""
        state = self.load(prefer_remote=False)
        skills = [s.get("name", "") for s in state.get("skills_catalog", [])[-max_items:]]
        recent_runs = state.get("run_history", [])[-max_items:]
        projects = state.get("projects", [])[-max_items:]
        agents = [a.get("name", "") for a in state.get("sub_agents", [])[-max_items:]]

        lines: list[str] = []
        if projects:
            proj_txt = ", ".join(f"{p.get('title')} ({p.get('status')})" for p in projects)
            lines.append(f"المشاريع المسجلة: {proj_txt}")
        if skills:
            lines.append(f"المهارات الموجودة مسبقاً (تجنّب تكرار أسمائها): {', '.join(skills)}")
        if agents:
            lines.append(f"الوكلاء المتخصصون المسجلون: {', '.join(agents)}")
        if recent_runs:
            runs_txt = " | ".join(
                f"{'نجاح' if r.get('ok') else 'فشل'}: {r.get('goal', '')[:70]}"
                for r in recent_runs
            )
            lines.append(f"آخر الدورات: {runs_txt}")

        return "\n".join(lines) if lines else "لا يوجد سجل مشاريع سابق بعد."
