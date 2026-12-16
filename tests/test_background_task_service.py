from __future__ import annotations

import pytest

from background_task_service import recent_background_jobs, submit_background_task
from task_queue import SQLiteTaskQueue


def test_submit_background_task_enqueues_validated_ai_task(tmp_path):
    queue = SQLiteTaskQueue(str(tmp_path / "jobs.sqlite3"))

    result = submit_background_task(
        queue, "حلل بنية المشروع واقترح الخطوة التالية", mode="تحليل أعمق", role="general"
    )

    assert result["created"] is True
    job = queue.get(result["job"]["id"])
    assert job["task_type"] == "ai.task"
    request = job["payload"]["task_request"]
    assert request["objective"] == "حلل بنية المشروع واقترح الخطوة التالية"
    assert request["metadata"] == {
        "source": "streamlit_ui", "mode": "تحليل أعمق", "role": "general"
    }


@pytest.mark.parametrize("objective", ["", "   ", "api_key=do-not-store-this", "Bearer abcdefghijklmnop"])
def test_submit_rejects_empty_or_credential_like_objectives(tmp_path, objective):
    queue = SQLiteTaskQueue(str(tmp_path / "jobs.sqlite3"))
    with pytest.raises(ValueError):
        submit_background_task(queue, objective)


def test_recent_background_jobs_returns_compact_result_view(tmp_path):
    queue = SQLiteTaskQueue(str(tmp_path / "jobs.sqlite3"))
    created = submit_background_task(queue, "اختبار المهمة")
    jobs = recent_background_jobs(queue)

    assert len(jobs) == 1
    assert jobs[0]["id"] == created["job"]["id"]
    assert jobs[0]["objective"] == "اختبار المهمة"
    assert "payload" not in jobs[0]
