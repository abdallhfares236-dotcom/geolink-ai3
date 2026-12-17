from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Any
from uuid import uuid4

from github_self_evolver import GitHubSelfEvolver


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_str(value: Any, max_len: int = 300) -> str:
    if value is None:
        return ""
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", str(value))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:max_len]


class MemoryStoreError(RuntimeError):
    """Base error for durable memory persistence failures."""


class ConcurrentMemoryUpdateError(MemoryStoreError):
    """Raised rather than silently overwriting a newer memory snapshot."""


class MemoryStoreCorruptionError(MemoryStoreError):
    """Raised when a persisted memory snapshot cannot be decoded safely."""


class GeoLinkMemoryStore:
    """طبقة الذاكرة والتخزين المنظّم لإدارة المشاريع والخطط وسجل دورات التنفيذ والفرضيات والوكلاء."""

    def __init__(
        self,
        evolver: GitHubSelfEvolver | None = None,
        local_path: str | None = None,
        repo_path: str = "state/platform_memory.json",
        database_path: str | None = None,
    ) -> None:
        self.evolver = evolver or GitHubSelfEvolver()
        self.local_path = Path(local_path or "state/platform_memory.json")
        self.repo_path = repo_path
        # Explicit local_path retains the JSON compatibility adapter.
        # Default production instances use a durable, file-backed SQLite store.
        self.database_path = (
            str(database_path)
            if database_path is not None
            else (
                None
                if local_path is not None
                else os.getenv("GEOLINK_MEMORY_DB", "data/platform_memory.sqlite3")
            )
        )
        if self.database_path is not None:
            if self.database_path == ":memory:":
                raise ValueError("GeoLinkMemoryStore requires a file-backed SQLite database")
            Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
            self._initialize_sqlite()

    def _default_state(self) -> dict[str, Any]:
        return {
            "schema_version": "1.5",
            "updated_at": _utc_now_iso(),
            "projects": [],
            "run_history": [],
            "skills_catalog": [],
            "sub_agents": [],
            "episodic_notes": [],
            "nightly_training_logs": [],
            "hypotheses_state": [],
            "metrics": {
                "total_runs": 0,
                "successful_runs": 0,
                "failed_runs": 0,
                "total_skills": 0,
                "validated_hypotheses": 0,
            },
        }

    def _normalize_state(self, raw: Any) -> dict[str, Any]:
        base = self._default_state()
        if not isinstance(raw, dict):
            return base

        base["updated_at"] = _clean_str(raw.get("updated_at") or base["updated_at"], 40)
        storage_version = raw.get("_storage_version")
        if isinstance(storage_version, int) and not isinstance(storage_version, bool) and storage_version >= 0:
            base["_storage_version"] = storage_version
        if isinstance(raw.get("projects"), list):
            base["projects"] = raw["projects"][-50:]
        if isinstance(raw.get("run_history"), list):
            base["run_history"] = raw["run_history"][-120:]
        if isinstance(raw.get("skills_catalog"), list):
            base["skills_catalog"] = raw["skills_catalog"][-250:]
        if isinstance(raw.get("sub_agents"), list):
            base["sub_agents"] = raw["sub_agents"][-50:]
        if isinstance(raw.get("episodic_notes"), list):
            base["episodic_notes"] = raw["episodic_notes"][-150:]
        if isinstance(raw.get("nightly_training_logs"), list):
            base["nightly_training_logs"] = raw["nightly_training_logs"][-120:]
        if isinstance(raw.get("hypotheses_state"), list):
            base["hypotheses_state"] = raw["hypotheses_state"][-50:]

        metrics = raw.get("metrics") if isinstance(raw.get("metrics"), dict) else {}
        validated_count = sum(
            1 for h in base["hypotheses_state"] if isinstance(h, dict) and h.get("validated")
        )
        base["metrics"] = {
            "total_runs": int(metrics.get("total_runs", len(base["run_history"]))),
            "successful_runs": int(metrics.get("successful_runs", 0)),
            "failed_runs": int(metrics.get("failed_runs", 0)),
            "total_skills": int(metrics.get("total_skills", len(base["skills_catalog"]))),
            "validated_hypotheses": int(metrics.get("validated_hypotheses", validated_count)),
        }
        return base

    def _connect_sqlite(self) -> sqlite3.Connection:
        if self.database_path is None:
            raise RuntimeError("SQLite backend is not configured")
        conn = sqlite3.connect(self.database_path, timeout=15.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 15000")
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _initialize_sqlite(self) -> None:
        with closing(self._connect_sqlite()) as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS geolink_memory_state (
                    state_id INTEGER PRIMARY KEY CHECK(state_id = 1),
                    version INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )

    def _save_sqlite(self, state: dict[str, Any], *, force: bool = False) -> int:
        normalized = self._normalize_state(state)
        expected_version = normalized.get("_storage_version", 0)
        payload = dict(normalized)
        payload.pop("_storage_version", None)
        serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        with self._connect_sqlite() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT version FROM geolink_memory_state WHERE state_id=1"
            ).fetchone()
            current_version = int(row["version"]) if row else 0
            if not force and current_version != expected_version:
                conn.rollback()
                raise ConcurrentMemoryUpdateError(
                    f"Memory changed concurrently (expected version {expected_version}, "
                    f"found {current_version}); reload before retrying."
                )
            new_version = current_version + 1
            conn.execute(
                """
                INSERT INTO geolink_memory_state(state_id, version, payload_json, updated_at)
                VALUES(1, ?, ?, ?)
                ON CONFLICT(state_id) DO UPDATE SET
                    version=excluded.version,
                    payload_json=excluded.payload_json,
                    updated_at=excluded.updated_at
                """,
                (new_version, serialized, normalized.get("updated_at", _utc_now_iso())),
            )
            conn.commit()
        return new_version

    def _load_sqlite(self) -> dict[str, Any]:
        with self._connect_sqlite() as conn:
            row = conn.execute(
                "SELECT version, payload_json FROM geolink_memory_state WHERE state_id=1"
            ).fetchone()
        if row is not None:
            try:
                raw = json.loads(row["payload_json"])
            except (TypeError, json.JSONDecodeError) as exc:
                raise MemoryStoreCorruptionError(
                    "SQLite memory snapshot is invalid; refusing to replace it with empty state."
                ) from exc
            state = self._normalize_state(raw)
            state["_storage_version"] = int(row["version"])
            return state

        # One-time migration from the legacy JSON snapshot, if present.
        if self.local_path.exists():
            try:
                raw = json.loads(self.local_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise MemoryStoreCorruptionError(
                    f"Legacy memory file is unreadable at {self.local_path}; "
                    "it was preserved and not overwritten."
                ) from exc
            state = self._normalize_state(raw)
            state["_storage_version"] = 0
            version = self._save_sqlite(state, force=True)
            state["_storage_version"] = version
            return state

        state = self._default_state()
        state["_storage_version"] = 0
        return state

    def load(self, prefer_remote: bool = False) -> dict[str, Any]:
        """Load remote state when requested; otherwise use the configured durable local backend."""
        if prefer_remote and getattr(self.evolver, "is_configured", False):
            try:
                content, _ = self.evolver.read_file(self.repo_path)
                if content.strip():
                    state = self._normalize_state(json.loads(content))
                    if self.database_path is not None:
                        state["_storage_version"] = self._save_sqlite(state, force=True)
                    else:
                        self._save_local(state)
                    return state
            except Exception:
                # Remote outages may fall back locally; local corruption never silently resets.
                pass

        if self.database_path is not None:
            return self._load_sqlite()

        if self.local_path.exists():
            try:
                raw = json.loads(self.local_path.read_text(encoding="utf-8"))
                return self._normalize_state(raw)
            except (OSError, json.JSONDecodeError) as exc:
                raise MemoryStoreCorruptionError(
                    f"Memory file is unreadable at {self.local_path}; refusing to return empty state."
                ) from exc

        return self._default_state()

    def _save_local(self, state: dict[str, Any]) -> None:
        """Persist a complete JSON snapshot with an atomic same-filesystem replace."""
        self.local_path.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(state, ensure_ascii=False, indent=2) + "\n"
        temporary_path = self.local_path.with_name(
            f".{self.local_path.name}.{uuid4().hex}.tmp"
        )
        try:
            with temporary_path.open("w", encoding="utf-8") as handle:
                handle.write(serialized)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_path, self.local_path)
        finally:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass

    def save(self, state: dict[str, Any], sync_github: bool = False) -> dict[str, Any]:
        """Persist a memory snapshot and optionally synchronize its public state to GitHub."""
        normalized = self._normalize_state(state)
        normalized["updated_at"] = _utc_now_iso()
        if self.database_path is not None:
            normalized["_storage_version"] = self._save_sqlite(normalized)
            if isinstance(state, dict):
                state["_storage_version"] = normalized["_storage_version"]
                state["updated_at"] = normalized["updated_at"]
        else:
            self._save_local(normalized)

        if not sync_github or not getattr(self.evolver, "is_configured", False):
            return {"ok": True, "synced": False}

        remote_payload = dict(normalized)
        remote_payload.pop("_storage_version", None)
        serialized = json.dumps(remote_payload, ensure_ascii=False, indent=2) + "\n"
        res = self.evolver.update_or_create_file(
            file_path=self.repo_path,
            new_content=serialized,
            commit_message="chore(memory): sync platform projects, hypotheses and run history",
        )
        return {
            "ok": bool(res.get("ok")),
            "synced": bool(res.get("ok")),
            "commit_sha": res.get("commit_sha", ""),
            "error": res.get("error", ""),
        }

    def update_hypotheses_state(
        self, hypotheses_results: list[dict[str, Any]], sync_github: bool = False
    ) -> dict[str, Any]:
        """تحديث حالة الفرضيات العلمية والبرمجية ودرجة ثقتها البايزية في الذاكرة."""
        state = self.load(prefer_remote=False)
        existing = {
            h.get("hypothesis_id"): h
            for h in state.get("hypotheses_state", [])
            if isinstance(h, dict) and h.get("hypothesis_id")
        }
        for item in hypotheses_results or []:
            if not isinstance(item, dict):
                continue
            hid = _clean_str(item.get("hypothesis_id"), 80)
            if not hid:
                continue
            prev = existing.get(hid, {})
            prev_trials = int(prev.get("trials", 0))
            prev_passes = int(prev.get("passes", 0))
            passed = bool(item.get("passed"))
            trials = prev_trials + 1
            passes = prev_passes + (1 if passed else 0)
            alpha = 1.0 + (passes * 1.5)
            beta = 1.0 + ((trials - passes) * 1.5)
            confidence = round(alpha / (alpha + beta), 4)
            threshold = float(prev.get("acceptance_threshold", 0.80))
            existing[hid] = {
                "hypothesis_id": hid,
                "trials": trials,
                "passes": passes,
                "confidence": confidence,
                "acceptance_threshold": threshold,
                "validated": confidence >= threshold,
                "updated_at": _utc_now_iso(),
            }

        state["hypotheses_state"] = list(existing.values())[-50:]
        state["metrics"]["validated_hypotheses"] = sum(
            1 for h in state["hypotheses_state"] if h.get("validated")
        )
        sync_res = self.save(state, sync_github=sync_github)
        return {
            "ok": True,
            "hypotheses_count": len(state["hypotheses_state"]),
            "validated_count": state["metrics"]["validated_hypotheses"],
            "sync": sync_res,
        }

    def sync_training_log(
        self,
        log_payload: dict[str, Any],
        skills_added: list[dict[str, Any]] | None = None,
        sync_github: bool = False,
    ) -> dict[str, Any]:
        """دمج ومزامنة سجل جولات التدريب السحابي والليلي والمهارات المكتسبة في الذاكرة."""
        if not isinstance(log_payload, dict):
            return {"ok": False, "error": "سجل التدريب يجب أن يكون قاموساً."}

        state = self.load(prefer_remote=False)
        now = _utc_now_iso()
        entry = {
            "timestamp_utc": now,
            "summary": log_payload,
        }
        logs = state.setdefault("nightly_training_logs", [])
        logs.append(entry)
        state["nightly_training_logs"] = logs[-120:]

        if isinstance(skills_added, list):
            existing_names = {item.get("name") for item in state["skills_catalog"]}
            for sk in skills_added:
                if not isinstance(sk, dict):
                    continue
                fn = _clean_str(sk.get("name"), 80)
                if fn and fn not in existing_names:
                    state["skills_catalog"].append(
                        {
                            "name": fn,
                            "file": _clean_str(sk.get("file") or "geolink_evolved_skills.py", 120),
                            "goal": _clean_str(sk.get("goal") or log_payload.get("goal", ""), 200),
                            "commit_sha": _clean_str(sk.get("commit_sha", ""), 20),
                            "added_at": now,
                        }
                    )
                    existing_names.add(fn)
            state["metrics"]["total_skills"] = len(state["skills_catalog"])

        sync_res = self.save(state, sync_github=sync_github)
        return {
            "ok": True,
            "logs_count": len(state["nightly_training_logs"]),
            "total_skills": state["metrics"]["total_skills"],
            "sync": sync_res,
        }

    def store_memory(
        self,
        category: str,
        content: str,
        sync_github: bool = False,
    ) -> dict[str, Any]:
        """تخزين ملاحظة أو ملخص دورة في الذاكرة مع منع التكرار المتتالي."""
        state = self.load(prefer_remote=False)
        clean_cat = _clean_str(category, 60) or "general"
        clean_cnt = _clean_str(content, 1200)
        notes = state.setdefault("episodic_notes", [])

        if notes:
            last = notes[-1]
            if (
                isinstance(last, dict)
                and last.get("category") == clean_cat
                and last.get("content") == clean_cnt
            ):
                return {"ok": True, "deduplicated": True, "entry": last}

        entry = {
            "timestamp_utc": _utc_now_iso(),
            "category": clean_cat,
            "content": clean_cnt,
        }
        notes.append(entry)
        state["episodic_notes"] = notes[-150:]
        sync_res = self.save(state, sync_github=sync_github)
        return {"ok": bool(sync_res.get("ok")), "entry": entry, "sync": sync_res}

    def register_sub_agent(
        self, agent_spec: dict[str, Any], sync_github: bool = False
    ) -> dict[str, Any]:
        """تسجيل وكيل فرعي متخصص جديد في ذاكرة المنظومة."""
        if not isinstance(agent_spec, dict):
            return {"ok": False, "error": "مواصفات الوكيل يجب أن تكون قاموساً."}
        state = self.load(prefer_remote=False)
        name = _clean_str(agent_spec.get("name"), 80) or "specialized_agent"
        record = {
            "name": name,
            "role": _clean_str(agent_spec.get("role"), 160),
            "domain": _clean_str(agent_spec.get("domain"), 100),
            "skills": [
                _clean_str(s, 60)
                for s in (agent_spec.get("skills") or [])
                if _clean_str(s, 60)
            ][:15],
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

    def complete_project_step(
        self,
        project_title_or_id: str,
        step_index: int,
        done: bool = True,
        sync_github: bool = False,
    ) -> dict[str, Any]:
        """تحديث حالة خطوة محددة (حسب الفهرس 0-based) ضمن خطة مشروع مسجّل."""
        state = self.load(prefer_remote=False)
        query = _clean_str(project_title_or_id, 120)
        target = next(
            (
                p
                for p in state.get("projects", [])
                if isinstance(p, dict)
                and (p.get("id") == query or p.get("title") == query)
            ),
            None,
        )
        if not target:
            return {"ok": False, "error": "المشروع غير موجود في الذاكرة."}

        plan = target.get("plan")
        if not isinstance(plan, list) or not (0 <= int(step_index) < len(plan)):
            return {"ok": False, "error": "فهرس الخطوة خارج النطاق المتاح."}

        plan[int(step_index)]["done"] = bool(done)
        target["updated_at"] = _utc_now_iso()
        if plan and all(bool(item.get("done")) for item in plan if isinstance(item, dict)):
            target["status"] = "completed"
        elif target.get("status") == "completed":
            target["status"] = "active"

        sync_res = self.save(state, sync_github=sync_github)
        return {"ok": True, "project": target, "sync": sync_res}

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
        sync_github: bool = False,
    ) -> dict[str, Any]:
        """تسجيل نتيجة دورة كاملة للمنسّق وتحديث إحصاءات المشاريع والمهارات."""
        state = self.load(prefer_remote=False)
        now = _utc_now_iso()
        clean_goal = _clean_str(goal, 250)
        clean_file = _clean_str(target_file, 120) or "geolink_evolved_skills.py"
        clean_funcs = [
            _clean_str(fn, 80) for fn in (functions or []) if _clean_str(fn, 80)
        ]

        run_entry = {
            "run_id": f"run_{uuid4().hex}",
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

    @staticmethod
    def _tokenize_similarity(text: str) -> set[str]:
        """استخراج كلمات مفتاحية معيارية لحساب التشابه النصي دون تبعيات خارجية."""
        if not text:
            return set()
        norm = re.sub(r"[\u064b-\u065f\u0670]", "", str(text).lower())
        norm = re.sub(r"[أإآا]", "ا", norm)
        norm = re.sub(r"ى", "ي", norm)
        norm = re.sub(r"ة", "ه", norm)
        tokens = re.findall(r"[a-zA-Z0-9_\u0600-\u06ff]{2,}", norm)
        stopwords = {
            "في", "من", "على", "الى", "إلى", "عن", "مع", "هذا", "هذه",
            "التي", "الذي", "دالة", "بايثون", "كود", "تطوير", "بناء",
            "the", "and", "for", "with", "from", "into", "python", "function",
        }
        return {t for t in tokens if t not in stopwords}

    def retrieve_similar_experiences_and_skills(
        self,
        goal: str,
        top_k: int = 3,
        prefer_remote: bool = False,
    ) -> dict[str, Any]:
        """استرجاع أكثر 3 تجارب ومهارات سابقة تشابهاً مع الهدف الحالي."""
        limit = max(1, min(6, int(top_k)))
        goal_tokens = self._tokenize_similarity(goal)
        if not goal_tokens:
            return {"ok": True, "experiences": [], "skills": [], "context_text": ""}

        state = self.load(prefer_remote=prefer_remote)
        runs = state.get("run_history") or []
        skills_catalog = state.get("skills_catalog") or []

        scored_runs: list[tuple[float, dict[str, Any]]] = []
        for item in runs[-80:]:
            if not isinstance(item, dict):
                continue
            item_goal = str(item.get("goal") or "")
            item_funcs = " ".join(str(f) for f in (item.get("functions") or []))
            item_brief = str(item.get("research_brief") or "")
            item_err = str(item.get("error") or "")
            cand_tokens = self._tokenize_similarity(
                f"{item_goal} {item_funcs} {item_brief} {item_err}"
            )
            if not cand_tokens:
                continue
            overlap = len(goal_tokens & cand_tokens)
            union = len(goal_tokens | cand_tokens)
            score = (overlap / union) + (0.15 * overlap)
            if item.get("ok"):
                score += 0.12
            if score > 0:
                scored_runs.append((round(score, 4), item))

        scored_runs.sort(key=lambda pair: pair[0], reverse=True)
        top_experiences = [
            {
                "score": sc,
                "goal": str(rec.get("goal") or "")[:140],
                "ok": bool(rec.get("ok")),
                "functions": list(rec.get("functions") or [])[:5],
                "error": str(rec.get("error") or "")[:140],
            }
            for sc, rec in scored_runs[:limit]
        ]

        scored_skills: list[tuple[float, dict[str, Any]]] = []
        for sk in skills_catalog[-80:]:
            if not isinstance(sk, dict):
                continue
            sk_name = str(sk.get("name") or "")
            sk_desc = str(sk.get("description") or sk.get("goal") or "")
            cand_tokens = self._tokenize_similarity(f"{sk_name} {sk_desc}")
            if not cand_tokens:
                continue
            overlap = len(goal_tokens & cand_tokens)
            union = len(goal_tokens | cand_tokens)
            score = (overlap / union) + (0.15 * overlap)
            if score > 0:
                scored_skills.append((round(score, 4), sk))

        scored_skills.sort(key=lambda pair: pair[0], reverse=True)
        top_skills = [
            {
                "score": sc,
                "name": str(sk.get("name") or ""),
                "description": str(sk.get("description") or sk.get("goal") or "")[:140],
            }
            for sc, sk in scored_skills[:limit]
        ]

        lines: list[str] = []
        if top_experiences:
            lines.append("أقرب التجارب السابقة للهدف:")
            for exp in top_experiences:
                status_lbl = "ناجح" if exp["ok"] else "فاشل"
                fn_lbl = (
                    f" | دوال: {', '.join(exp['functions'])}" if exp["functions"] else ""
                )
                err_lbl = (
                    f" | سبب الفشل: {exp['error']}"
                    if (not exp["ok"] and exp["error"])
                    else ""
                )
                lines.append(f"- [{status_lbl}] {exp['goal']}{fn_lbl}{err_lbl}")

        if top_skills:
            lines.append("أقرب المهارات المسجلة للهدف:")
            for sk in top_skills:
                desc_lbl = f": {sk['description']}" if sk["description"] else ""
                lines.append(f"- {sk['name']}{desc_lbl}")

        return {
            "ok": True,
            "experiences": top_experiences,
            "skills": top_skills,
            "context_text": "\n".join(lines)[:1200],
        }

    def get_provider_stats(self, prefer_remote: bool = False) -> dict[str, dict[str, Any]]:
        """تجميع إحصاءات النجاح والفشل لكل مزود من سجل الدورات."""
        state = self.load(prefer_remote=prefer_remote)
        stats: dict[str, dict[str, Any]] = {}
        for run in state.get("run_history") or []:
            if not isinstance(run, dict):
                continue
            prov = _clean_str(run.get("provider") or "unknown", 40).lower() or "unknown"
            entry = stats.setdefault(
                prov, {"runs": 0, "successes": 0, "failures": 0, "success_rate": 0.0}
            )
            entry["runs"] += 1
            if run.get("ok"):
                entry["successes"] += 1
            else:
                entry["failures"] += 1
        for entry in stats.values():
            entry["success_rate"] = round(entry["successes"] / max(1, entry["runs"]), 3)
        return stats

    def get_evolution_report(self, prefer_remote: bool = False) -> dict[str, Any]:
        """تقرير رقمي عن تطور المنظومة يتضمن نجاح المحاولة الأولى، متوسط الزمن، والفرضيات المعتمدة."""
        state = self.load(prefer_remote=prefer_remote)
        metrics = state.get("metrics") or {}
        runs = [r for r in (state.get("run_history") or []) if isinstance(r, dict)]
        skills = [s for s in (state.get("skills_catalog") or []) if isinstance(s, dict)]
        notes = [n for n in (state.get("episodic_notes") or []) if isinstance(n, dict)]

        total = int(metrics.get("total_runs", len(runs)))
        succ = int(metrics.get("successful_runs", sum(1 for r in runs if r.get("ok"))))
        failed = int(metrics.get("failed_runs", max(0, total - succ)))
        success_rate = round(succ / max(1, total), 3) if total > 0 else 0.0

        durations_ms: list[float] = []
        repaired_success_count = 0
        parsed_cycles = 0

        for note in notes[-150:]:
            cat = str(note.get("category") or "")
            if cat not in ("orchestrator_cycle", "self_training_step", "nightly_chat_evolution"):
                continue
            raw_content = str(note.get("content") or "")
            if not raw_content.strip().startswith("{"):
                continue
            try:
                payload = json.loads(raw_content)
            except Exception:
                continue
            if not isinstance(payload, dict):
                continue

            parsed_cycles += 1
            dur = payload.get("duration_ms")
            if isinstance(dur, (int, float)) and dur > 0:
                durations_ms.append(float(dur))

            if payload.get("ok"):
                used_repair = False
                for rep in payload.get("reports") or []:
                    if isinstance(rep, dict) and (rep.get("details") or {}).get(
                        "self_repaired"
                    ):
                        used_repair = True
                        break
                if used_repair:
                    repaired_success_count += 1

        first_pass_successes = max(0, succ - repaired_success_count)
        first_pass_success_rate = (
            round(first_pass_successes / max(1, total), 3) if total > 0 else 0.0
        )

        avg_duration_ms = (
            int(round(sum(durations_ms) / len(durations_ms))) if durations_ms else 0
        )

        total_skills = int(metrics.get("total_skills", len(skills)))
        approved_skills_rate = (
            round(min(1.0, total_skills / max(1, total)), 3) if total > 0 else 0.0
        )

        return {
            "ok": True,
            "total_runs": total,
            "successful_runs": succ,
            "failed_runs": failed,
            "success_rate": success_rate,
            "first_pass_success_rate": first_pass_success_rate,
            "avg_duration_ms": avg_duration_ms,
            "approved_skills_rate": approved_skills_rate,
            "total_skills": total_skills,
            "validated_hypotheses": int(metrics.get("validated_hypotheses", 0)),
            "nightly_training_logs_count": len(state.get("nightly_training_logs") or []),
            "sub_agents_count": len(state.get("sub_agents") or []),
            "projects_count": len(state.get("projects") or []),
            "parsed_cycles_count": parsed_cycles,
            "provider_stats": self.get_provider_stats(prefer_remote=False),
        }

    def get_memory_health_summary(self, prefer_remote: bool = False) -> dict[str, Any]:
        """فحص سلامة بنية الذاكرة وإرجاع ملخص شامل بالسجلات والفرضيات والوكلاء."""
        state = self.load(prefer_remote=prefer_remote)
        normalized = self._normalize_state(state)
        return {
            "ok": True,
            "schema_version": normalized.get("schema_version"),
            "updated_at": normalized.get("updated_at"),
            "local_file_exists": self.local_path.exists(),
            "remote_configured": bool(getattr(self.evolver, "is_configured", False)),
            "counts": {
                "projects": len(normalized.get("projects", [])),
                "run_history": len(normalized.get("run_history", [])),
                "skills_catalog": len(normalized.get("skills_catalog", [])),
                "sub_agents": len(normalized.get("sub_agents", [])),
                "episodic_notes": len(normalized.get("episodic_notes", [])),
                "nightly_training_logs": len(normalized.get("nightly_training_logs", [])),
                "hypotheses_state": len(normalized.get("hypotheses_state", [])),
            },
            "metrics": normalized.get("metrics", {}),
        }

    def get_context_snapshot(self, max_items: int = 5) -> str:
        """إرجاع ملخّص سياقي مضغوط لتغذية فرق الباحث والمبرمج قبل بدء أي مهمة."""
        state = self.load(prefer_remote=False)
        skills = [
            s.get("name", "") for s in state.get("skills_catalog", [])[-max_items:]
        ]
        recent_runs = state.get("run_history", [])[-max_items:]
        projects = state.get("projects", [])[-max_items:]
        agents = [a.get("name", "") for a in state.get("sub_agents", [])[-max_items:]]
        hyps = [
            f"{h.get('hypothesis_id')}({h.get('confidence')})"
            for h in state.get("hypotheses_state", [])[-max_items:]
        ]

        lines: list[str] = []
        if projects:
            proj_txt = ", ".join(
                f"{p.get('title')} ({p.get('status')})" for p in projects
            )
            lines.append(f"المشاريع المسجلة: {proj_txt}")
        if skills:
            lines.append(
                f"المهارات الموجودة مسبقاً (تجنّب تكرار أسمائها): {', '.join(skills)}"
            )
        if hyps:
            lines.append(f"حالة الفرضيات الرياضية: {', '.join(hyps)}")
        if agents:
            lines.append(f"الوكلاء المتخصصون المسجلون: {', '.join(agents)}")
        if recent_runs:
            runs_txt = " | ".join(
                f"{'نجاح' if r.get('ok') else 'فشل'}: {r.get('goal', '')[:70]}"
                for r in recent_runs
            )
            lines.append(f"آخر الدورات: {runs_txt}")

        return "\n".join(lines) if lines else "لا يوجد سجل مشاريع سابق بعد."
