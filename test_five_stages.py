from __future__ import annotations

import json
from pathlib import Path
import tempfile
from typing import Any

from geolink_learning_engine import ExperienceRecord, GeoLinkLearningEngine
from geolink_orchestrator import (
    GeoLinkOrchestrator,
    LiveWebSearchHelper,
    _run_python_smoke_test,
    select_best_provider,
)
from memory_store import GeoLinkMemoryStore


class _DummyEvolver:
    """مزود وهمي آمن لا يرسل أي طلبات حقيقية إلى GitHub أثناء الاختبار."""

    is_configured = False

    def commit_and_push_skill(self, skill_code: str, commit_message: str) -> dict[str, Any]:
        return {
            "ok": True,
            "committed": True,
            "commit_sha": "test_sha_001",
            "message": commit_message,
            "bytes": len(skill_code),
        }

    def update_or_create_file(self, file_path: str, new_content: str, commit_message: str) -> dict[str, Any]:
        return {"ok": True, "commit_sha": "test_mem_sha_001"}

    def read_file(self, file_path: str) -> tuple[str, str]:
        return "", ""


class _DummyGateway:
    """بوابة نماذج وهمية تحاكي أول محاولة ناقصة ثم محاولة إصلاح ناجحة."""

    providers = ["gemini", "fast_backup"]

    def __init__(self) -> None:
        self.coder_calls = 0

    def generate(
        self,
        *,
        prompt: str,
        system_prompt: str = "",
        provider: str = "gemini",
        api_key: str | None = None,
        base_url: str | None = None,
        model_name: str | None = None,
        temperature: float = 0.2,
        timeout: float = 25.0,
    ) -> dict[str, Any]:
        if "أنت مبرمج بايثون محترف" in system_prompt:
            if "ملاحظة إصلاح إلزامية" in prompt:
                code = (
                    "```python\n"
                    "def calc_slope_safety_factor(cohesion: float, friction_deg: float, slope_deg: float) -> float:\n"
                    "    if slope_deg is None or slope_deg <= 0:\n"
                    "        return 0.0\n"
                    "    try:\n"
                    "        return round((float(cohesion) + float(friction_deg)) / float(slope_deg), 3)\n"
                    "    except (TypeError, ValueError, ZeroDivisionError):\n"
                    "        return 0.0\n"
                    "```\n"
                )
                return {"ok": True, "text": code, "provider": provider}

            self.coder_calls += 1
            unsafe_code = (
                "```python\n"
                "def unsafe_calc(x):\n"
                "    exec('y = 1')\n"
                "    return x\n"
                "```\n"
            )
            return {"ok": True, "text": unsafe_code, "provider": provider}

        if "خطة" in system_prompt or "مخطط" in system_prompt or "plan" in system_prompt.lower():
            text = '{"steps":["تحليل المدخلات","كتابة الدالة","التحقق من النتائج"]}'
        else:
            text = "تم تحليل المهمة. استخدم دالة آمنة مع فحص المدخلات والحدود."
        return {"ok": True, "text": text, "provider": provider}


class _OfflineSearchHelper(LiveWebSearchHelper):
    """باحث ويب محلي لا يعتمد على الشبكة أثناء الاختبار المؤتمت."""

    def search(self, query: str, ttl_sec: float = 900.0) -> list[dict[str, str]]:
        return [
            {
                "title": "Rock Slope Stability & Factor of Safety Notes",
                "snippet": "Verify slope angle > 0 and guard division against zero or invalid inputs.",
                "url": "https://example.local/slope-stability",
            }
        ]


def run_all_checks() -> None:
    with tempfile.TemporaryDirectory() as tmp_dir:
        mem_path = str(Path(tmp_dir) / "platform_memory.json")
        evolver = _DummyEvolver()
        memory = GeoLinkMemoryStore(evolver=evolver, local_path=mem_path, repo_path=mem_path)
        gateway = _DummyGateway()
        learning = GeoLinkLearningEngine(evolver=evolver, gateway=gateway)
        searcher = _OfflineSearchHelper()

        # --- المرحلة 1: الفحص الآمن عبر AST والإصلاح الذاتي ---
        safe_code = "def safe_add(a, b):\n    if a is None or b is None:\n        return 0\n    return a + b\n"
        ok_safe, msg_safe = _run_python_smoke_test(safe_code, ["safe_add"])
        assert ok_safe, f"فشل الفحص الآمن لكود سليم: {msg_safe}"

        orch = GeoLinkOrchestrator(
            gateway=gateway,
            memory=memory,
            evolver=evolver,
            learning_engine=learning,
            search_helper=searcher,
        )

        # تغذية خبرة سابقة لقياس التوجيه الذكي والمؤشرات
        learning.record_experience(
            ExperienceRecord(
                task_type="orchestrator_cycle",
                goal="تحليل استقرار المنحدرات الصخرية وحساب معامل الأمان",
                provider="gemini",
                model="test-model",
                ok=True,
                score=0.95,
                duration_ms=420,
            )
        )

        # --- المرحلة 3: التوجيه الذكي للمزودات ---
        chosen_prov, routing_info = select_best_provider(
            goal="اكتب دالة لحساب معامل أمان المنحدرات الصخرية",
            preferred_provider="gemini",
            gateway=gateway,
            memory=memory,
            learning_engine=learning,
            fast_mode=True,
        )
        assert chosen_prov in ("gemini", "fast_backup"), "لم يتم اختيار مزود صالح."
        assert len(routing_info.get("ranked_providers") or []) >= 1

        # تنفيذ دورة كاملة (تتضمن إصلاحاً ذاتياً + بحثاً + نقاشاً أداتياً)
        cycle_goal = "اكتب دالة لحساب معامل أمان المنحدرات الصخرية من زاوية الميل والاحتكاك"
        res = orch.execute_full_cycle(
            goal=cycle_goal,
            provider="gemini",
            auto_commit=False,
            fast_mode=True,
            request_timeout=15.0,
        )
        assert res.get("ok") is True, f"فشلت الدورة الكاملة: {res}"
        assert any(
            (rep.get("details") or {}).get("self_repaired") is True
            for rep in (res.get("reports") or [])
        ), "لم يتم تسجيل محاولة الإصلاح الذاتي."

        # --- المرحلة 4: البحث الحي والنقاش الأداتي ---
        assert len(res.get("web_sources") or []) >= 1, "لم تُرفق مصادر البحث."
        assert bool(res.get("tool_dialogue_brief")), "لم يُولّد ملخص النقاش الأداتي."

        # --- المرحلة 2: استرجاع أقرب 3 تجارب ومهارات ---
        sim_out = memory.retrieve_similar_experiences_and_skills(
            "معامل أمان المنحدرات الصخرية",
            top_k=3,
            prefer_remote=False,
        )
        assert sim_out.get("ok") is True
        assert len(sim_out.get("experiences") or []) <= 3
        assert len(sim_out.get("skills") or []) <= 3
        assert "calc_slope_safety_factor" in sim_out.get("context_text", "")

        # --- المرحلة 5: تقرير التطور وسلامة الذاكرة ---
        evo = memory.get_evolution_report(prefer_remote=False)
        for key in ("first_pass_success_rate", "avg_duration_ms", "approved_skills_rate"):
            assert key in evo, f"المؤشر {key} مفقود من تقرير التطور."
        assert evo["total_runs"] >= 1
        assert evo["avg_duration_ms"] >= 0

        loaded_state = memory.load(prefer_remote=False)
        assert isinstance(loaded_state.get("run_history"), list)
        assert isinstance(loaded_state.get("skills_catalog"), list)
        assert isinstance(loaded_state.get("metrics"), dict)
        snapshot = memory.get_context_snapshot(max_items=3)
        assert "calc_slope_safety_factor" in snapshot

        print("ALL 5 STAGES + MEMORY & ORCHESTRATOR INTEGRITY PASSED!")
        print(
            json.dumps(
                {
                    "routed_provider": chosen_prov,
                    "self_repaired": True,
                    "similar_experiences_count": len(sim_out["experiences"]),
                    "similar_skills_count": len(sim_out["skills"]),
                    "evolution_metrics": {
                        "first_pass_success_rate": evo["first_pass_success_rate"],
                        "avg_duration_ms": evo["avg_duration_ms"],
                        "approved_skills_rate": evo["approved_skills_rate"],
                    },
                },
                ensure_ascii=False,
                indent=2,
            )
        )


if __name__ == "__main__":
    run_all_checks()



def test_five_stages_end_to_end() -> None:
    """Run deterministic five-stage integration using only offline test doubles."""
    run_all_checks()
