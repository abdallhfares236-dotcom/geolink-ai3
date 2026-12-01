from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from geolink_command_interface import CommanderConsole
from geolink_core_and_gateway import ExecutionMode

STATE_FILE = Path("artifacts/autonomous_evolution_report.json")

LONG_HORIZON_MISSIONS: list[dict[str, str]] = [
    {
        "mission_id": "M1_COMMANDER_DIALOGUE",
        "title": "إتقان الحوار القيادي وتفكيك التوجيهات المركبة",
        "prompt": (
            "حلّل توجيهات القائد البشري وحوّلها إلى خطوات تنفيذية واضحة، مع طلب التأكيد فقط عند الغموض "
            "أو قبل تنفيذ أي خطوة حساسة."
        ),
    },
    {
        "mission_id": "M2_CODING_AND_REFACTORING",
        "title": "تطوير القدرات البرمجية وهندسة الوحدات النظيفة",
        "prompt": (
            "راجع البنية البرمجية وصمّم واجهات واضحة ومعالجة أخطاء حتمية وحماية صارمة للأسرار والمفاتيح."
        ),
    },
    {
        "mission_id": "M3_TOOLS_AND_OPEN_PROVIDERS",
        "title": "التعلم من الأدوات والتواصل مع DeepSeek والنماذج المفتوحة",
        "prompt": (
            "تحقق من إعدادات مزودي النماذج المفتوحة مثل DeepSeek وOllama، واضمن الانتقال الآمن إلى MOCK "
            "عند غياب المفاتيح أو تعطّل الشبكة."
        ),
    },
    {
        "mission_id": "M4_REPO_AND_RELEASE_DISCIPLINE",
        "title": "إدارة المستودعات وبوابات الاختبار والحوكمة",
        "prompt": (
            "رتّب حزم التغيير والملفات المرفوعة، وتأكد من نجاح الفحوصات، وأبقِ الدمج والعمليات الحساسة "
            "رهن اعتماد القائد البشري."
        ),
    },
    {
        "mission_id": "M5_FULL_TEAM_READINESS",
        "title": "تدريب ومزامنة الفريق الكامل وتطوير الموثوقية",
        "prompt": (
            "نفّذ تمارين محاكاة عبر أدوار البحث والهندسة والاختبار والأمان والحوكمة لرفع جاهزية الفريق "
            "وتراكم الدروس المستفادة."
        ),
    },
    {
        "mission_id": "M6_OVERNIGHT_IMPROVEMENT_BACKLOG",
        "title": "بناء سجل تحسينات مقترحة للمراجعة غداً",
        "prompt": (
            "لخّص أبرز الفرص التحسينية للكود والواجهة والعمليات في مقترحات منظّمة تعرض على القائد غداً "
            "لاتخاذ قرار الاعتماد."
        ),
    },
]


def load_previous_state() -> dict[str, Any]:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "total_shifts_completed": 0,
        "cumulative_drills": 0,
        "cumulative_missions": 0,
        "shift_history": [],
    }


def run_autonomous_shift() -> dict[str, Any]:
    previous = load_previous_state()
    console = CommanderConsole()

    training_result = console.trainer.run_full_training_campaign(project_id=console.project_id)

    mission_logs: list[dict[str, Any]] = []
    for mission in LONG_HORIZON_MISSIONS:
        task_id = f"{console.project_id}_{mission['mission_id']}"
        res = console.orchestrator.run_task_prompt(
            project_id=console.project_id,
            task_id=task_id,
            prompt=f"[{mission['title']}] {mission['prompt']}",
            task_type="architecture",
            preferred_providers=("deepseek", "gemini", "openai"),
            mode=ExecutionMode.MOCK,
        )
        mission_logs.append(
            {
                "mission_id": mission["mission_id"],
                "title": mission["title"],
                "task_id": task_id,
                "status": res.get("status", "completed"),
                "provider": res.get("provider", "mock"),
            }
        )

    readiness = console.learning.get_readiness_report()
    now_iso = datetime.now(timezone.utc).isoformat()

    shift_number = int(previous.get("total_shifts_completed", 0)) + 1
    cumulative_drills = int(previous.get("cumulative_drills", 0)) + int(training_result["total_drills"])
    cumulative_missions = int(previous.get("cumulative_missions", 0)) + len(mission_logs)

    history = list(previous.get("shift_history", []))
    history.append(
        {
            "shift_number": shift_number,
            "timestamp_utc": now_iso,
            "drills_executed": training_result["total_drills"],
            "missions_executed": len(mission_logs),
            "gated_proposals": training_result["gated_proposals_awaiting_human"],
        }
    )

    report = {
        "last_updated_utc": now_iso,
        "mode": ExecutionMode.MOCK.value,
        "budget_spent_usd": console.memory.total_spent_usd(),
        "total_shifts_completed": shift_number,
        "cumulative_drills": cumulative_drills,
        "cumulative_missions": cumulative_missions,
        "registered_agents_count": len(training_result["registered_agents"]),
        "latest_readiness": readiness,
        "latest_missions": mission_logs,
        "gated_proposals_awaiting_human": training_result["gated_proposals_awaiting_human"],
        "shift_history": history[-24:],
    }

    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


if __name__ == "__main__":
    print(json.dumps(run_autonomous_shift(), indent=2, ensure_ascii=False))
