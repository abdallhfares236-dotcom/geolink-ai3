from __future__ import annotations

import ast
from datetime import datetime, timezone
import json
import os
import re
from typing import Any
import urllib.error
import urllib.request

from github_self_evolver import GitHubSelfEvolver


LESSONS_PATH = "state/learned_lessons.json"
SKILLS_PATH = "geolink_evolved_skills.py"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _strip_code_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    return cleaned


def _extract_function_names(code_str: str) -> list[str]:
    try:
        tree = ast.parse(code_str)
        return [
            node.name
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        ]
    except SyntaxError:
        return []


def _smoke_test_snippet(snippet_code: str, fn_names: list[str]) -> tuple[bool, str]:
    """اختبار الدالة الجديدة فعلياً للتأكد من قابليتها للتنفيذ دون أخطاء."""
    namespace: dict[str, Any] = {}
    try:
        exec(snippet_code, namespace)
    except Exception as exc:
        return False, f"فشل تحميل الكود أثناء الاختبار: {exc}"

    for fn_name in fn_names:
        fn = namespace.get(fn_name)
        if not callable(fn):
            return False, f"العنصر `{fn_name}` ليس دالة قابلة للتنفيذ."
        try:
            # تجربة استدعاء الدالة بمدخل قاموسي افتراضي آمن إذا كانت تقبل وسيطاً واحداً
            sample_input = {
                "status": "active",
                "shifts": 1,
                "obstacles_bypassed": 0,
                "tools": ["gemini", "web_search", "github_evolver"],
            }
            result = fn(sample_input)
            if result is None:
                return False, f"الدالة `{fn_name}` أعادت None بدلاً من نتيجة واضحة."
        except TypeError:
            # في حال كانت الدالة لا تقبل وسيطاً أو تقبل معاملات اختيارية
            try:
                fn()
            except Exception as inner_exc:
                return False, f"فشل تنفيذ الدالة `{fn_name}`: {inner_exc}"
        except Exception as exc:
            return False, f"خطأ أثناء تشغيل الدالة `{fn_name}`: {exc}"

    return True, "تم اجتياز الاختبار الفعلي للدالة بنجاح."


class GeoLinkLearningEngine:
    """محرك يوجّه النماذج لبناء القدرات، يختبرها، يرفعها لـ GitHub، ويتعلّم من النتائج."""

    def __init__(self, evolver: GitHubSelfEvolver | None = None) -> None:
        self.evolver = evolver or GitHubSelfEvolver()

    def load_memory(self) -> dict[str, Any]:
        default_mem: dict[str, Any] = {
            "skills_index": [],
            "lessons": [],
            "tool_outcomes": {},
        }
        if not self.evolver.is_configured:
            return default_mem

        try:
            content, _ = self.evolver.read_file(LESSONS_PATH)
            data = json.loads(content)
            if isinstance(data, dict):
                data.setdefault("skills_index", [])
                data.setdefault("lessons", [])
                data.setdefault("tool_outcomes", {})
                return data
        except urllib.error.HTTPError as err:
            if err.code == 404:
                return default_mem
        except Exception:
            return default_mem
        return default_mem

    def record_lesson(
        self,
        memory: dict[str, Any],
        tool_name: str,
        outcome: str,
        detail: str,
        skill_added: str | None = None,
    ) -> dict[str, Any]:
        entry = {
            "timestamp_utc": _utc_now(),
            "tool": tool_name,
            "outcome": outcome,
            "detail": detail[:300],
        }
        if skill_added:
            entry["skill"] = skill_added

        lessons = memory.setdefault("lessons", [])
        lessons.append(entry)
        memory["lessons"] = lessons[-50:]  # الاحتفاظ بآخر 50 درساً لتقليل حجم الذاكرة

        outcomes = memory.setdefault("tool_outcomes", {})
        stats = outcomes.setdefault(tool_name, {"success": 0, "failure": 0})
        if outcome == "success":
            stats["success"] = int(stats.get("success", 0)) + 1
        else:
            stats["failure"] = int(stats.get("failure", 0)) + 1

        if skill_added and outcome == "success":
            skills = memory.setdefault("skills_index", [])
            if not any(s.get("name") == skill_added for s in skills):
                skills.append(
                    {
                        "name": skill_added,
                        "file": SKILLS_PATH,
                        "added_at_utc": _utc_now(),
                        "summary": detail[:160],
                    }
                )
            memory["skills_index"] = skills[-100:]

        return memory

    def _call_llm(
        self,
        prompt: str,
        system_prompt: str,
        provider: str,
        api_key: str,
        base_url: str,
        model_name: str,
    ) -> str:
        clean_key = api_key.strip()
        if provider == "Google Gemini (مجاني)":
            url = (
                f"[https://generativelanguage.googleapis.com/v1beta/models/](https://generativelanguage.googleapis.com/v1beta/models/)"
                f"{model_name.strip()}:generateContent?key={clean_key}"
            )
            payload = json.dumps(
                {
                    "systemInstruction": {"parts": [{"text": system_prompt}]},
                    "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.25},
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=45) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data["candidates"][0]["content"]["parts"][0]["text"]

        endpoint = base_url.rstrip("/") + "/chat/completions"
        payload = json.dumps(
            {
                "model": model_name.strip(),
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.25,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {clean_key}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=45) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data["choices"][0]["message"]["content"]

    def build_and_learn_skill(
        self,
        goal: str,
        provider: str,
        api_key: str,
        base_url: str,
        model_name: str,
        extra_context: str = "",
    ) -> dict[str, Any]:
        """توجيه المزود لبناء مهارة جديدة، اختبارها، حفظها في GitHub، وتحديث الذاكرة."""
        if not self.evolver.is_configured:
            return {"ok": False, "error": "إعدادات GitHub غير مكتملة في Render."}

        memory = self.load_memory()
        existing_skills = ""
        try:
            existing_skills, _ = self.evolver.read_file(SKILLS_PATH)
        except urllib.error.HTTPError as err:
            if err.code != 404:
                return {"ok": False, "error": f"تعذرت قراءة {SKILLS_PATH} ({err.code})."}
        except Exception as exc:
            return {"ok": False, "error": f"خطأ أثناء قراءة {SKILLS_PATH}: {exc}"}

        if not existing_skills.strip():
            existing_skills = (
                '"""وحدات ومهارات يطورها الوكيل ذاتياً ويتعلم منها."""\n\n'
                "from datetime import datetime, timezone\n"
            )

        known_skills = [s.get("name") for s in memory.get("skills_index", []) if s.get("name")]
        recent_lessons = memory.get("lessons", [])[-5:]

        system_prompt = (
            "أنت مهندس برمجيات يبني قدرات قابلة لإعادة الاستخدام لمنظومة GeoLink AI. "
            "أعد دالة Python واحدة أو أكثر نظيفة ومستقلة، ولا تستخدم أي مكتبات خارجية غير قياسية "
            "ولا تستورد ملفات محلية قد لا تكون متاحة أثناء الاختبار. "
            "أعد كود Python فقط بدون شرح خارجي وبدون ```python أو ```."
        )
        user_prompt = (
            f"الهدف المطلوب بناؤه: {goal}\n"
            f"المهارات الموجودة مسبقاً (لا تكرر أسماءها): {known_skills}\n"
            f"دروس سابقة لتفادي الأخطاء: {json.dumps(recent_lessons, ensure_ascii=False)}\n"
            f"سياق إضافي من الأدوات: {extra_context[:1500]}\n\n"
            f"المحتوى الحالي لملف المهارات (للاطلاع فقط):\n{existing_skills[-2500:]}"
        )

        try:
            raw_reply = self._call_llm(
                prompt=user_prompt,
                system_prompt=system_prompt,
                provider=provider,
                api_key=api_key,
                base_url=base_url,
                model_name=model_name,
            )
        except Exception as exc:
            self.record_lesson(memory, provider, "failure", f"فشل استدعاء النموذج: {exc}")
            self._save_memory_quietly(memory)
            return {"ok": False, "error": f"تعذر توليد الكود من المزود: {exc}"}

        snippet = _strip_code_fences(raw_reply)
        fn_names = _extract_function_names(snippet)
        if not fn_names:
            self.record_lesson(
                memory,
                provider,
                "failure",
                "لم يولّد النموذج دالة Python صالحة قابلة للفحص.",
            )
            self._save_memory_quietly(memory)
            return {"ok": False, "error": "النموذج لم يولّد دالة Python واضحة."}

        # منع تكرار اسم دالة موجود بالفعل
        existing_names = set(_extract_function_names(existing_skills)) | set(known_skills)
        duplicated = [name for name in fn_names if name in existing_names]
        if duplicated:
            self.record_lesson(
                memory,
                provider,
                "failure",
                f"تم رفض دوال مكررة: {', '.join(duplicated)}",
            )
            self._save_memory_quietly(memory)
            return {
                "ok": False,
                "error": f"الدالة موجودة مسبقاً ({', '.join(duplicated)})؛ اطلب مهارة باسم أو مهمة مختلفة.",
            }

        ok_test, test_msg = _smoke_test_snippet(snippet, fn_names)
        if not ok_test:
            self.record_lesson(memory, provider, "failure", test_msg, skill_added=fn_names[0])
            self._save_memory_quietly(memory)
            return {"ok": False, "error": f"فشل الاختبار التلقائي: {test_msg}"}

        merged_code = (
            existing_skills.rstrip()
            + f"\n\n# Learned skill via {provider} at {_utc_now()}\n"
            + snippet
            + "\n"
        )

        push_skill = self.evolver.update_or_create_file(
            file_path=SKILLS_PATH,
            new_content=merged_code,
            commit_message=f"feat(skill): add {', '.join(fn_names)} via {provider}",
        )
        if not push_skill.get("ok"):
            self.record_lesson(
                memory,
                "github_evolver",
                "failure",
                str(push_skill.get("error", "فشل الرفع")),
                skill_added=fn_names[0],
            )
            self._save_memory_quietly(memory)
            return {"ok": False, "error": push_skill.get("error", "فشل رفع المهارة إلى GitHub.")}

        self.record_lesson(
            memory,
            provider,
            "success",
            f"بنى واختبر الدوال ({', '.join(fn_names)}) للهدف: {goal}",
            skill_added=fn_names[0],
        )
        mem_saved = self._save_memory_quietly(memory)

        return {
            "ok": True,
            "functions": fn_names,
            "commit_sha": push_skill.get("commit_sha", ""),
            "test_message": test_msg,
            "memory_saved": mem_saved,
            "total_learned_skills": len(memory.get("skills_index", [])),
        }

    def _save_memory_quietly(self, memory: dict[str, Any]) -> bool:
        if not self.evolver.is_configured:
            return False
        res = self.evolver.update_or_create_file(
            file_path=LESSONS_PATH,
            new_content=json.dumps(memory, ensure_ascii=False, indent=2) + "\n",
            commit_message="chore(memory): update learned skills and tool outcomes",
        )
        return bool(res.get("ok"))
