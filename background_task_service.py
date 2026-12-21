"""Safe bridge from the Streamlit UI to GeoLink's durable model-task queue."""

from __future__ import annotations

import re
from typing import Any
from uuid import uuid4

from ai_task_protocol import TaskRequest
from queue_backend import QueueBackend


_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(?:api[_-]?key|access[_-]?token|password|client[_-]?secret|private[_-]?key)"
    r"\s*[:=]\s*\S+|\bBearer\s+[A-Za-z0-9._~+/=-]{12,}"
)


def submit_background_task(
    queue: QueueBackend,
    objective: str,
    *,
    mode: str = "متكيف",
    role: str = "general",
) -> dict[str, Any]:
    """Validate and enqueue one user-requested task without calling a model in the UI."""
    if not callable(getattr(queue, "enqueue", None)) or not callable(getattr(queue, "list_jobs", None)):
        raise TypeError("queue must implement the durable QueueBackend contract")
    if not isinstance(objective, str) or not objective.strip() or len(objective.strip()) > 4000:
        raise ValueError("اكتب مهمة غير فارغة لا تتجاوز 4000 حرف.")
    objective = objective.strip()
    if _SECRET_ASSIGNMENT.search(objective):
        raise ValueError("يبدو أن النص يحتوي على بيانات اعتماد؛ احذفها قبل إرسال المهمة.")
    if not isinstance(mode, str) or not mode.strip() or len(mode) > 80:
        raise ValueError("mode must be a non-empty string of at most 80 characters")
    if not isinstance(role, str) or not role.strip() or len(role) > 40:
        raise ValueError("role must be a non-empty string of at most 40 characters")

    task_id = uuid4().hex
    request = TaskRequest(
        task_id=task_id,
        task_type="ai.task",
        objective=objective,
        preferred_provider=None,
        idempotency_key=task_id,
        metadata={"source": "streamlit_ui", "mode": mode, "role": role},
    )
    return queue.enqueue(
        "ai.task",
        {"task_request": request.to_dict()},
        idempotency_key=f"ui:{task_id}",
        max_attempts=3,
    )


def submit_background_goal(
    queue: QueueBackend,
    objective: str,
    *,
    chat_id: str,
    mode: str = "متكيف",
    role: str = "general",
) -> dict[str, Any]:
    """Submit a durable multi-step goal for the PostgreSQL cloud planner."""
    dialect = getattr(getattr(getattr(queue, "engine", None), "dialect", None), "name", None)
    if dialect != "postgresql":
        raise ValueError("التخطيط المستمر يتطلب طابور PostgreSQL مشتركاً مع خدمة المخطط السحابية.")
    if not isinstance(objective, str) or not objective.strip() or len(objective.strip()) > 2000:
        raise ValueError("اكتب هدفاً غير فارغ لا يتجاوز 2000 حرف.")
    objective = objective.strip()
    if _SECRET_ASSIGNMENT.search(objective):
        raise ValueError("يبدو أن النص يحتوي على بيانات اعتماد؛ احذفها قبل إرسال الهدف.")
    if not isinstance(chat_id, str) or not chat_id.strip() or len(chat_id) > 120:
        raise ValueError("chat_id must be a trusted server-generated identifier")
    if not isinstance(mode, str) or not mode.strip() or len(mode) > 80:
        raise ValueError("mode must be a non-empty string of at most 80 characters")
    if not isinstance(role, str) or not role.strip() or len(role) > 40:
        raise ValueError("role must be a non-empty string of at most 40 characters")
    # ContinuousPlanningEngine requires a lowercase identifier beginning with a letter.
    goal_id = f"chat-{uuid4().hex}"
    payload = {
        "goal_id": goal_id, "objective": objective, "chat_id": chat_id,
        "mode": mode, "role": role, "source": "unified_chat",
    }
    return queue.enqueue(
        "planner.goal.request", payload,
        idempotency_key=f"chat-goal:{goal_id}", max_attempts=3,
    )


def recent_background_jobs(queue: QueueBackend, limit: int = 10) -> list[dict[str, Any]]:
    """Return a compact, display-safe view of recent model jobs."""
    if not callable(getattr(queue, "list_jobs", None)):
        raise TypeError("queue must implement the durable QueueBackend contract")
    safe_limit = max(1, min(int(limit), 50))
    selected = []
    for job in queue.list_jobs(limit=500):
        task_type = job.get("task_type")
        if task_type not in {"ai.task", "planner.goal.request"}:
            continue
        payload = job.get("payload") or {}
        if task_type == "planner.goal.request":
            request = payload if isinstance(payload, dict) else {}
        else:
            request = payload.get("task_request") if isinstance(payload, dict) else {}
            request = request if isinstance(request, dict) else {}
        result = job.get("result") if isinstance(job.get("result"), dict) else {}
        selected.append({
            "id": job.get("id"),
            "kind": "goal" if task_type == "planner.goal.request" else "task",
            "status": job.get("status"),
            "created_at": job.get("created_at"),
            "updated_at": job.get("updated_at"),
            "attempts": job.get("attempts"),
            "objective": str(request.get("objective") or "")[:180],
            "summary": str(result.get("summary") or "")[:1000],
            "provider": result.get("provider"),
            "is_mock": result.get("is_mock"),
            "last_error": str(job.get("last_error") or "")[:240],
        })
        if len(selected) >= safe_limit:
            break
    return selected
