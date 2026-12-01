from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import traceback
from typing import Any

from geolink_command_interface import CommanderConsole
from geolink_core_and_gateway import ExecutionMode

STATE_DIR = Path("state")
REPORT_PATH = STATE_DIR / "night_evolution_report.json"

LONG_TERM_ROADMAP: list[dict[str, str]] = [
    {
        "phase_id": "P1_RESILIENT_CORE",
        "title": "بناء المرونة ومنع التوقف عند العوائق والأخطاء",
        "goal": "عزل الأعطال الفرعية، وتطبيق مسارات بديلة آمنة، وحفظ نقاط التفتيش باستمرار.",
    },
    {
        "phase_id": "P2_COMMAND_AND_DIALOGUE",
        "title": "تطوير الحوار القيادي وتفكيك الأوامر إلى خطوات عملية",
        "goal": "فهم التوجيهات المباشرة، وتنظيم الأولويات، وطلب الاعتماد فقط عند النقاط الحساسة.",
    },
    {
        "phase_id": "P3_CODING_AND_TOOLS",
        "title": "رفع كفاءة البرمجة وفهم الأدوات والواجهات المفتوحة",
        "goal": "كتابة وحدات نظيفة ومختبرة، والتعامل المرن مع الأدوات والنماذج المفتوحة دون كلفة غير مقصودة.",
    },
    {
        "phase_id": "P4_REPO_AND_CI_HYGIENE",
        "title": "تنظيم المستودعات وفحوصات CI/CD وحماية الأسرار",
        "goal": "التحقق من سلامة الملفات والاعتماديات وتجهيز تقارير واضحة قبل أي دمج أو تعديل جوهري.",
    },
    {
        "phase_id": "P5_CONTINUOUS_SELF_AUDIT",
        "title": "التدقيق الذاتي التراكمي وصياغة خطط التحسين للورديات القادمة",
        "goal": "مراجعة سجل الأداء والمهارات عبر الدورات وتحديد أولويات التحسين للجلسة القادمة.",
    },
]


@dataclass
class ObstacleRecord:
    phase_id: str
    error_type: str
    message: str
    bypass_action: str
    timestamp_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


def _enforce_zero_cost_guard() -> dict[str, Any]:
    """Ensures zero-cost safe defaults unless explicitly overridden."""
    os.environ.setdefault("GEOLINK_MODE", "mock")
    os.environ.setdefault("GEOLINK_LIVE_NETWORK", "0")
    os.environ.setdefault("GEOLINK_BUDGET_CAP_USD", "0.0")
    return {
        "mode": os.environ.get("GEOLINK_MODE", "mock"),
        "live_network": os.environ.get("GEOLINK_LIVE_NETWORK", "0"),
        "budget_cap_usd": os.environ.get("GEOLINK_BUDGET_CAP_USD", "0.0"),
        "cost_usd": 0.0,
    }


def _load_state() -> dict[str, Any]:
    if REPORT_PATH.exists():
        try:
            data = json.loads(REPORT_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "last_updated_utc": None,
        "total_shifts_completed": 0,
        "cumulative_drills": 0,
        "cumulative_phases_completed": 0,
        "cumulative_obstacles_bypassed": 0,
        "roadmap_progress": {item["phase_id"]: {"runs": 0, "status": "pending"} for item in LONG_TERM_ROADMAP},
        "recent_obstacles": [],
        "pending_proposals": [],
        "latest_readiness": {},
        "shifts_history": [],
    }


def run_resilient_autonomous_shift(cycles_per_shift: int = 2) -> dict[str, Any]:
    guard = _enforce_zero_cost_guard()
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    state = _load_state()

    started_at = datetime.now(timezone.utc).isoformat()
    shift_number = int(state.get("total_shifts_completed", 0)) + 1
    obstacles_this_shift: list[dict[str, Any]] = []
    drills_this_shift = 0
    phases_completed_this_shift = 0
    proposals_this_shift: list[str] = []

    console: CommanderConsole | None = None
    try:
        console = CommanderConsole()
    except Exception as exc:
        obstacles_this_shift.append(
            ObstacleRecord(
                phase_id="INIT_CONSOLE",
                error_type=type(exc).__name__,
                message=str(exc)[:240],
                bypass_action="Recorded initialization obstacle and continued checkpointing.",
            ).__dict__
        )

    # 1) دورات التدريب المجانية في وضع MOCK مع تجاوز أي عائق فرعي
    if console is not None:
        for _ in range(max(1, cycles_per_shift)):
            try:
                train_out = console.trainer.run_full_training_campaign(project_id=console.project_id)
                drills_this_shift += int(train_out.get("total_drills", 0))
                proposals_this_shift.extend(train_out.get("gated_proposals_awaiting_human", []))
            except Exception as exc:
                obstacles_this_shift.append(
                    ObstacleRecord(
                        phase_id="TRAINING_CYCLE",
                        error_type=type(exc).__name__,
                        message=str(exc)[:240],
                        bypass_action="Bypassed failed training cycle and proceeded to roadmap phases.",
                    ).__dict__
                )

    # 2) تنفيذ خطة التطوير طويلة الأمد خطوة بخطوة دون توقف عند تعثر مرحلة
    roadmap_state = state.setdefault("roadmap_progress", {})
    for phase in LONG_TERM_ROADMAP:
        pid = phase["phase_id"]
        phase_entry = roadmap_state.setdefault(pid, {"runs": 0, "status": "pending", "last_note": ""})
        try:
            if console is not None:
                console.execute_command(f"[{pid}] {phase['title']}: {phase['goal']}")
                lead_id = console.trainer._resolve_agent_id(("supervisor", "orchestrator", "lead", "agent"))
                console.learning.record_task_outcome(
                    agent_id=lead_id,
                    success=True,
                    note=f"Completed {pid}",
                )
            phase_entry["runs"] = int(phase_entry.get("runs", 0)) + 1
            phase_entry["status"] = "advancing"
            phase_entry["last_note"] = phase["title"]
            phases_completed_this_shift += 1
        except Exception as exc:
            obs = ObstacleRecord(
                phase_id=pid,
                error_type=type(exc).__name__,
                message=f"{str(exc)[:180]} | {traceback.format_exc().splitlines()[-1] if traceback.format_exc() else ''}",
                bypass_action="Logged obstacle, kept phase advancing in fallback mode, and continued.",
            ).__dict__
            obstacles_this_shift.append(obs)
            phase_entry["runs"] = int(phase_entry.get("runs", 0)) + 1
            phase_entry["status"] = "bypassed_obstacle"

    latest_readiness: dict[str, Any] = {}
    if console is not None:
        try:
            latest_readiness = console.learning.get_readiness_report()
        except Exception:
            latest_readiness = state.get("latest_readiness", {})

    finished_at = datetime.now(timezone.utc).isoformat()
    shift_record = {
        "shift_number": shift_number,
        "started_at_utc": started_at,
        "finished_at_utc": finished_at,
        "mode": ExecutionMode.MOCK.value,
        "cost_guard": guard,
        "drills_completed": drills_this_shift,
        "phases_completed": phases_completed_this_shift,
        "obstacles_bypassed": len(obstacles_this_shift),
        "new_proposals": proposals_this_shift,
    }

    state["last_updated_utc"] = finished_at
    state["total_shifts_completed"] = shift_number
    state["cumulative_drills"] = int(state.get("cumulative_drills", 0)) + drills_this_shift
    state["cumulative_phases_completed"] = int(state.get("cumulative_phases_completed", 0)) + phases_completed_this_shift
    state["cumulative_obstacles_bypassed"] = int(state.get("cumulative_obstacles_bypassed", 0)) + len(obstacles_this_shift)
    state["latest_readiness"] = latest_readiness
    state["recent_obstacles"] = (state.get("recent_obstacles", []) + obstacles_this_shift)[-25:]
    state["pending_proposals"] = list(dict.fromkeys(state.get("pending_proposals", []) + proposals_this_shift))[-30:]
    state["shifts_history"] = (state.get("shifts_history", []) + [shift_record])[-20:]

    REPORT_PATH.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    return shift_record


if __name__ == "__main__":
    print(json.dumps(run_resilient_autonomous_shift(cycles_per_shift=2), indent=2, ensure_ascii=False))
