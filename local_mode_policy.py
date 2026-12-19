"""Fail-closed policy responses for paid operations in offline/local mode."""


def blocked_paid_image_operation() -> dict[str, object]:
    """Describe why local mode cannot trigger a billable image-generation call."""
    return {
        "ok": False,
        "status": "blocked_budget_unavailable",
        "message": (
            "توليد الصور الخارجي متوقف في الوضع المحلي: لا يوجد حتى الآن "
            "سعر موثّق وحد إنفاق قابل للفرض وموافقة مرتبطة بالطلب. "
            "لم يُرسل أي طلب إلى مزود خارجي."
        ),
    }
