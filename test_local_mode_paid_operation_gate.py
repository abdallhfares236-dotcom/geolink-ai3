from local_mode_policy import blocked_paid_image_operation


def test_local_mode_blocks_paid_image_generation_without_budget_or_approval():
    result = blocked_paid_image_operation()

    assert result["ok"] is False
    assert result["status"] == "blocked_budget_unavailable"
    assert "لم يُرسل أي طلب" in result["message"]
