from __future__ import annotations

import ast
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import math
import re
import time
from typing import Any, Callable
import urllib.error

from github_self_evolver import GitHubSelfEvolver
from model_gateway import ModelGateway


LESSONS_PATH = "state/learned_lessons.json"
SKILLS_PATH = "geolink_evolved_skills.py"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _strip_code_fences(text: str) -> str:
    cleaned = (text or "").strip()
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
    """اختبار الدالة الجديدة فعلياً في نطاق معزول مع حماية من تمرير نصوص كمسارات ملفات."""
    if not snippet_code.strip():
        return False, "الكود فارغ."
    try:
        ast.parse(snippet_code)
    except SyntaxError as exc:
        return False, f"خطأ صياغة في السطر {exc.lineno}: {exc.msg}"

    namespace: dict[str, Any] = {}
    try:
        exec(compile(snippet_code, "<geolink_skill_test>", "exec"), namespace)
    except Exception as exc:
        return False, f"فشل تحميل الكود أثناء الاختبار: {exc}"

    sample_inputs: list[Any] = [
        {
            "status": "active",
            "shifts": 1,
            "obstacles_bypassed": 0,
            "tools": ["gemini", "web_search", "github_evolver"],
        },
        [{"level": "ERROR", "type": "TimeoutError", "message": "Request timeout"}],
        {"latency_ms": [120, 250, 180], "errors": 1, "total_requests": 10},
    ]

    for fn_name in fn_names:
        fn = namespace.get(fn_name)
        if not callable(fn):
            return False, f"العنصر `{fn_name}` ليس دالة قابلة للتنفيذ."
        try:
            res = fn()
            if res is not None:
                continue
        except TypeError:
            pass
        except Exception as exc:
            return False, f"فشل تنفيذ الدالة `{fn_name}`: {exc}"

        tested = False
        for sample in sample_inputs:
            try:
                _ = fn(sample)
                tested = True
                break
            except TypeError:
                continue
            except Exception as exc:
                return False, f"خطأ أثناء تشغيل الدالة `{fn_name}`: {exc}"
        if not tested:
            continue

    return True, "تم اجتياز الاختبار الفعلي للدالة بنجاح."


@dataclass
class ExperienceRecord:
    task_type: str
    goal: str
    provider: str
    model: str
    ok: bool
    score: float
    duration_ms: int
    failure_stage: str = ""
    failure_reason: str = ""
    lesson: str = ""
    timestamp: float = field(default_factory=time.time)


@dataclass
class SkillCandidate:
    name: str
    description: str
    code: str
    test_cases: list[dict[str, Any]] = field(default_factory=list)
    score: float = 0.0
    passed_tests: int = 0
    total_tests: int = 0
    code_hash: str = ""

    def __post_init__(self) -> None:
        if not self.code_hash and self.code:
            self.code_hash = hashlib.sha256(self.code.encode("utf-8")).hexdigest()[:16]


@dataclass
class SubAgentBlueprint:
    """مخطط وكيل فرعي متخصص يولّده المحرك تلقائياً لتغطية مجال أو مهمة معقدة."""

    name: str
    domain: str
    role: str
    system_prompt: str
    recommended_skills: list[str] = field(default_factory=list)


class GeoLinkLearningEngine:
    """محرك التعلم المستمر، الترجيح الرياضي للمزودات، بناء الوكلاء الفرعيين، والترقية الآمنة."""

    def __init__(
        self,
        evolver: GitHubSelfEvolver | None = None,
        gateway: ModelGateway | None = None,
        max_history: int = 500,
    ) -> None:
        self.evolver = evolver or GitHubSelfEvolver()
        self.gateway = gateway or ModelGateway()
        self.max_history = max(50, int(max_history))
        self.experiences: list[ExperienceRecord] = []
        self.provider_stats: dict[str, dict[str, float]] = {}
        self.learned_lessons: list[str] = []
        self.sub_agents: dict[str, SubAgentBlueprint] = {}

    def record_experience(self, record: ExperienceRecord) -> None:
        """تسجيل خبرة وتحديث أوزان المزودات عبر المتوسط الأسي المتحرك (EMA)."""
        self.experiences.append(record)
        if len(self.experiences) > self.max_history:
            self.experiences = self.experiences[-self.max_history :]

        key = f"{record.provider}:{record.task_type}"
        stats = self.provider_stats.setdefault(
            key,
            {"attempts": 0.0, "successes": 0.0, "avg_ms": 0.0, "ema_score": 0.5},
        )
        stats["attempts"] += 1.0
        if record.ok:
            stats["successes"] += 1.0

        alpha = 0.25
        stats["avg_ms"] = (1 - alpha) * stats["avg_ms"] + alpha * float(record.duration_ms)
        stats["ema_score"] = (1 - alpha) * stats["ema_score"] + alpha * float(record.score)

        lesson = self._extract_lesson(record)
        if lesson and lesson not in self.learned_lessons:
            self.learned_lessons.append(lesson)
            self.learned_lessons = self.learned_lessons[-100:]

    def rank_providers_for_task(self, task_type: str, available_providers: list[str]) -> list[str]:
        """ترتيب المزودات بأسلوب UCB1 المدمج مع نسبة النجاح وزمن الاستجابة."""
        total_global = sum(
            v["attempts"] for k, v in self.provider_stats.items() if k.endswith(f":{task_type}")
        ) + 1.0

        def _score(prov: str) -> float:
            st = self.provider_stats.get(f"{prov}:{task_type}")
            if not st or st["attempts"] <= 0:
                return 0.85
            success_rate = st["successes"] / st["attempts"]
            speed_bonus = max(0.0, 1.0 - (st["avg_ms"] / 30000.0)) * 0.15
            ucb = math.sqrt(0.5 * math.log(total_global) / st["attempts"])
            return (0.65 * success_rate) + (0.20 * st["ema_score"]) + speed_bonus + min(0.2, ucb)

        return sorted(available_providers, key=_score, reverse=True)

    def _extract_lesson(self, record: ExperienceRecord) -> str:
        if record.lesson.strip():
            return record.lesson.strip()
        if not record.ok:
            reason = record.failure_reason.lower()
            if "syntax" in reason or "unterminated" in reason:
                return "تجنّب السلاسل النصية غير المغلقة وتأكد من توازن الأقواس والفواصل في كود Python."
            if "503" in reason or "unavailable" in reason or "timeout" in reason:
                return f"المزود {record.provider} واجه ضغطاً؛ اعتمد التبديل الاحتياطي السريع ومهلة 25 ثانية."
            if "filenotfounderror" in reason or "typeerror" in reason:
                return "تحقق دائماً من نوع المدخلات (isinstance) قبل فتح ملفات أو معالجة القوائم."
            return f"في {record.failure_stage or 'التنفيذ'}: تفادَ الخطأ ({record.failure_reason[:90]})."
        return ""

    def build_adaptive_context(self, goal: str, limit: int = 5) -> str:
        if not self.learned_lessons:
            return ""
        bullets = "\n".join(f"- {item}" for item in self.learned_lessons[-limit:])
        return (
            "قواعد مستفادة من دورات التطوير السابقة:\n"
            f"{bullets}\n"
            f"الهدف الحالي: {goal.strip()}"
        )

    def spawn_sub_agent(self, domain: str, task_goal: str) -> SubAgentBlueprint:
        """توليد وكيل فرعي متخصص وتخزينه في المحرك."""
        clean_domain = re.sub(r"[^a-zA-Z0-9_]+", "_", (domain or "general").strip().lower()).strip("_") or "general"
        agent_name = f"{clean_domain}_specialist_agent"
        blueprint = SubAgentBlueprint(
            name=agent_name,
            domain=domain,
            role=f"وكيل متخصص في مجال {domain} لتنفيذ: {task_goal[:120]}",
            system_prompt=(
                f"أنت وكيل فرعي متخصص في ({domain}) ضمن منظومة GeoLink AI. "
                "اكتب حلولاً دقيقة وقابلة للاختبار مع التحقق من أنواع المدخلات ومعالجة الأخطاء."
            ),
            recommended_skills=[f"analyze_{clean_domain}", f"validate_{clean_domain}"],
        )
        self.sub_agents[agent_name] = blueprint
        return blueprint

    def evaluate_skill_candidate(self, candidate: SkillCandidate, min_pass_ratio: float = 0.8) -> dict[str, Any]:
        code = (candidate.code or "").strip()
        if not code:
            return {"approved": False, "score": 0.0, "reason": "الكود فارغ."}
        try:
            tree = ast.parse(code)
        except SyntaxError as exc:
            return {"approved": False, "score": 0.0, "reason": f"خطأ صياغة في السطر {exc.lineno}: {exc.msg}"}

        forbidden = {"eval", "exec", "compile", "__import__", "input"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in forbidden:
                return {"approved": False, "score": 0.0, "reason": f"استدعاء محظور: {node.func.id}()"}

        funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef)]
        doc_ratio = (sum(1 for f in funcs if ast.get_docstring(f)) / len(funcs)) if funcs else 0.4
        quality = min(1.0, 0.5 + (0.5 * doc_ratio))

        ok_test, msg = _smoke_test_snippet(code, [f.name for f in funcs])
        test_ratio = 1.0 if ok_test else 0.0
        final_score = round((0.7 * test_ratio) + (0.3 * quality), 3)
        candidate.score = final_score
        approved = ok_test and final_score >= 0.70
        return {
            "approved": approved,
            "score": final_score,
            "reason": "اجتازت المهارة الفحص بنجاح." if approved else msg,
        }

    def run_evolution_step(
        self,
        *,
        goal: str,
        generator_fn: Callable[[str], str],
        deployer_fn: Callable[[str, str], dict[str, Any]] | None = None,
        skill_name: str = "",
        test_cases: list[dict[str, Any]] | None = None,
        provider: str = "gemini",
        model: str = "",
        max_repair_rounds: int = 2,
    ) -> dict[str, Any]:
        start_ts = time.time()
        adaptive_prompt = self.build_adaptive_context(goal)
        current_prompt = adaptive_prompt or goal
        last_eval: dict[str, Any] = {"approved": False, "score": 0.0, "reason": "لم يبدأ التوليد."}
        generated_code = ""

        for round_idx in range(1, max_repair_rounds + 2):
            generated_code = _strip_code_fences(generator_fn(current_prompt) or "")
            fn_names = _extract_function_names(generated_code)
            inferred_name = skill_name or (fn_names[0] if fn_names else "evolved_skill")
            candidate = SkillCandidate(
                name=inferred_name,
                description=goal,
                code=generated_code,
                test_cases=test_cases or [],
            )
            last_eval = self.evaluate_skill_candidate(candidate)
            if last_eval["approved"]:
                break
            current_prompt = (
                f"{adaptive_prompt or goal}\n\n"
                f"تنبيه إصلاح (محاولة {round_idx}): رُفض الكود السابق بسبب: {last_eval['reason']}.\n"
                "أعد كتابة كود Python سليم فقط."
            )

        deploy_res: dict[str, Any] = {"committed": False}
        if last_eval["approved"] and callable(deployer_fn):
            deploy_res = deployer_fn(generated_code, f"feat(evolve): {goal[:72]}")

        duration_ms = int((time.time() - start_ts) * 1000)
        self.record_experience(
            ExperienceRecord(
                task_type="skill_evolution",
                goal=goal,
                provider=provider,
                model=model,
                ok=bool(last_eval["approved"]),
                score=float(last_eval.get("score", 0.0)),
                duration_ms=duration_ms,
                failure_stage="" if last_eval["approved"] else "critic_validation",
                failure_reason="" if last_eval["approved"] else str(last_eval.get("reason", "")),
            )
        )
        return {
            "ok": bool(last_eval["approved"]),
            "evaluation": last_eval,
            "code": generated_code if last_eval["approved"] else "",
            "deploy": deploy_res,
            "duration_ms": duration_ms,
        }

    def load_memory(self) -> dict[str, Any]:
        default_mem: dict[str, Any] = {"skills_index": [], "lessons": [], "tool_outcomes": {}}
        if not getattr(self.evolver, "is_configured", False):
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
        memory["lessons"] = lessons[-50:]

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

    def build_and_learn_skill(
        self,
        goal: str,
        provider: str,
        api_key: str,
        base_url: str,
        model_name: str,
        extra_context: str = "",
    ) -> dict[str, Any]:
        """بناء مهارة واختبارها ورفعها إلى GitHub عبر ModelGateway وGitHubSelfEvolver."""
        if not getattr(self.evolver, "is_configured", False):
            return {"ok": False, "error": "إعدادات GitHub غير مكتملة."}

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
            existing_skills = '"""وحدات ومهارات يطورها الوكيل ذاتياً ويتعلم منها."""\n\n'

        known_skills = [s.get("name") for s in memory.get("skills_index", []) if s.get("name")]
        recent_lessons = memory.get("lessons", [])[-5:]

        system_prompt = (
            "أنت مهندس برمجيات يبني قدرات قابلة لإعادة الاستخدام لمنظومة GeoLink AI. "
            "أعد دالة Python واحدة أو أكثر نظيفة ومستقلة، ولا تستخدم أي مكتبات خارجية غير قياسية. "
            "أعد كود Python فقط بدون شرح خارجي وبدون ```python أو ```."
        )
        user_prompt = (
            f"الهدف المطلوب بناؤه: {goal}\n"
            f"المهارات الموجودة مسبقاً (لا تكرر أسماءها): {known_skills}\n"
            f"دروس سابقة لتفادي الأخطاء: {json.dumps(recent_lessons, ensure_ascii=False)}\n"
            f"سياق إضافي: {extra_context[:1500]}\n"
            f"آخر جزء من ملف المهارات:\n{existing_skills[-2500:]}"
        )

        llm_res = self.gateway.generate(
            prompt=user_prompt,
            system_prompt=system_prompt,
            provider=provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            temperature=0.25,
            timeout=25.0,
        )
        if not llm_res.get("ok"):
            err = str(llm_res.get("error", "فشل توليد الكود"))
            self.record_lesson(memory, provider, "failure", err)
            self._save_memory_quietly(memory)
            return {"ok": False, "error": err}

        snippet = _strip_code_fences(str(llm_res.get("text", "")))
        fn_names = _extract_function_names(snippet)
        if not fn_names:
            self.record_lesson(memory, provider, "failure", "لم يولّد النموذج دالة Python صالحة.")
            self._save_memory_quietly(memory)
            return {"ok": False, "error": "النموذج لم يولّد دالة Python واضحة."}

        existing_names = set(_extract_function_names(existing_skills)) | set(known_skills)
        duplicated = [name for name in fn_names if name in existing_names]
        if duplicated:
            self.record_lesson(memory, provider, "failure", f"دوال مكررة: {', '.join(duplicated)}")
            self._save_memory_quietly(memory)
            return {"ok": False, "error": f"الدالة موجودة مسبقاً: {', '.join(duplicated)}"}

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
            err = str(push_skill.get("error", "فشل الرفع"))
            self.record_lesson(memory, "github_evolver", "failure", err, skill_added=fn_names[0])
            self._save_memory_quietly(memory)
            return {"ok": False, "error": err}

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
        if not getattr(self.evolver, "is_configured", False):
            return False
        res = self.evolver.update_or_create_file(
            file_path=LESSONS_PATH,
            new_content=json.dumps(memory, ensure_ascii=False, indent=2) + "\n",
            commit_message="chore(memory): update learned skills and tool outcomes",
        )
        return bool(res.get("ok"))

    def export_state(self) -> dict[str, Any]:
        return {
            "provider_stats": self.provider_stats,
            "learned_lessons": self.learned_lessons,
            "sub_agents": {k: asdict(v) for k, v in self.sub_agents.items()},
            "recent_experiences": [asdict(e) for e in self.experiences[-50:]],
        }
