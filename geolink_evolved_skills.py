import math
from typing import Any, Dict, List, Optional


def audit_engineering_plan_and_inputs(
    task_title: str,
    steps: List[str],
    has_edge_case_checks: bool,
    has_verification_step: bool,
    numeric_params: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """
    يدقّق خطة تنفيذ أو كود مقترح ومعاملاته العددية قبل التنفيذ الفعلي،
    ويعيد درجة جاهزية (0 إلى 100)، والملاحظات الحرجة، والتحسينات المقترحة.
    """
    clean_title = (task_title or "").strip() if isinstance(task_title, str) else ""
    clean_steps = [
        s.strip() for s in (steps or []) if isinstance(s, str) and s.strip()
    ]

    critical_issues: List[str] = []
    warnings: List[str] = []
    score = 0.0

    if clean_title:
        score += 15.0
    else:
        critical_issues.append("عنوان المهمة task_title مفقود أو فارغ.")

    if len(clean_steps) >= 2:
        score += 25.0
    elif len(clean_steps) == 1:
        score += 12.0
        warnings.append("الخطة تحتوي على خطوة واحدة فقط؛ يُفضّل تفكيكها إلى خطوات أصغر قابلة للتحقق.")
    else:
        critical_issues.append("لا توجد خطوات محددة في قائمة steps.")

    if bool(has_edge_case_checks):
        score += 20.0
    else:
        warnings.append("لم يُصرّح بفحص الحالات الحدية (Edge Cases) أو المدخلات غير الصالحة.")

    if bool(has_verification_step):
        score += 20.0
    else:
        critical_issues.append("تفتقر الخطة إلى خطوة تحقق/اختبار واضحة قبل الاعتماد.")

    validated_params: Dict[str, float] = {}
    if numeric_params is not None:
        if not isinstance(numeric_params, dict):
            critical_issues.append("المعامل numeric_params يجب أن يكون قاموساً (dict) إن وُجد.")
        else:
            invalid_keys: List[str] = []
            for key, val in numeric_params.items():
                try:
                    fval = float(val)
                    if not math.isfinite(fval):
                        invalid_keys.append(str(key))
                    else:
                        validated_params[str(key)] = round(fval, 6)
                except (TypeError, ValueError):
                    invalid_keys.append(str(key))

            if invalid_keys:
                critical_issues.append(
                    f"قيم عددية غير صالحة أو غير منتهية في المفاتيح: {', '.join(invalid_keys)}."
                )
            else:
                score += 20.0
    else:
        score += 10.0
        warnings.append("لم تُمرّر معاملات عددية numeric_params؛ يمكن إضافتها عند وجود حدود أو عتبات.")

    if critical_issues:
        score = min(score, 45.0)

    final_score = round(min(100.0, max(0.0, score)), 2)
    ready_to_execute = len(critical_issues) == 0 and final_score >= 70.0

    if ready_to_execute:
        verdict = "جاهز للتنفيذ"
    elif len(critical_issues) == 0:
        verdict = "يحتاج تحسيناً قبل التنفيذ"
    else:
        verdict = "موقّف مؤقتاً — توجد نواقص حرجة"

    return {
        "ok": True,
        "ready_to_execute": ready_to_execute,
        "readiness_score": final_score,
        "verdict": verdict,
        "task_title": clean_title,
        "step_count": len(clean_steps),
        "validated_params": validated_params,
        "critical_issues": critical_issues,
        "warnings": warnings,
    }


def validate_field_observation_record(
    site_name: str,
    latitude: float,
    longitude: float,
    elevation_m: Optional[float] = None,
    confidence_score: float = 0.8,
    notes: str = "",
) -> Dict[str, Any]:
    """
    يفحص صحة وسلامة سجل رصد ميداني أو مكاني قبل تمريره إلى مراحل التحليل أو التخطيط.
    يعيد حالة التحقق، قائمة الملاحظات أو النواقص، ودرجة جاهزية السجل.
    """
    issues: List[str] = []
    warnings: List[str] = []

    clean_site = (site_name or "").strip() if isinstance(site_name, str) else ""
    if not clean_site:
        issues.append("اسم الموقع site_name مطلوب ولا يمكن أن يكون فارغاً.")

    try:
        lat = float(latitude)
        lon = float(longitude)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "ready_for_analysis": False,
            "site_name": clean_site,
            "issues": ["الإحداثيات latitude و longitude يجب أن تكون أرقاماً صالحة."],
            "warnings": [],
        }

    if not math.isfinite(lat) or not (-90.0 <= lat <= 90.0):
        issues.append("قيمة latitude يجب أن تكون رقماً منتهياً ضمن النطاق [-90, 90].")
    if not math.isfinite(lon) or not (-180.0 <= lon <= 180.0):
        issues.append("قيمة longitude يجب أن تكون رقماً منتهياً ضمن النطاق [-180, 180].")

    clean_elev: Optional[float] = None
    if elevation_m is not None:
        try:
            elev_val = float(elevation_m)
            if not math.isfinite(elev_val) or not (-500.0 <= elev_val <= 9000.0):
                issues.append("الارتفاع elevation_m خارج النطاق المنطقي [-500, 9000] متر.")
            else:
                clean_elev = round(elev_val, 2)
        except (TypeError, ValueError):
            issues.append("قيمة elevation_m غير صالحة رقمياً.")
    else:
        warnings.append("الارتفاع elevation_m غير محدد؛ يُفضّل إضافته عند التحليل التضاريسي.")

    try:
        conf = float(confidence_score)
    except (TypeError, ValueError):
        conf = -1.0

    if not math.isfinite(conf) or not (0.0 <= conf <= 1.0):
        issues.append("درجة الثقة confidence_score يجب أن تكون بين 0.0 و 1.0.")

    clean_notes = (notes or "").strip() if isinstance(notes, str) else ""
    if len(clean_notes) < 5:
        warnings.append("الملاحظات الميدانية notes قصيرة أو فارغة؛ يُنصح بتوثيق المشاهدة بوضوح.")

    is_valid = len(issues) == 0
    completeness_penalty = (0.15 if clean_elev is None else 0.0) + (0.10 if len(clean_notes) < 5 else 0.0)
    readiness_score = round(max(0.0, (conf if is_valid else 0.0) - completeness_penalty), 2) if is_valid else 0.0

    return {
        "ok": is_valid,
        "ready_for_analysis": is_valid and readiness_score >= 0.5,
        "readiness_score": readiness_score,
        "record": {
            "site_name": clean_site,
            "latitude": round(lat, 6),
            "longitude": round(lon, 6),
            "elevation_m": clean_elev,
            "confidence_score": round(conf, 2) if math.isfinite(conf) else None,
            "notes": clean_notes,
        },
        "issues": issues,
        "warnings": warnings,
    }


def evaluate_multi_stage_verification_gate(
    candidate_name: str,
    quality_score: float,
    min_threshold: float = 75.0,
    passed_checks: Optional[List[str]] = None,
    failed_checks: Optional[List[str]] = None,
    requires_human_signoff: bool = True,
) -> Dict[str, Any]:
    """
    بوابة تحقق متعددة المراحل تجمع بين العتبة العددية والفحوصات الرمزية والمخالفات
    لتحديد ما إذا كان المرشح جاهزاً للترقية أو يحتاج إعادة تحسين أو محظوراً.
    """
    clean_name = (candidate_name or "").strip() if isinstance(candidate_name, str) else ""
    clean_passed = [c.strip() for c in (passed_checks or []) if isinstance(c, str) and c.strip()]
    clean_failed = [c.strip() for c in (failed_checks or []) if isinstance(c, str) and c.strip()]

    blockers: List[str] = []
    if not clean_name:
        blockers.append("اسم العنصر المرشح candidate_name مفقود.")

    try:
        score = float(quality_score)
        threshold = float(min_threshold)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "decision": "invalid_input",
            "approved_for_promotion": False,
            "candidate_name": clean_name,
            "blockers": ["قيم quality_score و min_threshold يجب أن تكون أرقاماً صالحة."],
        }

    if not math.isfinite(score) or not (0.0 <= score <= 100.0):
        blockers.append("قيمة quality_score يجب أن تكون رقماً منتهياً بين 0 و 100.")

    if not math.isfinite(threshold) or not (0.0 <= threshold <= 100.0):
        blockers.append("قيمة min_threshold يجب أن تكون رقماً منتهياً بين 0 و 100.")

    if clean_failed:
        blockers.append(f"توجد فحوصات فاشلة: {', '.join(clean_failed)}.")

    total_checks = len(clean_passed) + len(clean_failed)
    pass_ratio = round((len(clean_passed) / total_checks), 4) if total_checks > 0 else 0.0

    if not blockers and score < threshold:
        blockers.append(f"درجة الجودة ({score}) أقل من الحد الأدنى المطلوب ({threshold}).")

    if clean_failed:
        decision = "blocked_by_violations"
    elif blockers:
        decision = "needs_rework"
    else:
        decision = "ready_for_human_signoff" if requires_human_signoff else "approved"

    return {
        "ok": len(blockers) == 0,
        "decision": decision,
        "approved_for_promotion": len(blockers) == 0,
        "requires_human_signoff": bool(requires_human_signoff),
        "candidate_name": clean_name,
        "quality_score": round(score, 2) if math.isfinite(score) else None,
        "min_threshold": round(threshold, 2) if math.isfinite(threshold) else None,
        "pass_ratio": pass_ratio,
        "passed_checks": clean_passed,
        "failed_checks": clean_failed,
        "blockers": blockers,
    }


def verify_plan_and_code_reliability(
    target_name: str,
    plan_steps: List[str],
    has_tests: bool = False,
    handles_edge_cases: bool = False,
    handles_errors: bool = False,
    numeric_bounds: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """
    يفحص موثوقية خطة عمل أو وحدة كود برمجي عبر قواعد رمزية حتمية وفحص الحدود العددية
    قبل الاعتماد أو التنفيذ، ويعيد درجة موثوقية والملاحظات والتوصيات.
    """
    clean_target = (target_name or "").strip() if isinstance(target_name, str) else ""
    clean_steps = [
        s.strip() for s in (plan_steps or []) if isinstance(s, str) and s.strip()
    ]

    blockers: List[str] = []
    recommendations: List[str] = []
    score = 0.0

    if clean_target:
        score += 15.0
    else:
        blockers.append("اسم الهدف أو الوحدة target_name مطلوب.")

    if len(clean_steps) >= 2:
        score += 25.0
    elif len(clean_steps) == 1:
        score += 10.0
        recommendations.append("قسّم المهمة إلى خطوات واضحة تتضمن التخطيط والتنفيذ والتحقق.")
    else:
        blockers.append("قائمة خطوات الخطة plan_steps فارغة.")

    if bool(has_tests):
        score += 20.0
    else:
        blockers.append("لا توجد اختبارات تحقق محددة (has_tests=False).")

    if bool(handles_edge_cases):
        score += 15.0
    else:
        recommendations.append("أضف معالجة صريحة للحالات الحدية والمدخلات الفارغة أو غير المتوقعة.")

    if bool(handles_errors):
        score += 15.0
    else:
        recommendations.append("أضف معالجة واضحة للأخطاء والاستثناءات دون إخفاء الفشل بصمت.")

    clean_bounds: Dict[str, float] = {}
    bounds_valid = True
    if numeric_bounds is not None:
        if not isinstance(numeric_bounds, dict):
            bounds_valid = False
            blockers.append("المعامل numeric_bounds يجب أن يكون قاموساً رقمياً.")
        else:
            for k, v in numeric_bounds.items():
                try:
                    fv = float(v)
                    if not math.isfinite(fv):
                        bounds_valid = False
                        blockers.append(f"القيمة العددية للحد '{k}' غير منتهية.")
                    else:
                        clean_bounds[str(k)] = round(fv, 6)
                except (TypeError, ValueError):
                    bounds_valid = False
                    blockers.append(f"القيمة العددية للحد '{k}' غير صالحة.")

            if bounds_valid and "min_value" in clean_bounds and "max_value" in clean_bounds:
                if clean_bounds["min_value"] > clean_bounds["max_value"]:
                    bounds_valid = False
                    blockers.append("الحد الأدنى min_value أكبر من الحد الأقصى max_value.")

    if bounds_valid:
        score += 10.0

    if blockers:
        score = min(score, 50.0)

    reliability_score = round(min(100.0, max(0.0, score)), 2)
    reliable = len(blockers) == 0 and reliability_score >= 75.0

    if reliable:
        status = "reliable"
    elif blockers and not any("غير منتهية" in b or "أكبر من" in b for b in blockers):
        status = "needs_hardening"
    else:
        status = "blocked"

    return {
        "ok": True,
        "reliable": reliable,
        "status": status,
        "reliability_score": reliability_score,
        "target_name": clean_target,
        "steps_count": len(clean_steps),
        "numeric_bounds": clean_bounds,
        "blockers": blockers,
        "recommendations": recommendations,
    }


EVOLVED_SKILLS = [
    audit_engineering_plan_and_inputs,
    validate_field_observation_record,
    evaluate_multi_stage_verification_gate,
    verify_plan_and_code_reliability,
]

# Public registry and compatibility adapters used by cloud_evolution_runner.
SKILL_REGISTRY = {skill.__name__: skill for skill in EVOLVED_SKILLS}


class AgentReadinessEvaluator:
    """Small deterministic readiness report for the currently registered skills."""

    def __init__(self, agent_name: str, skill_names: List[str]):
        self.agent_name = str(agent_name or "GeoLink-Agent")
        self.skill_names = [str(name) for name in skill_names if str(name).strip()]

    def evaluate_readiness(self) -> Dict[str, Any]:
        count = len(self.skill_names)
        score = round(min(100.0, count * 25.0), 2)
        return {
            "ok": True,
            "agent_name": self.agent_name,
            "readiness_score": score,
            "registered_skills_count": count,
            "ready": count > 0,
            "skills": list(self.skill_names),
        }


def chat_geolink_nightly_evolution(
    user_message: str,
    orchestrator: Any = None,
    memory_store: Any = None,
    auto_commit: bool = False,
    provider: str = "gemini",
    cycles: int = 1,
) -> Dict[str, Any]:
    """Run one bounded nightly learning cycle through the shared orchestrator."""
    goal = str(user_message or "").strip()
    if not goal:
        return {"ok": False, "error": "A non-empty evolution goal is required."}
    if orchestrator is None:
        return {"ok": False, "error": "GeoLinkOrchestrator is unavailable; evolution is blocked."}
    run_training = getattr(orchestrator, "run_iterative_self_training", None)
    if not callable(run_training):
        return {"ok": False, "error": "Orchestrator does not expose run_iterative_self_training."}
    bounded_cycles = max(1, min(6, int(cycles)))
    result = run_training(
        goals=[goal for _ in range(bounded_cycles)],
        provider=str(provider or "gemini"),
        auto_commit=bool(auto_commit),
        max_total_seconds=110.0,
        max_consecutive_failures=1,
        spawn_domain_agents=True,
    )
    if isinstance(result, dict):
        result.setdefault("requested_cycles", bounded_cycles)
        result.setdefault("executed_goals", len(result.get("results") or []))
    if not isinstance(result, dict):
        return {"ok": False, "error": "Orchestrator returned an invalid training result."}
    return result
